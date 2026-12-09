"""Answer sources for quiz questions, chained cheapest-first.

WHY a chain
===========
Three sources answer a question, with very different cost and quality:
  1. the local cache (tiku.TikuStore): free, instant, exact -- an answer this user
     already accepted for the same question;
  2. the question-bank service (studyflow.services.question_bank): curated answers, but
     each lookup spends a bank quota, so it is not free;
  3. the AI channel (ai.AIClient): paid per token and least reliable, so it is the last
     resort.
The reference engine ran them in exactly this order and stopped at the first answer;
this module keeps that policy and makes it explicit -- see resolve_answers.

ANSWER CONTRACT (drives the whole module)
=========================================
quiz.py applies an answer by CLICKING an option, so for a choice question the only
useful answer is an option LETTER ("B"), never the option text; for a fill question it
is the text itself. Everything here therefore normalises to that shape before returning
(_normalise_answer), because a model that answers with the option TEXT is the most
common way this chain produced an unusable answer.

WHY Searcher has both resolve() and invoke_all()
================================================
The bank and the AI answer several questions per request (one prompt, one quota call),
which is what makes a paper affordable; resolve_answers drives that batch form.
resolve() is the minimal single-question form for a caller holding one question and no
batch to build -- it is a thin wrapper over invoke_all, so the two cannot disagree.
"""
from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .ai import AIError, AIClient, parse_choice, parse_fill
from .control import TaskAborted
from .tiku import TikuError, TikuStore

ERROR_SEARCHER_INVALID = "SEARCHER_INVALID"
ERROR_SEARCHER_FAILED = "SEARCHER_FAILED"

CHANNEL_TIKU = "tiku"
CHANNEL_API = "api"
CHANNEL_AI = "ai"

# Confidence is a fixed prior per channel, not a measurement: a cached answer was
# accepted by this user before, a bank answer is curated, an AI answer is a guess.
CONFIDENCE_TIKU = 1.0
CONFIDENCE_API = 0.8
CONFIDENCE_AI = 0.6

MAX_OPTIONS = 8
MAX_STEM_CHARS = 400
MAX_OPTION_CHARS = 200
MAX_ANSWER_CHARS = 2000
MAX_REPLY_CHARS = 20_000

# Questions per AI request. A chapter quiz is about 20 questions; 40 keeps one prompt
# inside the model's output budget while still amortising the call.
MAX_BATCH = 40

# One call already retries transport failures (AIClient.ask), so a retry here only
# covers an UNPARSEABLE reply -- the model wrote prose instead of the JSON array.
AI_ATTEMPTS = 3

DEFAULT_PROVIDER = "yanxi"
MAX_API_LOOKUPS = 40

_CHANNELS = (CHANNEL_TIKU, CHANNEL_API, CHANNEL_AI)
_CHANNEL_LABELS = {CHANNEL_TIKU: "本地题库", CHANNEL_API: "题库接口", CHANNEL_AI: "AI"}
_CHANNEL_CONFIDENCE = {
    CHANNEL_TIKU: CONFIDENCE_TIKU,
    CHANNEL_API: CONFIDENCE_API,
    CHANNEL_AI: CONFIDENCE_AI,
}
_KIND_LABELS = {
    "single": "单选",
    "multi": "多选",
    "judge": "判断",
    "fill": "填空",
    "unknown": "题目",
}


class SearcherError(Exception):
    """Answer-chain failure with a short public code.

    partial carries whatever the failing source HAD already answered: one unanswered
    question must not throw away the answers around it.
    """

    def __init__(
        self,
        code: str,
        detail: str = "",
        *,
        partial: Mapping[int, AnswerHit] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.partial: dict[int, AnswerHit] = dict(partial or {})


@dataclass(frozen=True)
class AnswerHit:
    """One answer together with the channel that produced it."""

    answer: str
    channel: str
    confidence: float

    def __post_init__(self) -> None:
        if not isinstance(self.answer, str) or not self.answer:
            raise SearcherError(ERROR_SEARCHER_INVALID, "answer")
        if len(self.answer) > MAX_ANSWER_CHARS:
            raise SearcherError(ERROR_SEARCHER_INVALID, "answer")
        if self.channel not in _CHANNELS:
            raise SearcherError(ERROR_SEARCHER_INVALID, "channel")
        if not isinstance(self.confidence, float) or not 0.0 < self.confidence <= 1.0:
            raise SearcherError(ERROR_SEARCHER_INVALID, "confidence")

    @classmethod
    def of(cls, channel: str, answer: str) -> AnswerHit:
        """Build a hit with the channel's fixed confidence."""
        return cls(
            answer=answer,
            channel=channel,
            confidence=_CHANNEL_CONFIDENCE.get(channel, 0.0),
        )

    def as_payload(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "channel": self.channel,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class AiAnswer:
    """One parsed row of an AI reply, before the option-letter normalisation."""

    index: int
    answer: str
    note: str = ""

    def __post_init__(self) -> None:
        if type(self.index) is not int or self.index < 1:
            raise SearcherError(ERROR_SEARCHER_INVALID, "index")
        if not isinstance(self.answer, str) or not self.answer:
            raise SearcherError(ERROR_SEARCHER_INVALID, "ai_answer")


@runtime_checkable
class QuestionLike(Protocol):
    """What a question must expose to be answerable.

    quiz.Question satisfies this structurally, and so does a plain mapping, so no caller
    has to construct a particular type to use the chain.
    """

    index: int
    stem: str
    kind: str
    options: Sequence[tuple[str, str]]
    has_input: bool


@dataclass(frozen=True)
class _QuestionView:
    """The normalised shape the chain works on."""

    index: int
    stem: str
    kind: str
    options: tuple[tuple[str, str], ...]
    has_input: bool


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit]


def _option_rows(options: Any) -> tuple[tuple[str, str], ...]:
    """Coerce option rows to (LETTER, text) pairs, labelled positionally when unlabelled."""
    rows: list[tuple[str, str]] = []
    if not isinstance(options, Iterable) or isinstance(options, (str, bytes, Mapping)):
        return ()
    for position, row in enumerate(options):
        if position >= MAX_OPTIONS:
            break
        if isinstance(row, Mapping):
            label = row.get("L", row.get("label", row.get("key", "")))
            text = row.get("text", "")
        elif isinstance(row, (list, tuple)) and len(row) == 2:
            label, text = row
        else:
            continue
        if not isinstance(text, str):
            continue
        letter = str(label).strip().upper()[:1] if label else ""
        if not ("A" <= letter <= "H"):
            letter = chr(65 + position)
        rows.append((letter, _clip(text.strip(), MAX_OPTION_CHARS)))
    return tuple(rows)


def _coerce(item: Any) -> _QuestionView | None:
    """One question: a quiz.Question, a mapping, or anything with the right attributes."""
    if isinstance(item, _QuestionView):
        return item
    if isinstance(item, Mapping):
        index = item.get("index", item.get("i"))
        stem = item.get("stem", "")
        kind = item.get("kind", item.get("type", "unknown"))
        options = item.get("options", ())
        has_input = item.get("has_input", item.get("hasInput", False))
    else:
        index = getattr(item, "index", None)
        stem = getattr(item, "stem", "")
        kind = getattr(item, "kind", "unknown")
        options = getattr(item, "options", ())
        has_input = getattr(item, "has_input", False)
    try:
        number = int(index)
    except (TypeError, ValueError):
        return None
    if number < 1 or not isinstance(stem, str):
        return None
    kind = kind if isinstance(kind, str) and kind in _KIND_LABELS else "unknown"
    return _QuestionView(
        index=number,
        stem=stem.strip(),
        kind=kind,
        options=_option_rows(options),
        has_input=bool(has_input),
    )


def _views(questions: Any) -> list[_QuestionView]:
    """Coerce a batch, dropping anything unusable and any repeated index."""
    if isinstance(questions, (str, bytes, Mapping)) or not isinstance(questions, Iterable):
        raise SearcherError(ERROR_SEARCHER_INVALID, "questions")
    out: list[_QuestionView] = []
    seen: set[int] = set()
    for item in questions:
        view = _coerce(item)
        if view is None or view.index in seen:
            continue
        seen.add(view.index)
        out.append(view)
    return out


def _chunks(items: Sequence[_QuestionView], size: int) -> Iterable[list[_QuestionView]]:
    for start in range(0, len(items), size):
        yield list(items[start : start + size])


# --------------------------------------------------------------------------- #
# answer normalisation
# --------------------------------------------------------------------------- #
_ANSWER_PREFIX = re.compile(
    r"^\s*(?:答案|正确答案|参考(?:答案)?|answer)\s*[:：]\s*", re.IGNORECASE
)
_LETTERS_ONLY = re.compile(r"^[A-Ha-h](?:\s*[,，、/\\和或]?\s*[A-Ha-h])*$")
_LEADING_LETTER = re.compile(r"^\s*([A-Ha-h])\s*[.、．:：)）]\s*")
_JUDGE_TRUE = frozenset({"对", "正确", "是", "true", "t", "yes", "√"})
_JUDGE_FALSE = frozenset({"错", "错误", "否", "false", "f", "no", "×", "x"})


def _letters_of(view: _QuestionView, text: str) -> str:
    """Option letters when the reply is nothing but letters, else an empty string."""
    cleaned = _ANSWER_PREFIX.sub("", text).strip()
    if not cleaned or len(cleaned) > 16:
        return ""
    if not _LETTERS_ONLY.match(cleaned):
        return ""
    available = {letter for letter, _text in view.options}
    picked: list[str] = []
    for char in cleaned.upper():
        if char in available and char not in picked:
            picked.append(char)
    return "".join(picked)


def _judge_letter(view: _QuestionView, text: str) -> str:
    """The option letter for a judge question answered with 对/错 or an equivalent."""
    if len(view.options) != 2:
        return ""
    key = text.strip().casefold()
    if key in _JUDGE_TRUE:
        wanted = True
    elif key in _JUDGE_FALSE:
        wanted = False
    else:
        return ""
    tokens = _JUDGE_TRUE if wanted else _JUDGE_FALSE
    for letter, option_text in view.options:
        marker = option_text.strip().casefold()
        if marker and any(marker.startswith(token) for token in tokens):
            return letter
    return ""


def _normalise_answer(view: _QuestionView, raw: Any) -> str:
    """Turn a channel's raw answer into what quiz.py can apply: a letter, or text.

    Returns an empty string when the answer cannot be applied: an unusable answer must
    be reported as "no answer", not handed on to be clicked and silently do nothing.
    """
    if not isinstance(raw, str):
        return ""
    text = raw.strip()[:MAX_REPLY_CHARS]
    if not text or text in ("?", "？", "-", "—"):
        return ""
    if view.kind == "fill" or (not view.options and view.has_input):
        return parse_fill(text)
    letters = _letters_of(view, text)
    if not letters and view.kind != "multi":
        # "A. 选项内容" and similar: one letter, a separator, then prose.
        leading = _LEADING_LETTER.match(_ANSWER_PREFIX.sub("", text).strip())
        if leading is not None:
            letters = leading.group(1).upper()
    if letters:
        available = {letter for letter, _text in view.options}
        letters = "".join(letter for letter in letters if letter in available)
        if not letters:
            return ""
        if view.kind == "multi":
            return letters
        # Hedging over several letters on a single-choice question is not an answer.
        return letters if len(letters) == 1 else ""
    if view.kind == "judge":
        return _judge_letter(view, text)
    if not view.options:
        return parse_fill(text)
    return ""


# --------------------------------------------------------------------------- #
# the AI channel
# --------------------------------------------------------------------------- #
_PROMPT_HEADER = "请回答下面{count}道超星学习通测验题。（本题集的输出格式要求优先于系统提示。）"
_PROMPT_RULES = (
    "严格只输出 JSON 数组，不要任何解释，不要代码块标记。格式示例：\n"
    '[{"i":1,"answer":"A","note":"理由"}]\n'
    "规则：\n"
    '- 单项选择题、判断题：answer 只写一个选项字母，例如 "B"，不要写选项内容；\n'
    "- 多项选择题：answer 写多个字母，例如 AC；\n"
    "- 填空题：answer 直接写要填的内容，多个空用 | 分隔；\n"
    '- 完全无法确定时答案写 "?"，不要编造；\n'
    "- 题号必须与上面一一对应，不要增删条目。"
)


def build_prompt(questions: Sequence[QuestionLike]) -> str:
    """The single prompt for a batch of questions, numbered 1..N.

    Numbered positionally rather than by question index: a batch is answered in order,
    and a model that renumbers from 1 must still map onto the right questions.
    """
    views = _views(questions)
    if not views:
        raise SearcherError(ERROR_SEARCHER_INVALID, "no_questions")
    blocks: list[str] = []
    for position, view in enumerate(views, start=1):
        label = _KIND_LABELS.get(view.kind, _KIND_LABELS["unknown"])
        head = "第{0}题 [{1}] {2}".format(position, label, _clip(view.stem, MAX_STEM_CHARS))
        if view.has_input:
            head += "（有填空输入框）"
        lines = [head]
        for letter, text in view.options:
            lines.append("  {0}. {1}".format(letter, text))
        blocks.append("\n".join(lines))
    return "\n\n".join(
        [
            _PROMPT_HEADER.format(count=len(views)),
            "\n\n".join(blocks),
            _PROMPT_RULES,
        ]
    )


def _json_rows(reply: str) -> list[tuple[int, str, str]]:
    """Rows of the first JSON array in the reply, tolerating a code fence and trailing commas."""
    start = reply.find("[")
    end = reply.rfind("]")
    if start < 0 or end <= start:
        return []
    body = re.sub(r",\s*([\]}])", r"\1", reply[start : end + 1])
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError):
        return []
    if not isinstance(data, list):
        return []
    rows: list[tuple[int, str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            number = int(item.get("i"))
        except (TypeError, ValueError):
            continue
        answer = item.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            continue
        note = item.get("note")
        rows.append((number, answer.strip(), _clip(note, 80) if isinstance(note, str) else ""))
    return rows


_NUMBERED_LINE = re.compile(
    r"^\s*(?:第\s*)?(\d{1,3})\s*(?:题)?\s*[.、,，:：)）\]】]\s*(.+)$"
)


def _plain_answer(view: _QuestionView, text: str) -> str:
    """The whole reply as one answer, for a single-question batch."""
    filled = parse_fill(text)
    if view.options:
        choice = parse_choice(text, len(view.options))
        if choice is not None:
            return view.options[choice][0]
        # "对"/"错" is not a letter; leave it for _normalise_answer to map.
        return filled
    return filled


def _line_answers(reply: str, views: Sequence[_QuestionView]) -> list[AiAnswer]:
    """Numbered lines ("1. A"), for a model that ignored the JSON instruction."""
    found: list[AiAnswer] = []
    seen: set[int] = set()
    for line in reply.splitlines():
        match = _NUMBERED_LINE.match(line)
        if match is None:
            continue
        position = int(match.group(1))
        if not 1 <= position <= len(views) or position in seen:
            continue
        value = match.group(2).strip()
        if not value:
            continue
        seen.add(position)
        found.append(
            AiAnswer(
                index=views[position - 1].index,
                answer=_clip(value, MAX_OPTION_CHARS),
                note="line",
            )
        )
    return found


def _parse_reply(reply: Any, views: Sequence[_QuestionView]) -> list[AiAnswer]:
    """Answers in a model reply: the JSON array first, then per-question fallbacks.

    The reference parsed only the JSON array and retried on anything else; a model that
    answers "B" to a single question is right and was being retried to death, so a
    single-question batch is parsed with the same helpers the original AI path uses
    (ai.parse_choice / ai.parse_fill).
    """
    if not isinstance(reply, str) or not reply.strip():
        return []
    text = reply[:MAX_REPLY_CHARS]
    rows = _json_rows(text)
    if rows:
        found: list[AiAnswer] = []
        for number, answer, note in rows:
            # Positional first: the prompt numbered the batch 1..N.
            view = views[number - 1] if 1 <= number <= len(views) else None
            if view is None:
                view = next((item for item in views if item.index == number), None)
            if view is None:
                continue
            found.append(AiAnswer(index=view.index, answer=answer, note=note))
        if found:
            return found
    if len(views) == 1:
        value = _plain_answer(views[0], text)
        # A prose reply parses as fill text, so it must still normalise for THIS question:
        # otherwise a model refusal ("我无法确定") would be accepted as an answer instead of
        # being retried.
        if value and _normalise_answer(views[0], value):
            return [AiAnswer(index=views[0].index, answer=value)]
        return []
    return _line_answers(text, views)


def _require_client(client: Any) -> Any:
    """Anything with a callable ask(prompt) -> str.

    Structural on purpose: AIClient is the production channel, but a test or a future
    local model only has to implement the same one method.
    """
    if not callable(getattr(client, "ask", None)):
        raise SearcherError(ERROR_SEARCHER_INVALID, "client")
    return client


def ask_ai(client: AIClient, questions: Sequence[QuestionLike]) -> list[AiAnswer]:
    """Ask the AI channel one batch and return the answers it produced.

    AIError propagates unwrapped: it already carries the codes the caller must show the
    user (AI disabled, unreachable), and relabeling them as a search failure would hide
    that the fix is in the settings.
    """
    _require_client(client)
    views = _views(questions)
    if not views:
        raise SearcherError(ERROR_SEARCHER_INVALID, "no_questions")
    if len(views) > MAX_BATCH:
        raise SearcherError(ERROR_SEARCHER_INVALID, "batch_too_large")
    prompt = build_prompt(views)
    for _attempt in range(AI_ATTEMPTS):
        reply = client.ask(prompt)
        rows = _parse_reply(reply, views)
        if rows:
            return rows
    raise SearcherError(ERROR_SEARCHER_FAILED, "unparsed_reply")


# --------------------------------------------------------------------------- #
# searchers
# --------------------------------------------------------------------------- #
class Searcher(ABC):
    """One answer source.

    channel identifies the source in an AnswerHit; label is the user-facing name.
    """

    channel: str = ""

    @property
    def label(self) -> str:
        return _CHANNEL_LABELS.get(self.channel, self.channel)

    @abstractmethod
    def invoke_all(self, questions: Sequence[QuestionLike]) -> dict[int, AnswerHit]:
        """Answer as many of these questions as this source can, keyed by index."""

    def resolve(self, question: str, options: Sequence[str] = ()) -> AnswerHit | None:
        """Answer one question given its stem and its option texts.

        The minimal form for a caller holding one question; None means this source has
        no usable answer (the same meaning as a missing key in invoke_all).
        """
        if not isinstance(question, str) or not question.strip():
            return None
        if isinstance(options, (str, bytes)) or not isinstance(options, Iterable):
            raise SearcherError(ERROR_SEARCHER_INVALID, "options")
        texts = [text for text in (str(item).strip() for item in options) if text][:MAX_OPTIONS]
        if texts:
            view = _QuestionView(
                index=1,
                stem=_clip(question.strip(), MAX_STEM_CHARS),
                kind="single",
                options=tuple(
                    (chr(65 + position), _clip(text, MAX_OPTION_CHARS))
                    for position, text in enumerate(texts)
                ),
                has_input=False,
            )
        else:
            view = _QuestionView(
                index=1,
                stem=_clip(question.strip(), MAX_STEM_CHARS),
                kind="fill",
                options=(),
                has_input=True,
            )
        return self.invoke_all([view]).get(1)


class CacheSearcher(Searcher):
    """The local answer cache (tiku.TikuStore)."""

    channel = CHANNEL_TIKU

    def __init__(self, store: TikuStore) -> None:
        if not isinstance(store, TikuStore):
            raise SearcherError(ERROR_SEARCHER_INVALID, "store")
        self._store = store

    def invoke_all(self, questions: Sequence[QuestionLike]) -> dict[int, AnswerHit]:
        hits: dict[int, AnswerHit] = {}
        for view in _views(questions):
            if not view.stem:
                continue
            answer = self._store.get(view.stem)
            if not answer:
                continue
            hits[view.index] = AnswerHit.of(self.channel, answer)
        return hits


class LlmSearcher(Searcher):
    """The AI channel, one request per MAX_BATCH questions."""

    channel = CHANNEL_AI

    def __init__(self, client: AIClient) -> None:
        self._client = _require_client(client)

    def invoke_all(self, questions: Sequence[QuestionLike]) -> dict[int, AnswerHit]:
        views = _views(questions)
        hits: dict[int, AnswerHit] = {}
        for chunk in _chunks(views, MAX_BATCH):
            for row in ask_ai(self._client, chunk):
                view = next((item for item in chunk if item.index == row.index), None)
                if view is None or view.index in hits:
                    continue
                answer = _normalise_answer(view, row.answer)
                if not answer:
                    continue
                hits[view.index] = AnswerHit.of(self.channel, answer)
        return hits


def _error_code(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code[:64]
    text = str(exc).strip()
    return text[:64] if text else "provider_failed"


def _question_bank_lookup(provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Default provider adapter: the local question-bank service.

    Imported here, not at module import: question_bank pulls the DPAPI storage layer,
    which touches Windows crypto and must load only when a paper actually asks the bank.
    """
    from studyflow.services.question_bank import query_question

    return query_question(provider_id, payload)


def _question_payload(view: _QuestionView) -> dict[str, Any]:
    """The question_bank payload shape: title, type and keyed options."""
    payload: dict[str, Any] = {"title": _clip(view.stem, MAX_STEM_CHARS)}
    if view.kind != "unknown":
        payload["question_type"] = view.kind
    if view.options:
        payload["options"] = [{"key": letter, "text": text} for letter, text in view.options]
    return payload


def _provider_answer(result: Any) -> str | None:
    """The answer of one provider result, or None when the bank had no match."""
    if not isinstance(result, Mapping):
        raise SearcherError(ERROR_SEARCHER_FAILED, "provider_reply")
    if result.get("found") is not True:
        return None
    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return None
    return answer.strip()


class ApiSearcher(Searcher):
    """The question-bank channel.

    The lookup is injectable so a test (or another provider) needs no network and no bank
    quota; the default resolves to studyflow.services.question_bank, lazily.
    """

    channel = CHANNEL_API

    def __init__(
        self,
        provider_id: str = DEFAULT_PROVIDER,
        *,
        lookup: Callable[[str, dict[str, Any]], Mapping[str, Any]] | None = None,
        max_lookups: int = MAX_API_LOOKUPS,
    ) -> None:
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise SearcherError(ERROR_SEARCHER_INVALID, "provider")
        if type(max_lookups) is not int or not 1 <= max_lookups <= 10_000:
            raise SearcherError(ERROR_SEARCHER_INVALID, "max_lookups")
        if lookup is not None and not callable(lookup):
            raise SearcherError(ERROR_SEARCHER_INVALID, "lookup")
        self._provider_id = provider_id.strip()
        self._lookup = lookup or _question_bank_lookup
        self._max_lookups = max_lookups

    def invoke_all(self, questions: Sequence[QuestionLike]) -> dict[int, AnswerHit]:
        views = _views(questions)
        hits: dict[int, AnswerHit] = {}
        lookups = 0
        for view in views:
            if not view.stem:
                continue
            if lookups >= self._max_lookups:
                # A bank quota is money; a caller that mis-sizes a batch must not spend
                # it silently, and the rest stays unanswered on purpose.
                break
            lookups += 1
            try:
                result = self._lookup(self._provider_id, _question_payload(view))
            except TaskAborted:
                raise
            except Exception as exc:  # the provider adapter is pluggable
                raise SearcherError(
                    ERROR_SEARCHER_FAILED, _error_code(exc), partial=hits
                ) from exc
            answer = _provider_answer(result)
            if answer is None:
                continue
            value = _normalise_answer(view, answer)
            if not value:
                continue
            hits[view.index] = AnswerHit.of(self.channel, value)
        return hits


# --------------------------------------------------------------------------- #
# the chain
# --------------------------------------------------------------------------- #
def resolve_answers(
    questions: Sequence[QuestionLike],
    chain: Sequence[Searcher],
    *,
    on_miss: Callable[[Any], None] | None = None,
    on_error: Callable[[Searcher, Exception], None] | None = None,
    remember: TikuStore | None = None,
) -> dict[int, AnswerHit]:
    """Answer as many questions as the chain can, cheapest source first.

    Each searcher sees only the questions still unanswered, so the paid channels pay for
    the gaps instead of for the whole paper. A searcher that fails is reported through
    on_error and the chain continues: the bank being down must not stop the AI from
    answering, and the AI being unconfigured must not stop the bank.

    remember stores every answer that did not come from the cache, so the next paper
    answers them for free. A failed cache write is swallowed on purpose: the answers are
    already in hand, and losing the cache is exactly the cost this module exists to avoid
    paying twice.
    """
    if isinstance(questions, (str, bytes, Mapping)) or not isinstance(questions, Iterable):
        raise SearcherError(ERROR_SEARCHER_INVALID, "questions")
    if not isinstance(chain, Sequence) or isinstance(chain, (str, bytes)) or not chain:
        raise SearcherError(ERROR_SEARCHER_INVALID, "chain")
    for searcher in chain:
        if not isinstance(searcher, Searcher):
            raise SearcherError(ERROR_SEARCHER_INVALID, "chain")
    if remember is not None and not isinstance(remember, TikuStore):
        raise SearcherError(ERROR_SEARCHER_INVALID, "remember")
    for callback in (on_miss, on_error):
        if callback is not None and not callable(callback):
            raise SearcherError(ERROR_SEARCHER_INVALID, "callback")

    views: list[_QuestionView] = []
    answers: dict[int, AnswerHit] = {}
    for item in questions:
        view = _coerce(item)
        if view is None or not view.stem:
            # Nothing to search: a blank stem is an encrypted card the quiz layer chose
            # not to read, and searching it would spend a lookup on an empty string.
            if on_miss is not None:
                on_miss(item)
            continue
        if any(existing.index == view.index for existing in views):
            continue
        views.append(view)

    pending = list(views)
    for searcher in chain:
        if not pending:
            break
        try:
            produced = searcher.invoke_all(pending)
        except TaskAborted:
            raise
        except SearcherError as exc:
            produced = dict(exc.partial)
            if on_error is not None:
                on_error(searcher, exc)
        except Exception as exc:
            produced = {}
            if on_error is not None:
                on_error(searcher, exc)
        for index, hit in produced.items():
            if index in answers or not isinstance(hit, AnswerHit):
                continue
            answers[index] = hit
        pending = [view for view in pending if view.index not in answers]

    if on_miss is not None:
        for view in pending:
            on_miss(view)

    if remember is not None:
        for view in views:
            hit = answers.get(view.index)
            if hit is None or hit.channel == CHANNEL_TIKU:
                continue
            remember.put(view.stem, hit.answer)
        try:
            remember.flush()
        except TikuError:
            pass

    return answers


def default_chain(
    store: TikuStore,
    client: AIClient,
    *,
    api: Searcher | None = None,
) -> list[Searcher]:
    """Cache, then question bank, then AI -- the order the reference engine used."""
    if not isinstance(store, TikuStore):
        raise SearcherError(ERROR_SEARCHER_INVALID, "store")
    _require_client(client)
    if api is not None and not isinstance(api, Searcher):
        raise SearcherError(ERROR_SEARCHER_INVALID, "api")
    return [
        CacheSearcher(store),
        api if api is not None else ApiSearcher(),
        LlmSearcher(client),
    ]
