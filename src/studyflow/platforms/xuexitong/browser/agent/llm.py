"""Vision answering for the quiz agent: one screenshot in, coordinates out.

RELATION TO THE REFERENCE
=========================
ref/coursehelper src/main/engine/agent/llm.ts sends several screenshots in one
chat-completions request and parses an array of answers that also carries click
coordinates. This port keeps the whole contract - VisionConfig, QuizAnswer,
tolerant parsing, the truncation retry - but sends ONE image per request,
because the brief fixes the transport to the existing ai.AIClient.ask(), which
carries exactly one image and hides finish_reason. Three consequences, all
deliberate:

  * batch_size moved up into loop.py: instead of multiplexing images per
    request, the loop chunks its work into single-image calls, so a slow batch
    degrades one question at a time rather than losing the whole batch;
  * the truncation retry cannot test finish_reason, so it triggers on "nothing
    parsed" instead - which is the observable symptom of the same failure;
  * the total time budget becomes a per-request timeout, because ask() takes a
    timeout and the loop owns the wall clock.

The prompt text is kept verbatim in spirit: the model is told not to renumber,
to answer 对/错 without coordinates for judge questions, to put blank answers
into fills, and to answer "?" when it truly cannot tell. That last rule matters
- "?" is dropped by the loop instead of clicked, so a guess never becomes a
wrong answer recorded against the student.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from ..ai import AIError, AISettings

ERROR_LLM_INVALID = "AGENT_LLM_INVALID"
ERROR_LLM_EMPTY = "AGENT_LLM_EMPTY"
ERROR_LLM_UNAVAILABLE = "AGENT_LLM_UNAVAILABLE"

#: Per-request ceiling. A 16000-token reasoning reply was measured at 84s on the
#: real gateway, so anything shorter turns "the budget is large enough" into
#: "the request timed out".
VISION_TIMEOUT = 180.0

#: Questions per request group. Four is stable; more gets truncated.
BATCH_SIZE = 4

#: "I cannot tell" marker. Kept as the same character the reference uses so a
#: reply from either implementation is handled identically.
UNSURE = "?"

NOTE_LIMIT = 80
RETRY_NOTE = (
    "\n\n\u6ce8\u610f\uff1a\u4e0a\u4e00\u8f6e\u8f93\u51fa\u88ab\u622a\u65ad\u4e86\uff0c"
    "\u8bf7\u52a1\u5fc5\u53ea\u8f93\u51faJSON\uff0c\u4e0d\u8981\u5199 note \u5b57\u6bb5\uff0c"
    "\u5e76\u4e14\u628a\u5168\u90e8\u9898\u76ee\u90fd\u4f5c\u7b54\u3002"
)

SYSTEM_PROMPT = (
    "\u4f60\u662f\u8d85\u661f\u5b66\u4e60\u901a\u6d4b\u9a8c\u7b54\u9898\u4e13\u5bb6\u3002"
    "\u770b\u56fe\u4f5c\u7b54\uff0c\u64c5\u957f\u82f1\u8bed\u3001\u533b\u5b66\u3001"
    "\u9a6c\u514b\u601d\u4e3b\u4e49\u3001\u62a4\u7406\u3001\u8ba1\u7b97\u673a\u7b49\u8bfe\u7a0b\u3002"
    "\u4e25\u683c\u53ea\u8f93\u51faJSON\u6570\u7ec4\u3002"
)


class QuizVisionError(Exception):
    """Vision answering failure carrying a short public code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class QuizClient(Protocol):
    """The slice of ai.AIClient this module needs; fakes implement just this."""

    def ask(self, prompt: str, *, image_jpeg: bytes | None = None,
            timeout: float = 40.0) -> str:
        ...


@dataclass(frozen=True)
class VisionConfig:
    """Where and how to ask. batch_size is consumed by the loop, not here.

    base_url, api_key and model describe the endpoint for logging and for the
    settings UI; the actual transport belongs to the injected client, so a
    config whose key differs from the client's is ignored rather than silently
    starting a second connection path.
    """

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    effort: str = "low"
    batch_size: int = BATCH_SIZE

    @classmethod
    def from_settings(cls, settings: AISettings) -> "VisionConfig":
        provider = settings.active
        return cls(
            base_url=provider.base_url if provider else settings.base_url,
            api_key=provider.api_key if provider else settings.api_key,
            model=settings.model or (provider.default_model() if provider else ""),
            effort="low",
            batch_size=BATCH_SIZE,
        )


@dataclass(frozen=True)
class QuizAnswer:
    """One answer plus every point that has to be clicked for it.

    points are in the coordinate space of the shot the model was shown: image
    pixels, which the loop divides by QuizShot.scale to get CSS pixels inside the
    question card. A multi-select answer therefore carries several points, and
    all of them are clicked.
    """

    q: int
    answer: str
    points: tuple[tuple[float, float], ...] = ()
    fills: tuple[str, ...] = ()
    note: str = ""

    @property
    def unsure(self) -> bool:
        return self.answer.strip() == UNSURE


@dataclass(frozen=True)
class ShotInput:
    """One image handed to the model, tagged with the question it belongs to."""

    image: bytes
    width: int
    height: int
    cropped: bool = False
    q: int = 0
    mime: str = "image/jpeg"

    @classmethod
    def from_shot(cls, shot: Any, q: int = 0) -> "ShotInput":
        """Adapt agent.shot.QuizShot without importing it (keeps this module free
        of a dependency on the capture layer)."""
        return cls(
            image=bytes(getattr(shot, "data", b"")),
            width=int(getattr(shot, "width", 0) or 0),
            height=int(getattr(shot, "height", 0) or 0),
            cropped=bool(getattr(shot, "cropped", False)),
            q=int(q),
            mime=str(getattr(shot, "mime", "image/jpeg") or "image/jpeg"),
        )


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #
def _float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def normalize_answer(raw: Any) -> QuizAnswer | None:
    """Normalise one model object into QuizAnswer, or None when unusable.

    Accepts both point shapes the model produces (a points array, or bare x/y)
    and both fill shapes (an array, or text separated by a vertical bar).
    """
    if not isinstance(raw, Mapping):
        return None
    try:
        q = int(raw.get("q") or 0)
    except (TypeError, ValueError):
        return None
    answer = str(raw.get("answer") if raw.get("answer") is not None else "").strip()
    if q <= 0 or not answer:
        return None

    points: list[tuple[float, float]] = []
    raw_points = raw.get("points")
    if isinstance(raw_points, Sequence) and not isinstance(raw_points, (str, bytes)):
        for item in raw_points:
            if not isinstance(item, Mapping):
                continue
            x = _float(item.get("x"))
            y = _float(item.get("y"))
            if x is not None and y is not None:
                points.append((x, y))
    if not points:
        x = _float(raw.get("x"))
        y = _float(raw.get("y"))
        if x is not None and y is not None:
            points.append((x, y))

    fills: list[str] = []
    raw_fills = raw.get("fills")
    if isinstance(raw_fills, Sequence) and not isinstance(raw_fills, (str, bytes)):
        for item in raw_fills:
            text = str(item if item is not None else "").strip()
            if text:
                fills.append(text)
    elif isinstance(raw_fills, str) and raw_fills.strip():
        fills = [part.strip() for part in raw_fills.split("|") if part.strip()]
    if not fills and re.search("[\uff5c|]", answer):
        fills = [part.strip() for part in re.split("[\uff5c|]", answer) if part.strip()]

    note = ""
    if raw.get("note"):
        note = str(raw.get("note"))[:NOTE_LIMIT]
    return QuizAnswer(q=q, answer=answer, points=tuple(points),
                      fills=tuple(fills), note=note)


def _complete_objects(text: str) -> list[Any]:
    """Pull out every brace-balanced object; the truncated tail is dropped.

    The reference used a regex that cannot match an object containing another
    object, which silently loses every answer that carries points. A depth-aware
    scan keeps those and still stops cleanly at a truncated last item.
    """
    out: list[Any] = []
    depth = 0
    in_string = False
    escaped = False
    start = -1
    for position, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = position
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    chunk = text[start:position + 1]
                    try:
                        out.append(json.loads(chunk))
                    except ValueError:
                        pass
                    start = -1
    return out


def _repair(chunk: str) -> str:
    """Close the brackets a truncated reply left open, drop trailing commas."""
    text = re.sub(r",\s*([\]}])", r"\1", chunk).strip()
    opens = text.count("{")
    closes = text.count("}")
    if opens > closes:
        text += "}" * (opens - closes)
    opens = text.count("[")
    closes = text.count("]")
    if opens > closes:
        text += "]" * (opens - closes)
    return text


def extract_answers(raw: str) -> list[QuizAnswer]:
    """Read the answer array out of a model reply, tolerating dirty output.

    Three kinds of dirt are expected on this endpoint and all three are handled:
    a fenced markdown block, a trailing comma, and an output cut off by the token
    budget in the middle of the last item.
    """
    text = str(raw or "")
    if not text.strip():
        return []
    candidates: list[str] = []
    for match in re.finditer(r"\[[\s\S]*\]", text):
        candidates.append(match.group(0))
        break
    bracket = text.find("[")
    if bracket >= 0:
        tail = text[bracket:]
        if not candidates or tail != candidates[0]:
            candidates.append(tail)

    for candidate in candidates:
        repaired = _repair(candidate)
        try:
            value = json.loads(repaired)
        except ValueError:
            value = None
        if isinstance(value, list):
            out = [item for item in (normalize_answer(entry) for entry in value) if item]
            if out:
                return out
        items = _complete_objects(candidate)
        out = [item for item in (normalize_answer(entry) for entry in items) if item]
        if out:
            return out
    # No array shape at all: read the reply object by object. A model that answered
    # outside brackets, or whose output was cut off mid-array, still yields entries.
    items = _complete_objects(text)
    return [item for item in (normalize_answer(entry) for entry in items) if item]


# --------------------------------------------------------------------------- #
# request
# --------------------------------------------------------------------------- #
def _prompt_for(shot: ShotInput) -> str:
    """Build the instruction for the single image being sent."""
    label = shot.q if shot.q > 0 else 1
    return (
        "\u4e0b\u9762\u8fd9\u5f20\u56fe\u5305\u542b\u7b2c " + str(label)
        + " \u9898\u8d77\u7684\u9898\u76ee\uff0c\u8bf7\u4f5c\u7b54\u3002\n"
        + "\u8f93\u51fa\u683c\u5f0f\uff1a\n"
        + '  \u9009\u62e9\u9898\uff1a[{"q":1,"answer":"A","points":[{"x":120,"y":300}]}]\n'
        + '  \u591a\u9009\u9898\uff1a[{"q":2,"answer":"AC","points":[{"x":80,"y":200},{"x":80,"y":320}]}]\n'
        + '  \u586b\u7a7a\u9898\uff1a[{"q":3,"answer":"\u5317\u4eac","fills":["\u5317\u4eac"],"points":[]}]\n'
        + "\u89c4\u5219\uff1a\n"
        + "1. q \u7528\u9898\u76ee\u81ea\u8eab\u7684\u9898\u53f7\uff08\u9898\u5e72\u524d\u7684\u6570\u5b57\uff09\uff0c\u4e0d\u8981\u91cd\u65b0\u7f16\u53f7\n"
        + '2. \u5224\u65ad\u9898 answer \u7ed9 "\u5bf9" \u6216 "\u9519"\uff0c\u4e14\u4e0d\u8981\u7ed9 points\n'
        + "3. \u586b\u7a7a\u9898\uff1a\u4e0d\u8981\u7ed9 points\uff0c"
        + "\u628a\u6bcf\u4e2a\u7a7a\u6309\u4ece\u5de6\u5230\u53f3\u7684\u987a\u5e8f\u653e\u8fdb fills \u6570\u7ec4\n"
        + "4. \u9009\u62e9\u9898\u7684 points \u5750\u6807\u57fa\u4e8e\u8fd9\u5f20\u56fe\u7684\u5c3a\u5bf8\uff0c"
        + "\u53d6\u6b63\u786e\u9009\u9879\u7684\u6b63\u4e2d\u95f4\n"
        + "5. \u586b\u7a7a\u5185\u5bb9\u7528\u9898\u76ee\u7684\u8bed\u8a00\u4f5c\u7b54\n"
        + '6. \u5b8c\u5168\u65e0\u6cd5\u786e\u5b9a\u65f6 answer \u586b "' + UNSURE + '"\n'
        + "7. \u53ea\u8f93\u51faJSON\uff0c\u4e0d\u8981\u4efb\u4f55\u89e3\u91ca\u6587\u5b57\n"
        + "\u56fe\u7247\u5c3a\u5bf8\uff1a" + str(shot.width) + "x" + str(shot.height)
    )


def ask_quiz_by_vision(client: QuizClient, shots: "ShotInput | Sequence[ShotInput]",
                       *, config: VisionConfig | None = None,
                       max_ms: float | None = None) -> list[QuizAnswer]:
    """Answer the shots and return the merged answers.

    One request per shot. max_ms bounds each request's timeout, not the whole
    call: the loop owns the wall clock and stops asking once it is spent, which
    is the only place that knows how much budget the rest of the run needs.
    """
    items: list[ShotInput]
    if isinstance(shots, ShotInput):
        items = [shots]
    else:
        items = [item for item in shots if isinstance(item, ShotInput)]
    if not items:
        raise QuizVisionError(ERROR_LLM_INVALID, "no_shots")
    for item in items:
        if not item.image:
            raise QuizVisionError(ERROR_LLM_INVALID, "empty_image")

    timeout = VISION_TIMEOUT
    if max_ms is not None:
        timeout = max(5.0, min(VISION_TIMEOUT, float(max_ms) / 1000.0))

    answers: list[QuizAnswer] = []
    seen: set[int] = set()
    for shot in items:
        prompt = _prompt_for(shot)
        parsed: list[QuizAnswer] = []
        for attempt in (0, 1):
            try:
                raw = client.ask(
                    prompt if attempt == 0 else prompt + RETRY_NOTE,
                    image_jpeg=shot.image,
                    timeout=timeout,
                )
            except AIError as exc:
                raise QuizVisionError(ERROR_LLM_UNAVAILABLE, exc.code) from None
            except QuizVisionError:
                raise
            except Exception as exc:
                raise QuizVisionError(ERROR_LLM_UNAVAILABLE,
                                      type(exc).__name__) from None
            parsed = extract_answers(raw)
            if parsed:
                break
        for answer in parsed:
            if answer.q in seen:
                continue
            seen.add(answer.q)
            answers.append(answer)

    if not answers:
        raise QuizVisionError(ERROR_LLM_EMPTY, "no_answers")
    return answers
