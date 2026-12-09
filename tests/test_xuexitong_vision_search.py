"""Unit tests for the vision searcher. No network, no browser, no model."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

import pytest

from studyflow.platforms.xuexitong.browser import vision_search as vs
from studyflow.platforms.xuexitong.browser.ai import AIClient, AISettings
from studyflow.platforms.xuexitong.browser.quiz import Question


def question(index: int = 1, kind: str = "single",
             letters: Sequence[str] = ("A", "B"), *,
             encrypted: bool = True, stem: str = "") -> Question:
    """Build a Question the way quiz.py builds it from the page."""
    options = tuple((letter, "option " + letter) for letter in letters)
    return Question(index=index, kind=kind, stem=stem, options=options,
                    has_input=(kind == "fill"), encrypted=encrypted, revealed=False)


@dataclass
class FakeChannel:
    """Stand-in for the multimodal transport."""

    replies: list[Any] = field(default_factory=list)
    calls: list[tuple[str, int, int]] = field(default_factory=list)

    def complete(self, *, system: str, prompt: str, images: Sequence[bytes],
                 max_tokens: int, timeout: float) -> vs.VisionReply:
        assert prompt.strip(), "an empty prompt is a bug, not a request"
        self.calls.append((prompt, max_tokens, len(images)))
        if not self.replies:
            return vs.VisionReply(text="")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def make_searcher(channel: FakeChannel, *, capture: Any = None,
                  batch_size: int = 5) -> vs.VisionSearcher:
    def shot(_selector: str) -> bytes:
        return b"image-bytes"

    return vs.VisionSearcher(
        channel=channel,
        selector_for=lambda item: "[data-q='" + str(item.index) + "']",
        capture=capture or shot,
        batch_size=batch_size,
    )


# --------------------------------------------------------------------------- #
# extract_text
# --------------------------------------------------------------------------- #
def test_extract_text_reads_plain_content() -> None:
    payload = {"choices": [{"message": {"content": "[{\"q\":1}]"}}]}
    assert vs.extract_text(payload) == '[{"q":1}]'


def test_extract_text_joins_segmented_content() -> None:
    payload = {"choices": [{"message": {"content": [
        {"type": "text", "text": "A"}, {"type": "text", "text": "B"}]}}]}
    assert vs.extract_text(payload) == "AB"


@pytest.mark.parametrize("payload", [None, {}, {"choices": []},
                                     {"choices": [{"message": {}}]}])
def test_extract_text_missing_payload_is_empty(payload: Any) -> None:
    assert vs.extract_text(payload) == ""


# --------------------------------------------------------------------------- #
# parse_answers
# --------------------------------------------------------------------------- #
def test_parse_answers_documented_json() -> None:
    raw = '{"answers":[{"id":1,"choices":["A"]},{"id":2,"choices":["b"]}]}'
    assert vs.parse_answers(raw) == {1: "A", 2: "B"}


def test_parse_answers_bare_array() -> None:
    assert vs.parse_answers('[{"q":3,"answer":"C"}]') == {3: "C"}


def test_parse_answers_mixed_numbered_list() -> None:
    """The format a person writes, which models keep producing."""
    assert vs.parse_answers("1.A 2.B 3.对 4.北京") == {1: "A", 2: "B", 3: "对", 4: "北京"}


def test_parse_answers_numbered_multi_select_keeps_order() -> None:
    assert vs.parse_answers("1、ACD 2.CA") == {1: "ACD", 2: "CA"}


def test_parse_answers_accepts_the_word_ti() -> None:
    assert vs.parse_answers("第1题 A 第2题 错") == {1: "A", 2: "错"}


def test_parse_answers_ignores_garbage() -> None:
    assert vs.parse_answers("抱歉，我无法识别这张图片。") == {}


def test_parse_answers_empty_is_empty() -> None:
    assert vs.parse_answers("") == {}
    assert vs.parse_answers("   ") == {}


def test_parse_answers_drops_empty_values() -> None:
    assert vs.parse_answers("1. 2.B") == {2: "B"}


# --------------------------------------------------------------------------- #
# judge_answer
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("token", ["对", "正确", "√", "T", "true", "Right"])
def test_judge_answer_reads_right(token: str) -> None:
    assert vs.judge_answer(token) == "right"


@pytest.mark.parametrize("token", ["错", "错误", "×", "F", "false", "wrong"])
def test_judge_answer_reads_wrong(token: str) -> None:
    assert vs.judge_answer(token) == "wrong"


@pytest.mark.parametrize("token", ["", "  ", "A", "不确定", "北京"])
def test_judge_answer_unknown_stays_none(token: str) -> None:
    assert vs.judge_answer(token) is None


# --------------------------------------------------------------------------- #
# validate
# --------------------------------------------------------------------------- #
def test_validate_single_accepts_one_offered_letter() -> None:
    assert vs.validate("B", question(kind="single")) is True


def test_validate_single_rejects_two_letters() -> None:
    assert vs.validate("AB", question(kind="single")) is False


def test_validate_rejects_a_letter_not_offered() -> None:
    assert vs.validate("D", question(kind="single")) is False


def test_validate_multi_accepts_several_offered_letters() -> None:
    q = question(kind="multi", letters=("A", "B", "C"))
    assert vs.validate("AC", q) is True


def test_validate_multi_rejects_one_letter_outside_the_options() -> None:
    q = question(kind="multi", letters=("A", "B"))
    assert vs.validate("AD", q) is False


def test_validate_judge_accepts_the_word_form() -> None:
    q = question(kind="judge", letters=("对", "错"))
    assert vs.validate("对", q) is True
    assert vs.validate("错误", q) is True


def test_validate_judge_accepts_a_judge_letter_when_options_are_letters() -> None:
    q = question(kind="judge")
    assert vs.validate("A", q) is True
    assert vs.validate("A,B", q) is False


def test_validate_fill_accepts_text() -> None:
    q = question(kind="fill", letters=())
    assert vs.validate("北京", q) is True


@pytest.mark.parametrize("answer", ["", "  ", "?", "？", "A"])
def test_validate_fill_rejects_placeholders_and_letters(answer: str) -> None:
    q = question(kind="fill", letters=("A", "B"))
    assert vs.validate(answer, q) is False


# --------------------------------------------------------------------------- #
# errors
# --------------------------------------------------------------------------- #
def test_reasoning_budget_error_is_a_vision_error() -> None:
    error = vs.ReasoningBudgetError(detail="finish=length", partial="half")
    assert isinstance(error, vs.VisionError)
    assert error.code == vs.ERROR_REASONING_BUDGET
    assert error.partial == "half"


def test_vision_error_carries_code_and_detail() -> None:
    error = vs.VisionError(vs.ERROR_VISION_IMAGE, "no_images")
    assert (error.code, error.detail) == (vs.ERROR_VISION_IMAGE, "no_images")
    assert str(error) == vs.ERROR_VISION_IMAGE


# --------------------------------------------------------------------------- #
# searcher
# --------------------------------------------------------------------------- #
def test_searcher_answers_and_drops_an_illegal_option() -> None:
    channel = FakeChannel(replies=[vs.VisionReply(
        text='{"answers":[{"id":1,"choices":["A"]},{"id":2,"choices":["D"]}]}')])
    searcher = make_searcher(channel)
    got = searcher.search([question(1), question(2)])
    assert got == {1: "A"}
    assert len(channel.calls) == 1


def test_searcher_only_asks_about_encrypted_questions_with_options() -> None:
    channel = FakeChannel()
    searcher = make_searcher(channel)
    plain = question(1, encrypted=False)
    no_options = question(2, letters=())
    assert searcher.search([plain, no_options]) == {}
    assert channel.calls == []


def test_searcher_skips_the_batch_when_capture_fails() -> None:
    channel = FakeChannel(replies=[vs.VisionReply(text='{"answers":[]}')])

    def capture(_selector: str) -> bytes:
        raise RuntimeError("no such element")

    searcher = make_searcher(channel, capture=capture)
    assert searcher.search([question(1)]) == {}
    assert channel.calls == []


def test_searcher_escalates_the_token_budget_after_a_length_reply() -> None:
    channel = FakeChannel(replies=[
        vs.VisionReply(text="", finish_reason="length"),
        vs.VisionReply(text='{"answers":[{"id":1,"choices":["B"]}]}'),
    ])
    searcher = make_searcher(channel)
    assert searcher.search([question(1)]) == {1: "B"}
    assert [call[1] for call in channel.calls] == [
        vs.VISION_MAX_TOKENS, vs.VISION_MAX_TOKENS_HARD]


def test_searcher_uses_the_truncated_partial_reply() -> None:
    channel = FakeChannel(replies=[
        vs.VisionReply(text="", finish_reason="length"),
        vs.VisionReply(text='{"answers":[{"id":1,"choices":["A"]}]}',
                       finish_reason="length"),
    ])
    searcher = make_searcher(channel)
    assert searcher.search([question(1)]) == {1: "A"}


def test_searcher_gives_up_when_the_budget_is_eaten_twice() -> None:
    channel = FakeChannel(replies=[
        vs.VisionReply(text="", finish_reason="length"),
        vs.VisionReply(text="", finish_reason="length"),
    ])
    searcher = make_searcher(channel)
    assert searcher.search([question(1)]) == {}
    assert len(channel.calls) == 2


def test_searcher_survives_a_transport_error() -> None:
    channel = FakeChannel(replies=[vs.VisionError(vs.ERROR_VISION_UNAVAILABLE, "http_500")])
    searcher = make_searcher(channel)
    assert searcher.search([question(1)]) == {}


def test_searcher_batches_by_batch_size() -> None:
    channel = FakeChannel(replies=[
        vs.VisionReply(text='{"answers":[{"id":1,"choices":["A"]}]}'),
        vs.VisionReply(text='{"answers":[{"id":6,"choices":["B"]}]}'),
    ])
    searcher = make_searcher(channel, batch_size=5)
    questions = [question(index) for index in range(1, 7)]
    assert searcher.search(questions) == {1: "A", 6: "B"}
    assert [call[2] for call in channel.calls] == [5, 1]


def test_searcher_ignores_an_index_it_did_not_ask_about() -> None:
    channel = FakeChannel(replies=[vs.VisionReply(
        text='{"answers":[{"id":9,"choices":["A"]}]}')])
    searcher = make_searcher(channel)
    assert searcher.search([question(1)]) == {}


def test_invoke_all_is_the_reference_name_for_search() -> None:
    channel = FakeChannel(replies=[vs.VisionReply(
        text='{"answers":[{"id":1,"choices":["A"]}]}')])
    searcher = make_searcher(channel)
    assert searcher.invoke_all([question(1)]) == {1: "A"}


# --------------------------------------------------------------------------- #
# AIClientChannel
# --------------------------------------------------------------------------- #
def test_ai_client_channel_refuses_a_disabled_configuration() -> None:
    channel = vs.AIClientChannel(client=AIClient(AISettings()))
    with pytest.raises(vs.VisionError) as excinfo:
        channel.complete(system="s", prompt="p", images=[b"x"],
                         max_tokens=10, timeout=1.0)
    assert excinfo.value.code == vs.ERROR_VISION_DISABLED


def test_ai_client_channel_requires_an_image() -> None:
    settings = AISettings(enabled=True, base_url="http://127.0.0.1", model="m",
                          api_key="k")
    channel = vs.AIClientChannel(client=AIClient(settings))
    with pytest.raises(vs.VisionError) as excinfo:
        channel.complete(system="s", prompt="p", images=[], max_tokens=10,
                         timeout=1.0)
    assert excinfo.value.code == vs.ERROR_VISION_IMAGE


def test_ai_client_channel_requires_a_prompt() -> None:
    settings = AISettings(enabled=True, base_url="http://127.0.0.1", model="m",
                          api_key="k")
    channel = vs.AIClientChannel(client=AIClient(settings))
    with pytest.raises(vs.VisionError) as excinfo:
        channel.complete(system="s", prompt="  ", images=[b"x"], max_tokens=10,
                         timeout=1.0)
    assert excinfo.value.code == vs.ERROR_VISION_INVALID
