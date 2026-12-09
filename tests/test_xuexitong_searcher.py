"""Searcher tests: scripted clients and stubs only, no network, no browser.

Every case builds its own stub questions, scripted AI client and temporary cache, so the
suite never touches a real model, the question-bank service or %LOCALAPPDATA%.
"""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from studyflow.platforms.xuexitong.browser import searcher as searcher_module
from studyflow.platforms.xuexitong.browser.ai import AIError
from studyflow.platforms.xuexitong.browser.control import TaskAborted
from studyflow.platforms.xuexitong.browser.quiz import Question
from studyflow.platforms.xuexitong.browser.searcher import (
    AI_ATTEMPTS,
    CHANNEL_AI,
    CHANNEL_API,
    CHANNEL_TIKU,
    CONFIDENCE_AI,
    CONFIDENCE_API,
    CONFIDENCE_TIKU,
    DEFAULT_PROVIDER,
    ERROR_SEARCHER_FAILED,
    ERROR_SEARCHER_INVALID,
    MAX_BATCH,
    AiAnswer,
    ApiSearcher,
    AnswerHit,
    CacheSearcher,
    LlmSearcher,
    Searcher,
    SearcherError,
    ask_ai,
    build_prompt,
    default_chain,
    resolve_answers,
)
from studyflow.platforms.xuexitong.browser.tiku import TikuStore

CHOICES = (("A", "甲"), ("B", "乙"), ("C", "丙"), ("D", "丁"))
JUDGE = (("A", "对"), ("B", "错"))
FENCE = chr(96) * 3


@dataclass
class StubQuestion:
    index: int
    stem: str
    kind: str = "single"
    options: tuple[tuple[str, str], ...] = CHOICES
    has_input: bool = False


class FakeClient:
    """Scripted AI client: hands out replies in order and records every prompt."""

    def __init__(self, *replies: Any, error: BaseException | None = None) -> None:
        self.replies: list[Any] = list(replies)
        self.error = error
        self.prompts: list[str] = []

    def ask(self, prompt: str, *, image_jpeg: bytes | None = None, timeout: float = 40.0) -> str:
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        if not self.replies:
            raise AssertionError("unexpected extra AI call")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class EchoClient:
    """Answers option A for every question in the prompt, one row per question."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def ask(self, prompt: str, **kwargs: Any) -> str:
        self.prompts.append(prompt)
        count = prompt.count("题 [")
        rows = ",".join('{"i":' + str(number) + ',"answer":"A"}' for number in range(1, count + 1))
        return "[" + rows + "]"


class ExplodingClient:
    """Fails the test if the chain reaches it."""

    def ask(self, prompt: str, **kwargs: Any) -> str:
        raise AssertionError("the AI channel must not be called")


class StubSearcher(Searcher):
    """A chain member that answers whatever it was told to, and records what it saw."""

    channel = CHANNEL_AI

    def __init__(
        self,
        channel: str = CHANNEL_AI,
        hits: dict[int, Any] | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.channel = channel
        self._hits = dict(hits or {})
        self._error = error
        self.calls: list[list[int]] = []

    def invoke_all(self, questions: Any) -> dict[int, Any]:
        self.calls.append([view.index for view in questions])
        if self._error is not None:
            raise self._error
        return {index: value for index, value in self._hits.items() if index in self.calls[-1]}


def store_at(root: Path, **kwargs: Any) -> TikuStore:
    return TikuStore(root, **kwargs)


# --------------------------------------------------------------------------- #
# value objects
# --------------------------------------------------------------------------- #
def test_answer_hit_roundtrip() -> None:
    hit = AnswerHit("B", CHANNEL_API, 0.8)
    assert hit.answer == "B"
    assert hit.channel == "api"
    assert hit.confidence == pytest.approx(0.8)
    assert hit.as_payload() == {"answer": "B", "channel": "api", "confidence": 0.8}


@pytest.mark.parametrize(
    "args",
    [
        ("", CHANNEL_API, 0.8),
        ("B", "local", 0.8),
        ("B", CHANNEL_API, 0.0),
        ("B", CHANNEL_API, 1.5),
        ("B" * 2001, CHANNEL_API, 0.8),
        ("B", CHANNEL_API, 1),
    ],
)
def test_answer_hit_rejects_invalid(args: tuple[Any, Any, Any]) -> None:
    with pytest.raises(SearcherError) as info:
        AnswerHit(*args)
    assert info.value.code == ERROR_SEARCHER_INVALID


def test_answer_hit_of_uses_channel_confidence() -> None:
    assert AnswerHit.of(CHANNEL_TIKU, "B").confidence == CONFIDENCE_TIKU
    assert AnswerHit.of(CHANNEL_API, "B").confidence == CONFIDENCE_API
    assert AnswerHit.of(CHANNEL_AI, "B").confidence == CONFIDENCE_AI
    with pytest.raises(SearcherError):
        AnswerHit.of("nope", "B")


def test_ai_answer_validation() -> None:
    row = AiAnswer(index=2, answer="A", note="because")
    assert (row.index, row.answer, row.note) == (2, "A", "because")
    assert AiAnswer(index=1, answer="A").note == ""
    with pytest.raises(SearcherError):
        AiAnswer(index=0, answer="A")
    with pytest.raises(SearcherError):
        AiAnswer(index=True, answer="A")
    with pytest.raises(SearcherError):
        AiAnswer(index=1, answer="")


def test_searcher_error_keeps_partial() -> None:
    hit = AnswerHit.of(CHANNEL_API, "A")
    error = SearcherError(ERROR_SEARCHER_FAILED, "boom", partial={1: hit})
    assert error.code == ERROR_SEARCHER_FAILED
    assert error.detail == "boom"
    assert error.partial == {1: hit}
    assert SearcherError("X").partial == {}


# --------------------------------------------------------------------------- #
# prompt building
# --------------------------------------------------------------------------- #
def test_build_prompt_numbers_questions_positionally() -> None:
    prompt = build_prompt([StubQuestion(index=7, stem="第一道题干"), StubQuestion(index=9, stem="第二道题干")])
    assert "请回答下面2道" in prompt
    assert "第1题 [单选] 第一道题干" in prompt
    assert "第2题 [单选] 第二道题干" in prompt
    assert "第7题" not in prompt
    assert "第9题" not in prompt
    assert "A. 甲" in prompt
    assert "严格只输出 JSON 数组" in prompt


def test_build_prompt_marks_fill_inputs() -> None:
    prompt = build_prompt([StubQuestion(index=1, stem="填空题干", kind="fill", options=(), has_input=True)])
    assert "（有填空输入框）" in prompt
    assert "[填空]" in prompt
    assert "A. " not in prompt


def test_build_prompt_uses_kind_labels() -> None:
    prompt = build_prompt(
        [
            StubQuestion(index=1, stem="甲", kind="multi"),
            StubQuestion(index=2, stem="乙", kind="judge", options=JUDGE),
        ]
    )
    assert "[多选]" in prompt
    assert "[判断]" in prompt
    assert "A. 对" in prompt


def test_build_prompt_truncates_long_stem() -> None:
    prompt = build_prompt([StubQuestion(index=1, stem="长" * 900)])
    assert "长" * 400 in prompt
    assert "长" * 401 not in prompt


def test_build_prompt_drops_repeated_index() -> None:
    prompt = build_prompt([StubQuestion(index=1, stem="第一次出现"),
                           StubQuestion(index=1, stem="第二次出现")])
    assert prompt.count("题 [") == 1
    assert "第一次出现" in prompt
    assert "第二次出现" not in prompt


def test_build_prompt_rejects_no_questions() -> None:
    with pytest.raises(SearcherError) as info:
        build_prompt([])
    assert info.value.code == ERROR_SEARCHER_INVALID
    assert info.value.detail == "no_questions"


def test_build_prompt_rejects_non_sequence() -> None:
    with pytest.raises(SearcherError):
        build_prompt(None)
    with pytest.raises(SearcherError):
        build_prompt("题干")


def test_build_prompt_accepts_mappings() -> None:
    prompt = build_prompt(
        [{"index": 4, "stem": "映射题干", "kind": "single", "options": [{"key": "A", "text": "甲"}]}]
    )
    assert "第1题 [单选] 映射题干" in prompt
    assert "A. 甲" in prompt


# --------------------------------------------------------------------------- #
# ask_ai
# --------------------------------------------------------------------------- #
def test_ask_ai_parses_json_array() -> None:
    client = FakeClient('[{"i":1,"answer":"B","note":"因为"},{"i":2,"answer":"A"}]')
    rows = ask_ai(client, [StubQuestion(index=1, stem="甲"), StubQuestion(index=2, stem="乙")])
    assert [(row.index, row.answer) for row in rows] == [(1, "B"), (2, "A")]
    assert rows[0].note == "因为"
    assert len(client.prompts) == 1


def test_ask_ai_maps_positionally_for_foreign_indices() -> None:
    client = FakeClient('[{"i":1,"answer":"B"},{"i":2,"answer":"C"}]')
    rows = ask_ai(client, [StubQuestion(index=11, stem="甲"), StubQuestion(index=12, stem="乙")])
    assert [(row.index, row.answer) for row in rows] == [(11, "B"), (12, "C")]


def test_ask_ai_matches_by_question_index_when_positional_is_absent() -> None:
    client = FakeClient('[{"i":12,"answer":"C"}]')
    rows = ask_ai(client, [StubQuestion(index=11, stem="甲"), StubQuestion(index=12, stem="乙")])
    # 12 is a valid position (the second question), so the positional reading wins.
    assert [(row.index, row.answer) for row in rows] == [(12, "C")]


def test_ask_ai_tolerates_fence_and_trailing_comma() -> None:
    payload = '[{"i":1,"answer":"C"},]'
    client = FakeClient("好的：" + FENCE + "json" + chr(10) + payload + chr(10) + FENCE)
    rows = ask_ai(client, [StubQuestion(index=1, stem="甲")])
    assert [(row.index, row.answer) for row in rows] == [(1, "C")]


def test_ask_ai_single_question_plain_letter() -> None:
    client = FakeClient("B")
    rows = ask_ai(client, [StubQuestion(index=5, stem="甲")])
    assert [(row.index, row.answer) for row in rows] == [(5, "B")]


def test_ask_ai_single_question_prefixed_letter() -> None:
    client = FakeClient("答案：C")
    rows = ask_ai(client, [StubQuestion(index=1, stem="甲")])
    assert rows[0].answer == "C"


def test_ask_ai_numbered_lines() -> None:
    client = FakeClient(chr(10).join(["1. A", "2. C"]))
    rows = ask_ai(client, [StubQuestion(index=3, stem="甲"), StubQuestion(index=4, stem="乙")])
    assert [(row.index, row.answer) for row in rows] == [(3, "A"), (4, "C")]
    assert rows[0].note == "line"


def test_ask_ai_retries_unparseable_reply_then_fails() -> None:
    client = FakeClient("这道题我无法确定。", "还是不知道", "真的不知道")
    with pytest.raises(SearcherError) as info:
        ask_ai(client, [StubQuestion(index=1, stem="甲")])
    assert info.value.code == ERROR_SEARCHER_FAILED
    assert info.value.detail == "unparsed_reply"
    assert len(client.prompts) == AI_ATTEMPTS


def test_ask_ai_succeeds_on_a_later_attempt() -> None:
    client = FakeClient("我不知道", '[{"i":1,"answer":"D"}]')
    rows = ask_ai(client, [StubQuestion(index=1, stem="甲")])
    assert rows[0].answer == "D"
    assert len(client.prompts) == 2


def test_ask_ai_propagates_ai_error_unwrapped() -> None:
    client = FakeClient(error=AIError("XUEXITONG_AI_DISABLED", "disabled"))
    with pytest.raises(AIError) as info:
        ask_ai(client, [StubQuestion(index=1, stem="甲")])
    assert info.value.code == "XUEXITONG_AI_DISABLED"


def test_ask_ai_rejects_empty_batch_and_bad_client() -> None:
    with pytest.raises(SearcherError):
        ask_ai(FakeClient("A"), [])
    with pytest.raises(SearcherError) as info:
        ask_ai(object(), [StubQuestion(index=1, stem="甲")])
    assert info.value.detail == "client"


def test_ask_ai_rejects_oversized_batch() -> None:
    questions = [StubQuestion(index=number, stem="题" + str(number)) for number in range(1, MAX_BATCH + 2)]
    with pytest.raises(SearcherError) as info:
        ask_ai(FakeClient("A"), questions)
    assert info.value.detail == "batch_too_large"


# --------------------------------------------------------------------------- #
# the abstract base
# --------------------------------------------------------------------------- #
def test_searcher_is_abstract() -> None:
    with pytest.raises(TypeError):
        Searcher()  # type: ignore[abstract]

    class Incomplete(Searcher):
        channel = CHANNEL_AI

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]


def test_searcher_label_defaults_to_channel() -> None:
    stub = StubSearcher(channel="custom")
    assert stub.label == "custom"
    assert CacheSearcher.__dict__["channel"] == CHANNEL_TIKU


# --------------------------------------------------------------------------- #
# CacheSearcher
# --------------------------------------------------------------------------- #
def test_cache_searcher_hits_and_misses(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    store.put("缓存题干", "B")
    cache = CacheSearcher(store)
    hits = cache.invoke_all([StubQuestion(index=1, stem="缓存题干"), StubQuestion(index=2, stem="未知题干")])
    assert list(hits) == [1]
    assert hits[1].answer == "B"
    assert hits[1].channel == CHANNEL_TIKU
    assert hits[1].confidence == CONFIDENCE_TIKU
    stats = store.stats()
    assert stats.hits == 1
    assert stats.misses == 1
    assert cache.label == "本地题库"


def test_cache_searcher_skips_blank_stem(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    store.put("题干", "A")
    cache = CacheSearcher(store)
    assert cache.invoke_all([StubQuestion(index=1, stem="   ")]) == {}
    assert store.stats().misses == 0


def test_cache_searcher_resolve(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    store.put("单题题干", "C")
    cache = CacheSearcher(store)
    hit = cache.resolve("单题题干", ["甲", "乙", "丙"])
    assert hit is not None
    assert hit.answer == "C"
    assert hit.channel == CHANNEL_TIKU
    assert cache.resolve("没有的题干", ["甲"]) is None
    assert cache.resolve("   ", ["甲"]) is None


def test_cache_searcher_rejects_bad_store_and_string_options(tmp_path: Path) -> None:
    with pytest.raises(SearcherError):
        CacheSearcher(object())  # type: ignore[arg-type]
    cache = CacheSearcher(store_at(tmp_path))
    with pytest.raises(SearcherError) as info:
        cache.resolve("题干", "AB")  # type: ignore[arg-type]
    assert info.value.detail == "options"


# --------------------------------------------------------------------------- #
# LlmSearcher
# --------------------------------------------------------------------------- #
def test_llm_searcher_returns_letters() -> None:
    client = FakeClient('[{"i":1,"answer":"C"}]')
    hits = LlmSearcher(client).invoke_all([StubQuestion(index=1, stem="甲")])
    assert hits[1].answer == "C"
    assert hits[1].channel == CHANNEL_AI
    assert hits[1].confidence == CONFIDENCE_AI


def test_llm_searcher_maps_judge_words_to_letters() -> None:
    client = FakeClient('[{"i":1,"answer":"错"},{"i":2,"answer":"T"}]')
    hits = LlmSearcher(client).invoke_all(
        [StubQuestion(index=1, stem="甲", kind="judge", options=JUDGE),
         StubQuestion(index=2, stem="乙", kind="judge", options=JUDGE)]
    )
    assert hits[1].answer == "B"
    assert hits[2].answer == "A"


def test_llm_searcher_accepts_leading_letter_with_text() -> None:
    client = FakeClient('[{"i":1,"answer":"C. 丙"}]')
    hits = LlmSearcher(client).invoke_all([StubQuestion(index=1, stem="甲")])
    assert hits[1].answer == "C"


def test_llm_searcher_drops_unusable_answers() -> None:
    client = FakeClient(
        '[{"i":1,"answer":"乙"},{"i":2,"answer":"AB"},{"i":3,"answer":"?"}]'
    )
    questions = [StubQuestion(index=index, stem="题" + str(index)) for index in (1, 2, 3)]
    assert LlmSearcher(client).invoke_all(questions) == {}


def test_llm_searcher_keeps_multiple_letters_on_multi() -> None:
    client = FakeClient('[{"i":1,"answer":"A、C"}]')
    hits = LlmSearcher(client).invoke_all([StubQuestion(index=1, stem="甲", kind="multi")])
    assert hits[1].answer == "AC"


def test_llm_searcher_fill_answer_is_text() -> None:
    client = FakeClient('[{"i":1,"answer":"光合作用"}]')
    hits = LlmSearcher(client).invoke_all(
        [StubQuestion(index=1, stem="甲", kind="fill", options=(), has_input=True)]
    )
    assert hits[1].answer == "光合作用"


def test_llm_searcher_splits_batches() -> None:
    client = EchoClient()
    questions = [StubQuestion(index=number, stem="题" + str(number)) for number in range(1, MAX_BATCH + 2)]
    hits = LlmSearcher(client).invoke_all(questions)
    assert len(client.prompts) == 2
    assert len(hits) == MAX_BATCH + 1
    assert client.prompts[0].count("题 [") == MAX_BATCH
    assert client.prompts[1].count("题 [") == 1


def test_llm_searcher_rejects_bad_client() -> None:
    with pytest.raises(SearcherError):
        LlmSearcher(object())  # type: ignore[arg-type]


def test_llm_searcher_resolve_single_question() -> None:
    client = FakeClient("B")
    hit = LlmSearcher(client).resolve("单题题干", ["甲", "乙"])
    assert hit is not None
    assert hit.answer == "B"


# --------------------------------------------------------------------------- #
# ApiSearcher
# --------------------------------------------------------------------------- #
def make_lookup(script: dict[int, Any], calls: list[tuple[str, dict[str, Any]]] | None = None):
    def lookup(provider_id: str, payload: dict[str, Any]) -> Any:
        if calls is not None:
            calls.append((provider_id, payload))
        title = payload["title"]
        number = int(title.replace("题", "")) if title.startswith("题") else 0
        value = script.get(number, {"found": False, "answer": ""})
        if isinstance(value, BaseException):
            raise value
        return value

    return lookup


def test_api_searcher_found() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    lookup = make_lookup({1: {"found": True, "answer": "C"}}, calls)
    api = ApiSearcher("yanxi", lookup=lookup)
    hits = api.invoke_all([StubQuestion(index=1, stem="题1")])
    assert hits[1].answer == "C"
    assert hits[1].channel == CHANNEL_API
    assert hits[1].confidence == CONFIDENCE_API
    assert calls[0][0] == "yanxi"
    assert calls[0][1]["title"] == "题1"
    assert calls[0][1]["question_type"] == "single"
    assert calls[0][1]["options"] == [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"},
                                     {"key": "C", "text": "丙"}, {"key": "D", "text": "丁"}]


def test_api_searcher_miss() -> None:
    api = ApiSearcher(lookup=make_lookup({}))
    assert api.invoke_all([StubQuestion(index=1, stem="题1")]) == {}
    assert api.label == "题库接口"


def test_api_searcher_normalises_leading_letter() -> None:
    api = ApiSearcher(lookup=make_lookup({1: {"found": True, "answer": "B. 乙"},
                                          2: {"found": True, "answer": "乙"}}))
    hits = api.invoke_all([StubQuestion(index=1, stem="题1")])
    assert hits[1].answer == "B"
    assert api.invoke_all([StubQuestion(index=2, stem="题2")]) == {}


def test_api_searcher_drops_option_text_on_choice() -> None:
    api = ApiSearcher(lookup=make_lookup({1: {"found": True, "answer": "乙"}}))
    assert api.invoke_all([StubQuestion(index=1, stem="题1")]) == {}


def test_api_searcher_respects_lookup_budget() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    api = ApiSearcher(lookup=make_lookup({}, calls), max_lookups=2)
    questions = [StubQuestion(index=number, stem="题" + str(number)) for number in range(1, 6)]
    assert api.invoke_all(questions) == {}
    assert len(calls) == 2


def test_api_searcher_skips_blank_stem() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    api = ApiSearcher(lookup=make_lookup({}, calls))
    assert api.invoke_all([StubQuestion(index=1, stem="   ")]) == {}
    assert calls == []


def test_api_searcher_wraps_provider_error_and_keeps_partial() -> None:
    script = {1: {"found": True, "answer": "A"}, 2: ValueError("QUESTIONBANK_TOKEN_NOT_FOUND")}
    api = ApiSearcher(lookup=make_lookup(script))
    with pytest.raises(SearcherError) as info:
        api.invoke_all([StubQuestion(index=1, stem="题1"), StubQuestion(index=2, stem="题2")])
    assert info.value.code == ERROR_SEARCHER_FAILED
    assert info.value.detail == "QUESTIONBANK_TOKEN_NOT_FOUND"
    assert info.value.partial[1].answer == "A"


def test_api_searcher_propagates_task_aborted() -> None:
    api = ApiSearcher(lookup=make_lookup({1: TaskAborted()}))
    with pytest.raises(TaskAborted):
        api.invoke_all([StubQuestion(index=1, stem="题1")])


def test_api_searcher_rejects_malformed_reply() -> None:
    api = ApiSearcher(lookup=lambda provider_id, payload: "nope")
    with pytest.raises(SearcherError) as info:
        api.invoke_all([StubQuestion(index=1, stem="题1")])
    assert info.value.detail == "provider_reply"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"provider_id": ""},
        {"provider_id": "  "},
        {"provider_id": 3},
        {"lookup": 1},
        {"max_lookups": 0},
        {"max_lookups": True},
    ],
)
def test_api_searcher_argument_validation(kwargs: dict[str, Any]) -> None:
    with pytest.raises(SearcherError) as info:
        ApiSearcher(**kwargs)
    assert info.value.code == ERROR_SEARCHER_INVALID


def test_api_searcher_default_provider_is_yanxi() -> None:
    seen: list[str] = []

    def lookup(provider_id: str, payload: dict[str, Any]) -> Any:
        seen.append(provider_id)
        return {"found": False}

    ApiSearcher(lookup=lookup).invoke_all([StubQuestion(index=1, stem="题1")])
    assert seen == [DEFAULT_PROVIDER]


def test_api_searcher_imports_the_bank_lazily(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    code = (
        "import sys;"
        "import studyflow.platforms.xuexitong.browser.searcher as module;"
        "print('loaded' if 'studyflow.services.question_bank' in sys.modules else 'lazy')"
    )
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONPATH"] = str(root / "src")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "lazy" in result.stdout


# --------------------------------------------------------------------------- #
# resolve_answers
# --------------------------------------------------------------------------- #
def three_questions() -> list[StubQuestion]:
    return [StubQuestion(index=number, stem="题" + str(number)) for number in (1, 2, 3)]


def test_resolve_answers_walks_the_chain_cheapest_first() -> None:
    first = StubSearcher(channel=CHANNEL_TIKU, hits={1: AnswerHit.of(CHANNEL_TIKU, "A")})
    second = StubSearcher(channel=CHANNEL_API, hits={2: AnswerHit.of(CHANNEL_API, "B")})
    third = StubSearcher(channel=CHANNEL_AI, hits={3: AnswerHit.of(CHANNEL_AI, "C")})
    answers = resolve_answers(three_questions(), [first, second, third])
    assert {index: hit.answer for index, hit in answers.items()} == {1: "A", 2: "B", 3: "C"}
    assert first.calls == [[1, 2, 3]]
    assert second.calls == [[2, 3]]
    assert third.calls == [[3]]


def test_resolve_answers_reports_unanswered_through_on_miss() -> None:
    missed: list[Any] = []
    answers = resolve_answers(
        three_questions(),
        [StubSearcher(channel=CHANNEL_TIKU, hits={2: AnswerHit.of(CHANNEL_TIKU, "B")})],
        on_miss=missed.append,
    )
    assert list(answers) == [2]
    assert [view.index for view in missed] == [1, 3]


def test_resolve_answers_reports_blank_stem_and_unusable_question() -> None:
    missed: list[Any] = []
    stub = StubSearcher(channel=CHANNEL_TIKU, hits={})
    answers = resolve_answers(
        [StubQuestion(index=1, stem="   "), {"index": "x", "stem": "题"}, StubQuestion(index=3, stem="题3")],
        [stub],
        on_miss=missed.append,
    )
    assert answers == {}
    # The blank stem and the unusable question are reported up front, the question the
    # chain could not answer at the end: three misses, none dropped silently.
    assert len(missed) == 3
    assert missed[2].index == 3
    assert stub.calls == [[3]]


def test_resolve_answers_keeps_partial_and_continues() -> None:
    hit = AnswerHit.of(CHANNEL_API, "B")
    failing = StubSearcher(channel=CHANNEL_API, error=SearcherError(ERROR_SEARCHER_FAILED, "down", partial={2: hit}))
    fallback = StubSearcher(channel=CHANNEL_AI, hits={1: AnswerHit.of(CHANNEL_AI, "A")})
    errors: list[tuple[Any, Exception]] = []
    answers = resolve_answers(three_questions(), [failing, fallback], on_error=lambda s, e: errors.append((s, e)))
    assert {index: hit.answer for index, hit in answers.items()} == {1: "A", 2: "B"}
    assert errors[0][0] is failing
    assert isinstance(errors[0][1], SearcherError)
    assert fallback.calls == [[1, 3]]


def test_resolve_answers_swallows_unexpected_error() -> None:
    broken = StubSearcher(channel=CHANNEL_API, error=RuntimeError("boom"))
    fallback = StubSearcher(channel=CHANNEL_AI, hits={1: AnswerHit.of(CHANNEL_AI, "A")})
    errors: list[tuple[Any, Exception]] = []
    answers = resolve_answers(three_questions(), [broken, fallback], on_error=lambda s, e: errors.append((s, e)))
    assert list(answers) == [1]
    assert isinstance(errors[0][1], RuntimeError)


def test_resolve_answers_propagates_task_aborted() -> None:
    with pytest.raises(TaskAborted):
        resolve_answers(three_questions(), [StubSearcher(error=TaskAborted())])


def test_resolve_answers_ignores_non_answer_hits() -> None:
    junk = StubSearcher(channel=CHANNEL_API, hits={1: "B"})
    fallback = StubSearcher(channel=CHANNEL_AI, hits={1: AnswerHit.of(CHANNEL_AI, "D")})
    answers = resolve_answers(three_questions(), [junk, fallback])
    assert answers[1].answer == "D"
    assert fallback.calls == [[1, 2, 3]]


def test_resolve_answers_empty_batch() -> None:
    stub = StubSearcher(hits={})
    assert resolve_answers([], [stub]) == {}
    assert stub.calls == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"questions": None, "chain": [StubSearcher()]},
        {"questions": "题干", "chain": [StubSearcher()]},
        {"questions": [], "chain": []},
        {"questions": [], "chain": [object()]},
        {"questions": [], "chain": [StubSearcher()], "remember": object()},
        {"questions": [], "chain": [StubSearcher()], "on_miss": 1},
        {"questions": [], "chain": [StubSearcher()], "on_error": 1},
    ],
)
def test_resolve_answers_argument_validation(kwargs: dict[str, Any]) -> None:
    with pytest.raises(SearcherError) as info:
        resolve_answers(**kwargs)
    assert info.value.code == ERROR_SEARCHER_INVALID


def test_resolve_answers_remembers_non_cache_answers(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    api = StubSearcher(
        channel=CHANNEL_API, hits={1: AnswerHit.of(CHANNEL_API, "B"), 2: AnswerHit.of(CHANNEL_API, "C")}
    )
    answers = resolve_answers(
        [StubQuestion(index=1, stem="12、题一"), StubQuestion(index=2, stem="题二")],
        [api],
        remember=store,
    )
    assert len(answers) == 2
    assert store.get("12、题一") == "B"
    assert store.get("题二") == "C"
    assert store.size() == 2
    reopened = store_at(tmp_path)
    assert reopened.get("题一") == "B"


def test_resolve_answers_does_not_rewrite_cache_hits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = store_at(tmp_path)
    store.put("题一", "C")
    written: list[str] = []
    original = store.put

    def spy(stem: str, answer: str):
        written.append(stem)
        return original(stem, answer)

    monkeypatch.setattr(store, "put", spy)
    answers = resolve_answers([StubQuestion(index=1, stem="题一")], [CacheSearcher(store)], remember=store)
    assert answers[1].answer == "C"
    assert answers[1].channel == CHANNEL_TIKU
    assert written == []


def test_resolve_answers_survives_a_blocked_cache(tmp_path: Path) -> None:
    blocked = store_at(tmp_path / "missing")
    (tmp_path / "missing").write_text("not a directory", encoding="utf-8")
    ai = StubSearcher(channel=CHANNEL_AI, hits={1: AnswerHit.of(CHANNEL_AI, "A")})
    answers = resolve_answers([StubQuestion(index=1, stem="题一")], [ai], remember=blocked)
    assert answers[1].answer == "A"


def test_resolve_answers_accepts_a_real_quiz_question() -> None:
    question = Question(
        index=3,
        kind="single",
        stem="下列哪项属于刑事责任（2分）",
        options=(("A", "甲"), ("B", "乙")),
        has_input=False,
        encrypted=False,
        revealed=True,
    )
    stub = StubSearcher(channel=CHANNEL_API, hits={3: AnswerHit.of(CHANNEL_API, "B")})
    answers = resolve_answers([question], [stub])
    assert answers[3].answer == "B"
    assert stub.calls == [[3]]


def test_resolve_answers_accepts_mappings() -> None:
    stub = StubSearcher(channel=CHANNEL_AI, hits={1: AnswerHit.of(CHANNEL_AI, "A")})
    answers = resolve_answers(
        [{"index": 1, "stem": "映射题干", "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]}],
        [stub],
    )
    assert answers[1].answer == "A"


def test_resolve_answers_ignores_duplicate_index() -> None:
    stub = StubSearcher(channel=CHANNEL_AI, hits={})
    resolve_answers([StubQuestion(index=1, stem="甲"), StubQuestion(index=1, stem="乙")], [stub])
    assert stub.calls == [[1]]


# --------------------------------------------------------------------------- #
# default_chain
# --------------------------------------------------------------------------- #
def test_default_chain_composition(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    chain = default_chain(store, FakeClient("A"))
    assert [type(searcher) for searcher in chain] == [CacheSearcher, ApiSearcher, LlmSearcher]
    assert [searcher.channel for searcher in chain] == [CHANNEL_TIKU, CHANNEL_API, CHANNEL_AI]
    assert [searcher.label for searcher in chain] == ["本地题库", "题库接口", "AI"]


def test_default_chain_accepts_injected_api(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    custom = StubSearcher(channel=CHANNEL_API, hits={})
    chain = default_chain(store, FakeClient("A"), api=custom)
    assert chain[1] is custom


def test_default_chain_validation(tmp_path: Path) -> None:
    with pytest.raises(SearcherError):
        default_chain(object(), FakeClient("A"))  # type: ignore[arg-type]
    with pytest.raises(SearcherError):
        default_chain(store_at(tmp_path), object())  # type: ignore[arg-type]
    with pytest.raises(SearcherError):
        default_chain(store_at(tmp_path), FakeClient("A"), api=object())  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# end to end
# --------------------------------------------------------------------------- #
def test_second_paper_is_answered_from_the_cache(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    questions = [
        StubQuestion(index=1, stem="1、第一题"),
        StubQuestion(index=2, stem="第二题（2分）"),
    ]
    client = FakeClient('[{"i":1,"answer":"A"},{"i":2,"answer":"B"}]')
    first = resolve_answers(questions, default_chain(store, client), remember=store)
    assert {index: hit.answer for index, hit in first.items()} == {1: "A", 2: "B"}
    assert {hit.channel for hit in first.values()} == {CHANNEL_AI}

    second_chain = [CacheSearcher(store), LlmSearcher(ExplodingClient())]
    second = resolve_answers(questions, second_chain, remember=store)
    assert {index: hit.answer for index, hit in second.items()} == {1: "A", 2: "B"}
    assert {hit.channel for hit in second.values()} == {CHANNEL_TIKU}
    assert len(client.prompts) == 1
