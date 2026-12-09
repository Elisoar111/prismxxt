"""Vision searcher: answer questions the text channel cannot read.

WHY THIS MODULE EXISTS
======================
Two measured causes make a question unreadable as text, and both are marked
Question.encrypted by the scanner in quiz.py:

  * the stem itself is an <img>, so the DOM carries no text at all;
  * Chaoxing font substitution, where the DOM text is deliberately wrong glyphs
    while the rendered card looks correct.

Neither can be recovered from the DOM, so the rendered picture is the only
input. That makes this searcher not a fallback but the only viable path, and it
is why the rules below are strict:

  1. An answer must land inside the offered options. Out-of-range options are
     dropped, never clamped to a nearby letter.
  2. When the model is unsure we return nothing for that question and let the
     caller's coverage gate decide. A wrong answer is scored against the
     student and stays on the platform; a blank does not.

WHY THE CHANNEL IS AN OBJECT INSTEAD OF A BARE HTTP CALL
========================================================
AIClientChannel reuses the transport of ai.AIClient (one endpoint, one key, the
same header shape) but needs two things the shared ask() cannot express:
several images in one request, and the response's finish_reason. Reasoning
models spend the output budget on their reasoning trace first, so content comes
back empty with HTTP 200 and finish_reason=length; without that field an
exhausted budget is indistinguishable from "the model has no answer", and a
whole batch of questions is discarded for the wrong reason. Tests inject a fake
channel, so no network is ever touched here.
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence

from .ai import AIError, AIClient
from .quiz import Question

#: The batch could not be answered because the model ran out of output budget.
ERROR_REASONING_BUDGET = "TIKU_REASONING_BUDGET"
ERROR_VISION_INVALID = "TIKU_INVALID"
ERROR_VISION_DISABLED = "TIKU_DISABLED"
ERROR_VISION_UNAVAILABLE = "TIKU_UNAVAILABLE"
ERROR_VISION_IMAGE = "TIKU_IMAGE"

#: First request budget. Measured on a real gateway with five question
#: screenshots: 800 and 3200 were both eaten whole by the reasoning trace and
#: returned zero content characters, while 16000 finished (11.4k of it
#: reasoning, 84s). The ceiling is not the bill - a budget that is too small
#: always burns a full round trip and returns nothing.
VISION_MAX_TOKENS = 16000

#: Escalation ceiling once the first budget was provably eaten.
VISION_MAX_TOKENS_HARD = 32000

#: One request may legitimately run ~84s at the 16000 budget, so the timeout has
#: to move with it - otherwise "the budget is enough" turns into "request timed out".
VISION_TIMEOUT = 180.0

#: Questions per request. Five cards plus their prompt stay well inside the
#: input budget and cut round trips five-fold.
MAX_PER_CALL = 5

#: One screenshot is 30-200 KB; anything past this is not a question card.
MAX_IMAGE_BYTES = 2_000_000

MAX_FILL_CHARS = 200

LogFn = Callable[[str, str], None]

SYSTEM_PROMPT = (
    "你是课程章节练习答题助手。只输出 JSON 对象，格式为"
    '{"answers":[{"id":1,"choices":["A"]}]}。'
    "单选和判断题只能给一个 choices，多选题可给多个，字母大写。"
    "你会同时看到题号、题干描述，以及该题的完整截图。"
    "题干或选项显示「见截图」时，一律以截图渲染出来的内容为准。"
    "不要输出解释，不要补造截图里没有的选项。"
    "无法判断时不要返回这道题，而不是猜一个。"
)


class VisionError(Exception):
    """Vision-channel failure carrying a short public code and bounded detail."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class ReasoningBudgetError(VisionError):
    """The reasoning trace ate the output budget (finish_reason=length).

    A distinct type on purpose: this is not "the call failed", it is "the budget
    was too small", and the caller has to be able to escalate instead of
    treating the batch as unanswerable. partial keeps whatever content the model
    had already emitted - out-of-range options are filtered later, so a
    truncated but usable answer list is not wasted.
    """

    def __init__(self, code: str = ERROR_REASONING_BUDGET, detail: str = "",
                 partial: str = "") -> None:
        super().__init__(code, detail)
        self.partial = partial


def _noop_log(_level: str, _message: str) -> None:
    return None


# --------------------------------------------------------------------------- #
# reply parsing
# --------------------------------------------------------------------------- #
def extract_text(payload: Any) -> str:
    """Return message.content of a chat-completions payload as plain text.

    The standard shape is a string, but several gateways and reasoning models
    answer with the segmented form [{"type":"text","text":"..."}]. Passing that
    through as-is used to crash the parser downstream (a list has no .match), so
    it is normalised here.
    """
    if not isinstance(payload, Mapping):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        return ""
    message = choices[0].get("message")
    if not isinstance(message, Mapping):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, Mapping):
                parts.append(str(part.get("text") or ""))
        return "".join(parts)
    return "" if content is None else str(content)


_CHOICE_LETTER = re.compile(r"[A-H]")

#: One "question number + separator" marker of a numbered answer list.
_NUMBERED_MARKER = re.compile(
    r"(?:第\s*)?(?<![0-9])([0-9]{1,3})\s*(?:题\s*[.、．)）:：]?|[.、．,，)）:：])\s*"
)

#: A compact answer that is only option letters, e.g. "A" or "AB".
_ONLY_LETTERS = re.compile(r"^([A-Ha-h]{1,8})$")

_RIGHT = re.compile(r"^(对|正确|是|√|T|TRUE|RIGHT|CORRECT)$", re.IGNORECASE)
_WRONG = re.compile(r"^(错|错误|否|×|X|F|FALSE|WRONG|INCORRECT)$", re.IGNORECASE)

_JUDGE_CANON = {"right": "对", "wrong": "错"}


def judge_answer(answer: str) -> str | None:
    """Normalise a true/false answer to "right" or "wrong"; None when unclear.

    Single source of truth for every layer: the vision parser accepts the token
    forms, and the click layer needs the same mapping to find the right option.
    """
    text = str(answer or "").strip()
    if not text:
        return None
    if _RIGHT.match(text):
        return "right"
    if _WRONG.match(text):
        return "wrong"
    return None


def _json_answers(raw: str) -> dict[int, str]:
    """Read the documented {"answers":[{"id":1,"choices":["A"]}]} shape."""
    # A bare answer array is the common case, and a greedy brace span would cut it
    # down to its first object, so the array shape is tried first.
    candidates: list[str] = []
    bracket = re.search(r"\[[\s\S]*\]", raw)
    if bracket:
        candidates.append(bracket.group(0))
    brace = re.search(r"\{[\s\S]*\}", raw)
    if brace:
        candidates.append(brace.group(0))
    for candidate in candidates:
        answers = _answers_from(candidate)
        if answers:
            return answers
    return {}


def _answers_from(candidate: str) -> dict[int, str]:
    """Turn one JSON candidate into index -> letters, or {} when unusable."""
    try:
        payload = json.loads(candidate)
    except ValueError:
        return {}
    if isinstance(payload, Mapping):
        entries = payload.get("answers")
        if entries is None and (payload.get("id") or payload.get("q")):
            # One unreferenced entry object: a reply for a single question.
            entries = [payload]
    elif isinstance(payload, list):
        entries = payload
    else:
        return {}
    if not isinstance(entries, list):
        return {}
    out: dict[int, str] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        raw_id = entry.get("id")
        if raw_id is None:
            raw_id = entry.get("q")
        try:
            index = int(raw_id)
        except (TypeError, ValueError):
            continue
        if index <= 0:
            continue
        raw_choices = entry.get("choices")
        if raw_choices is None:
            raw_choices = entry.get("answer")
        if isinstance(raw_choices, list):
            choices = list(raw_choices)
        elif raw_choices is None:
            choices = []
        else:
            choices = [raw_choices]
        letters = ""
        for choice in choices:
            for ch in re.sub(r"[^A-H]", "", str(choice or "").upper()):
                if ch not in letters:
                    letters += ch
        if letters:
            out[index] = letters
    return out


def parse_numbered_answers(raw: str) -> dict[int, str]:
    """Read a plain numbered answer list, e.g. "1.A 2.B 3.对 4.北京".

    The vision prompt asks for JSON, but models regularly answer with the
    compact list a person would write, and throwing that away loses six
    perfectly good answers to a formatting preference. Each value is classified
    by its shape, not by question type: only pure letters get letter treatment,
    judge tokens are canonicalised, and everything else stays text so validate()
    can reject it for a choice question.
    """
    text = str(raw or "")
    if not text.strip():
        return {}
    markers = list(_NUMBERED_MARKER.finditer(text))
    if not markers:
        return {}
    out: dict[int, str] = {}
    for position, marker in enumerate(markers):
        try:
            index = int(marker.group(1))
        except (TypeError, ValueError):
            continue
        if index <= 0:
            continue
        end = markers[position + 1].start() if position + 1 < len(markers) else len(text)
        value = text[marker.end():end].strip().strip(",;、，；。 ")
        if not value:
            continue
        letters = _ONLY_LETTERS.match(value)
        if letters is not None:
            answer = ""
            for ch in letters.group(1).upper():
                if ch not in answer:
                    answer += ch
            out[index] = answer
            continue
        verdict = judge_answer(value)
        if verdict is not None:
            out[index] = _JUDGE_CANON[verdict]
            continue
        if len(value) <= MAX_FILL_CHARS:
            out[index] = " ".join(value.split())
    return out


def parse_answers(text: str) -> dict[int, str]:
    """Parse the model reply into index -> answer; unknown formats yield {}.

    JSON first (the documented contract), then the compact numbered list. Both
    paths only return answers that parsed cleanly: a question is absent from the
    map when the reply did not contain it.
    """
    raw = str(text or "")
    if not raw.strip():
        return {}
    structured = _json_answers(raw)
    if structured:
        return structured
    return parse_numbered_answers(raw)


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
def _letter_list(text: str) -> list[str]:
    """Distinct option letters mentioned in an answer, in first-seen order."""
    out: list[str] = []
    for ch in _CHOICE_LETTER.findall(str(text or "").upper()):
        if ch not in out:
            out.append(ch)
    return out


def validate(answer: str, question: Question) -> bool:
    """True only when the answer is legal for this question's type.

    An illegal answer is dropped and the question stays unanswered: a
    multi-select answered with one letter, or a letter that is not among the
    options, is scored wrong by the platform, so guessing here converts
    "unknown" into "wrong".
    """
    text = str(answer or "").strip()
    if not text:
        return False
    valid = {str(label).strip().upper() for label in question.letters if str(label).strip()}

    if question.kind == "fill":
        if text in ("?", "？"):
            return False
        if len(text) > MAX_FILL_CHARS:
            return False
        # A bare option letter means the model answered the wrong kind of
        # question; it is not a fill-in value.
        if valid and re.fullmatch(r"[A-H]{1,2}", text.upper()):
            return False
        return True

    if question.kind == "judge":
        if judge_answer(text) is not None:
            return True
        letters = _letter_list(text)
        return len(letters) == 1 and letters[0] in valid

    letters = _letter_list(text)
    if not letters or not valid:
        return False
    if any(letter not in valid for letter in letters):
        return False
    if question.kind == "single" and len(letters) != 1:
        return False
    return True


# --------------------------------------------------------------------------- #
# channel
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class VisionReply:
    """One chat-completions reply, with the fields the caller must act on."""

    text: str
    finish_reason: str = ""
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None


class VisionChannel(Protocol):
    """Minimal multimodal surface this module needs; fakes implement just this."""

    def complete(self, *, system: str, prompt: str, images: Sequence[bytes],
                 max_tokens: int, timeout: float) -> VisionReply:
        ...


def _data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(bytes(png)).decode("ascii")


def _usage_of(payload: Any) -> tuple[int | None, int | None, int | None]:
    if not isinstance(payload, Mapping):
        return (None, None, None)
    usage = payload.get("usage")
    if not isinstance(usage, Mapping):
        return (None, None, None)

    def number(key: str) -> int | None:
        value = usage.get(key)
        return value if isinstance(value, int) else None

    details = usage.get("prompt_tokens_details")
    cached = None
    if isinstance(details, Mapping) and isinstance(details.get("cached_tokens"), int):
        cached = int(details["cached_tokens"])
    return (number("prompt_tokens"), number("completion_tokens"), cached)


@dataclass
class AIClientChannel:
    """Adapt ai.AIClient to the multimodal surface.

    client._post is used deliberately: it is the one place that owns endpoint
    normalisation, the bearer header and the timeout, and rebuilding that here
    is how a second configuration path starts disagreeing with the first. The
    public ask() cannot be used - it carries a single image and drops
    finish_reason.
    """

    client: AIClient

    def complete(self, *, system: str, prompt: str, images: Sequence[bytes],
                 max_tokens: int, timeout: float) -> VisionReply:
        settings = self.client.settings
        if not settings.usable:
            raise VisionError(ERROR_VISION_DISABLED)
        if not isinstance(prompt, str) or not prompt.strip():
            raise VisionError(ERROR_VISION_INVALID)
        binary = [bytes(image) for image in images]
        if not binary:
            raise VisionError(ERROR_VISION_IMAGE, "no_images")
        for image in binary:
            if not image or len(image) > MAX_IMAGE_BYTES:
                raise VisionError(ERROR_VISION_IMAGE)

        content: list[Any] = [{"type": "text", "text": prompt}]
        for image in binary:
            content.append({"type": "image_url", "image_url": {"url": _data_url(image)}})
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ]

        def payload(extra: Mapping[str, Any]) -> dict[str, Any]:
            body: dict[str, Any] = {
                "model": settings.model,
                "messages": messages,
                "stream": False,
            }
            body.update(dict(extra))
            return body

        # Only the core OpenAI-compatible fields are guaranteed. Some gateways
        # reject temperature/max_tokens with HTTP 400, so a 400 is retried once
        # with the minimal body instead of asking the user to guess a model.
        try:
            response = self.client._post(  # noqa: SLF001 - shared transport, see docstring
                payload({"temperature": 0, "max_tokens": int(max_tokens)}), timeout=timeout)
            if int(getattr(response, "status_code", 0) or 0) == 400:
                response = self.client._post(payload({}), timeout=timeout)  # noqa: SLF001
        except AIError as exc:
            raise VisionError(ERROR_VISION_UNAVAILABLE, exc.code) from None

        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            raise VisionError(ERROR_VISION_UNAVAILABLE, "http_" + str(status))
        try:
            body = response.json()
        except ValueError:
            raise VisionError(ERROR_VISION_UNAVAILABLE, "non_json") from None
        if not isinstance(body, Mapping):
            raise VisionError(ERROR_VISION_UNAVAILABLE, "non_json")

        finish = ""
        choices = body.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
            finish = str(choices[0].get("finish_reason") or "")
        prompt_tokens, completion_tokens, cached = _usage_of(body)
        return VisionReply(
            text=extract_text(body),
            finish_reason=finish,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached,
        )


# --------------------------------------------------------------------------- #
# searcher
# --------------------------------------------------------------------------- #
def _build_prompt(items: Sequence[Question]) -> str:
    lines: list[str] = ["请根据题号与对应截图作答。"]
    for item in items:
        stem = item.stem or "［题干见截图］"
        lines.append("题目 ID " + str(item.index) + "：" + stem)
        if item.options:
            joined = "  ".join(str(label) + "." + str(text) for label, text in item.options)
            lines.append("  可选项：" + joined)
    return "\n".join(lines)


@dataclass
class VisionSearcher:
    """Answer encrypted questions by sending their rendered card to a model.

    capture takes the selector of one card and returns PNG bytes (or None), so
    this class never touches a browser: the caller decides how a card becomes
    pixels, and the unit tests pass a stub.
    """

    channel: VisionChannel
    selector_for: Callable[[Question], str]
    capture: Callable[[str], bytes | None]
    name: str = "截图识别"
    batch_size: int = MAX_PER_CALL
    timeout: float = VISION_TIMEOUT
    log: LogFn = _noop_log

    # -- public ------------------------------------------------------------
    def search(self, questions: Sequence[Question]) -> dict[int, str]:
        """Return index -> answer for the questions that were answered."""
        todo = [q for q in questions if q.encrypted and q.options]
        if not todo:
            return {}
        result: dict[int, str] = {}
        span = max(1, int(self.batch_size))
        for start in range(0, len(todo), span):
            batch = todo[start:start + span]
            images: list[bytes] = []
            items: list[Question] = []
            for question in batch:
                png: bytes | None = None
                try:
                    png = self.capture(self.selector_for(question))
                except Exception:
                    png = None
                if not png:
                    self.log("warn", "  ⚠ 第 " + str(question.index) + " 题截图失败")
                    continue
                if len(png) > MAX_IMAGE_BYTES:
                    self.log("warn", "  ⚠ 第 " + str(question.index) + " 题截图过大，丢弃")
                    continue
                images.append(bytes(png))
                items.append(question)
            if not items:
                continue
            try:
                text = self._call_api(_build_prompt(items), images)
            except VisionError as exc:
                detail = (" " + exc.detail) if exc.detail else ""
                self.log("warn", "  ⚠ 截图识别请求失败：" + exc.code + detail)
                continue
            hit = 0
            by_index = {question.index: question for question in items}
            for index, answer in parse_answers(text).items():
                question = by_index.get(index)
                if question is None:
                    continue
                if not validate(answer, question):
                    self.log("warn", "  ⚠ 第 " + str(index) + " 题模型给的选项 "
                             + str(answer) + " 不是合法答案，丢弃")
                    continue
                result[index] = answer
                hit += 1
            if hit:
                self.log("info", "  ✓ 截图识别 " + str(hit) + "/" + str(len(items)))
        return result

    def invoke_all(self, questions: Sequence[Question]) -> dict[int, str]:
        """Reference-interface name for search()."""
        return self.search(questions)

    # -- request ladder ----------------------------------------------------
    def _call_api(self, prompt: str, images: Sequence[bytes]) -> str:
        """Ask once at the full budget, escalate once, then keep what came out."""
        try:
            return self._call_once(prompt, images, VISION_MAX_TOKENS)
        except ReasoningBudgetError:
            self.log("warn", "  ⚠ 推理把 " + str(VISION_MAX_TOKENS)
                     + " token 预算吃光了，升到 " + str(VISION_MAX_TOKENS_HARD) + " 重试一次")
        try:
            return self._call_once(prompt, images, VISION_MAX_TOKENS_HARD)
        except ReasoningBudgetError as escalated:
            if escalated.partial.strip():
                # Truncated but usable: parse what exists and let validate()
                # drop the tail. Discarding the batch would waste the call.
                self.log("warn", "  ⚠ 升到 " + str(VISION_MAX_TOKENS_HARD)
                         + " 仍被截断，改用已吐出的部分内容")
                return escalated.partial
            raise

    def _call_once(self, prompt: str, images: Sequence[bytes], max_tokens: int) -> str:
        reply = self.channel.complete(
            system=SYSTEM_PROMPT,
            prompt=prompt,
            images=list(images),
            max_tokens=max_tokens,
            timeout=self.timeout,
        )
        if reply.finish_reason == "length":
            note = "finish=length max_tokens=" + str(max_tokens)
            if not reply.text.strip():
                note += " content_empty"
            raise ReasoningBudgetError(ERROR_REASONING_BUDGET, note, reply.text)
        return reply.text
