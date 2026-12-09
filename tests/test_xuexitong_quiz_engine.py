"""Chapter quiz engine tests: fake page object, no browser, no network.

The fake page matches CALL-SITE markers, not bare function names: the injected
library text defines every helper, so a loose "sfSubmitClick" match would fire
on all expressions and verify nothing.
"""
from __future__ import annotations

import json
import base64
import shutil
import uuid
from pathlib import Path

import pytest

from studyflow.platforms.xuexitong.browser.ai import (
    AIError,
    AIClient,
    AISettings,
    ERROR_AI_DISABLED,
    load_settings,
    parse_choice,
    parse_fill,
    save_settings,
)
from studyflow.platforms.xuexitong.browser import quiz as quiz_module
from studyflow.platforms.xuexitong.browser.quiz import (
    STATUS_ANSWERED,
    STATUS_SKIPPED,
    STATUS_SUBMITTED,
    STATUS_UNSUPPORTED,
    answer_chapter_quiz,
)

CALL_SCAN = "JSON.stringify(sfScanAll"
CALL_APPLY = "JSON.stringify(sfApplyAnswers"
CALL_SUBMIT = "return sfSubmitClick("
CALL_SAVE = "return sfDraftSaveClick("
CALL_CONFIRM = "return sfConfirmClick("
CALL_DONE = "return sfDoneCheck("
CALL_SCROLL = "return sfScrollCard("
CALL_START = "return sfStartGate("
CALL_FONTS = "JSON.stringify(sfInlineFonts"


class FakeControl:
    """Sleeps nothing and advances a virtual clock instead."""

    def __init__(self) -> None:
        self.slept: list[float] = []
        self.now = 0.0
        self.paused = False

    def throw_if_stopped(self) -> None:
        return None

    def wait_while_paused(self) -> None:
        while self.paused:
            self.sleep(0.2)

    def sleep(self, seconds: float, *, slice_seconds: float = 0.2) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture()
def clocked(monkeypatch):
    control = FakeControl()
    monkeypatch.setattr(quiz_module, "_now", lambda: control.now)
    return control


class FakeClient:
    def __init__(self, choice: int | None = 0, fill: str = "", fail: Exception | None = None,
                 multi: list[int] | None = None, transcript: str = ""):
        self.choice = choice
        self.fill = fill
        self.fail = fail
        self.multi = multi
        self.transcript = transcript
        self.choice_calls: list[tuple[str, tuple[str, ...], bytes | None]] = []
        self.multi_calls: list[tuple[str, tuple[str, ...], bytes | None]] = []
        self.fill_calls: list[str] = []
        self.transcribe_calls: list[bytes] = []

    def answer_choice(self, question, options, *, image_jpeg=None):
        self.choice_calls.append((question, tuple(options), image_jpeg))
        if self.fail is not None:
            raise self.fail
        return self.choice

    def answer_multi(self, question, options, *, image_jpeg=None):
        self.multi_calls.append((question, tuple(options), image_jpeg))
        if self.fail is not None:
            raise self.fail
        return list(self.multi or [])

    def answer_fill(self, question, *, image_jpeg=None):
        self.fill_calls.append(question)
        return self.fill

    def transcribe_image(self, image_jpeg):
        self.transcribe_calls.append(image_jpeg)
        return self.transcript


class FakePage:
    def __init__(self, scan, submit: bool = False, confirm: str = "exact", done: bool = True,
                 start_gate: str = "", fonts: list[dict] | None = None,
                 save: bool = True):
        self.scan = scan
        self.start_gate = start_gate
        self.fonts = fonts or []
        self.submit = submit
        self.save = save
        self.confirm = confirm
        self.done = done
        self.calls: list[str] = []
        self.screenshots = 0
        self._scan_index = 0

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):
        self.calls.append(expression)
        if CALL_SCAN in expression:
            payload = self.scan
            if isinstance(payload, list):
                index = min(self._scan_index, len(payload) - 1)
                self._scan_index += 1
                payload = payload[index]
            return json.dumps(payload, ensure_ascii=False)
        if CALL_START in expression:
            return self.start_gate
        if CALL_APPLY in expression:
            return json.dumps({"clicked": expression.count('"i":')})
        if CALL_SUBMIT in expression:
            return self.submit
        if CALL_SAVE in expression:
            return self.save
        if CALL_CONFIRM in expression:
            return self.confirm
        if CALL_DONE in expression:
            return self.done
        if CALL_FONTS in expression:
            return json.dumps(self.fonts, ensure_ascii=False)
        if CALL_SCROLL in expression:
            return True
        raise AssertionError("unexpected expression: " + expression[:80])

    def screenshot_jpeg(self, quality: int = 70) -> bytes:
        self.screenshots += 1
        return b"jpeg-bytes"

    def url(self) -> str:
        return "https://mooc1.chaoxing.com/mooc-ans/knowledge/cards"


def option(letter: str, text: str) -> dict[str, str]:
    return {"L": letter, "text": text}


def question(index: int, kind: str = "single", stem: str = "1+1=?",
             options=None, encrypted: bool = False, revealed: bool = False) -> dict:
    if options is None:
        options = [option("A", "1"), option("B", "2")]
    return {
        "i": index,
        "kind": kind,
        "stem": stem,
        "options": options,
        "hasInput": False,
        "encrypted": encrypted,
        "revealed": revealed,
    }


def scan_payload(questions, best: str = "1", marked: bool = False) -> dict:
    docs = [{"path": "", "kind": "other", "count": 0}]
    if best:
        docs.append({"path": best, "kind": "quiz", "count": len(questions)})
    return {"docs": docs, "marked": marked, "best": best, "questions": questions}


def test_no_quiz_page_is_unsupported():
    page = FakePage({"docs": [{"path": "", "kind": "other", "count": 0}],
                     "marked": False, "best": None, "questions": []})
    result = answer_chapter_quiz(page, FakeControl(), FakeClient())
    assert result == {"status": STATUS_UNSUPPORTED, "answered": 0, "total": 0,
                      "reason": "no_questions"}
    assert not any(CALL_SUBMIT in call for call in page.calls)


def test_single_choice_is_saved_without_submitting_in_assist_mode():
    page = FakePage(scan_payload([question(1)]))
    client = FakeClient(choice=1)
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_ANSWERED
    assert result["answered"] == 1
    assert result["total"] == 1
    assert result["reason"] == "assist_saved"
    assert client.choice_calls[0][0] == "1+1=?"
    assert any(CALL_APPLY in call and '"letter": "B"' in call for call in page.calls)
    assert any(CALL_SAVE in call for call in page.calls)
    assert not any(CALL_SUBMIT in call for call in page.calls)


def test_assist_reports_an_unavailable_draft_save():
    page = FakePage(scan_payload([question(1)]), save=False)
    result = answer_chapter_quiz(page, FakeControl(), FakeClient(choice=1))
    assert result["status"] == STATUS_ANSWERED
    assert result["reason"] == "save_unavailable"
    assert any(CALL_SAVE in call for call in page.calls)
    assert not any(CALL_SUBMIT in call for call in page.calls)


def test_multi_choice_clicks_every_selected_letter():
    page = FakePage(scan_payload([question(1, kind="multi", options=[option("A", "1"),
                                                                  option("B", "2"),
                                                                  option("C", "3")])]))
    client = FakeClient(multi=[0, 2])
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_ANSWERED
    assert result["answered"] == 1
    assert client.choice_calls == []
    assert client.multi_calls[0][0] == "1+1=?"
    assert any(CALL_APPLY in call and '"letters": ["A", "C"]' in call for call in page.calls)


def test_multi_choice_without_enough_letters_is_left_to_the_user():
    page = FakePage(scan_payload([question(1, kind="multi")]))
    client = FakeClient(multi=[1])
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_SKIPPED
    assert result["answered"] == 0
    assert result["reason"] == "no_confident_answer"
    assert client.multi_calls != []
    assert not any(CALL_APPLY in call for call in page.calls)


def test_image_question_is_read_from_a_screenshot():
    page = FakePage(scan_payload([question(1, encrypted=True, stem="")]))
    client = FakeClient(choice=1)
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_ANSWERED
    assert result["answered"] == 1
    assert page.screenshots == 1
    assert any(CALL_SCROLL in call for call in page.calls)
    stem, options, image = client.choice_calls[0]
    assert stem == ""
    # The option texts on a re-encoded paper are glyphs, not characters; only the letters
    # go to the model, which reads the answer off the picture.
    assert options == ("A", "B")
    assert image == b"jpeg-bytes"


def test_a_webfont_paper_is_answered_from_pictures():
    # font-cxsecret re-encodes the text through a downloadable face; the DOM text of such a
    # card looks like ordinary Chinese and would otherwise be sent to the model verbatim.
    payload = scan_payload([question(1, stem="国家安全的内涵是什么")])
    payload["webfont"] = True
    page = FakePage(payload)
    client = FakeClient(choice=0)
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_ANSWERED
    assert page.screenshots == 1
    assert client.choice_calls[0][0] == ""
    assert client.choice_calls[0][1] == ("A", "B")


def test_unparsable_answer_is_never_clicked():
    page = FakePage(scan_payload([question(1)]))
    client = FakeClient(choice=None)
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_SKIPPED
    assert result["answered"] == 0
    assert result["reason"] == "no_confident_answer"
    assert not any(CALL_APPLY in call for call in page.calls)


def test_auto_mode_submits_when_fully_covered():
    page = FakePage(scan_payload([question(1)]), submit=True, confirm="exact", done=True)
    result = answer_chapter_quiz(page, FakeControl(), FakeClient(choice=0), mode="auto")
    assert result["status"] == STATUS_SUBMITTED
    assert result["answered"] == 1
    assert result["reason"] == "verified"
    assert not any(CALL_SAVE in call for call in page.calls)
    assert any(CALL_SUBMIT in call for call in page.calls)
    assert any(CALL_CONFIRM in call for call in page.calls)
    assert any(CALL_DONE in call for call in page.calls)


def test_auto_mode_refuses_to_submit_below_cover_rate():
    questions = [question(1), question(2, kind="multi"), question(3, kind="multi")]
    page = FakePage(scan_payload(questions), submit=True)
    result = answer_chapter_quiz(page, FakeControl(), FakeClient(choice=0), mode="auto")
    assert result["status"] == STATUS_ANSWERED
    assert result["answered"] == 1
    assert result["total"] == 3
    assert result["reason"] == "coverage_low_saved"
    assert any(CALL_SAVE in call for call in page.calls)
    assert not any(CALL_SUBMIT in call for call in page.calls)


def test_lazy_cards_are_waited_for(clocked):
    empty = scan_payload([], best="1")
    loaded = scan_payload([question(1)])
    page = FakePage([empty, loaded])
    control = clocked
    result = answer_chapter_quiz(page, control, FakeClient(choice=0))
    assert result["status"] == STATUS_ANSWERED
    assert control.slept, "the scan must poll before giving up"


def test_revealed_question_is_never_counted_or_clicked():
    page = FakePage(scan_payload([question(1, revealed=True)]))
    result = answer_chapter_quiz(page, FakeControl(), FakeClient(choice=0))
    assert result["status"] == STATUS_SKIPPED
    assert result["reason"] == "no_confident_answer"


def test_invalid_mode_is_rejected():
    with pytest.raises(ValueError):
        answer_chapter_quiz(FakePage(scan_payload([])), FakeControl(), FakeClient(), mode="yolo")


def test_disabled_channel_skips_every_question():
    page = FakePage(scan_payload([question(1)]))
    client = FakeClient(fail=AIError(ERROR_AI_DISABLED))
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_SKIPPED
    assert result["reason"] == "ai_disabled"


def test_marked_page_is_not_answered():
    page = FakePage({"docs": [{"path": "", "kind": "marked", "count": 0}],
                     "marked": True, "best": None, "questions": []})
    result = answer_chapter_quiz(page, FakeControl(), FakeClient())
    assert result["status"] == STATUS_UNSUPPORTED
    assert result["reason"] == "marked_attempt"


def test_fill_question_is_typed_into_the_inputs():
    page = FakePage(scan_payload([question(1, kind="fill", stem="中国的首都是哪里？")]))
    client = FakeClient(fill="北京")
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_ANSWERED
    assert client.fill_calls == ["中国的首都是哪里？"]
    assert any(CALL_APPLY in call and '"text": "北京"' in call for call in page.calls)


def test_empty_fill_answer_is_skipped():
    page = FakePage(scan_payload([question(1, kind="fill")]))
    result = answer_chapter_quiz(page, FakeControl(), FakeClient(fill=""))
    assert result["status"] == STATUS_SKIPPED
    assert not any(CALL_APPLY in call for call in page.calls)


def test_auto_mode_reports_answered_when_the_submit_was_not_confirmed(clocked):
    page = FakePage(scan_payload([question(1)]), submit=True, confirm="exact", done=False)
    result = answer_chapter_quiz(page, clocked, FakeClient(choice=0), mode="auto")
    assert result["status"] == STATUS_ANSWERED
    assert result["reason"] == "submit_unconfirmed"
    assert any(CALL_SUBMIT in call for call in page.calls)
    assert any(CALL_DONE in call for call in page.calls)


# --------------------------------------------------------------------------- #
# answer-channel parsing rules
# --------------------------------------------------------------------------- #
@pytest.fixture()
def settings_root(monkeypatch):
    """A settings directory the test may write to.

    pytest's tmp_path is unusable here: the sandbox refuses to enumerate the
    shared temp base. The repository tree is writable, so the directory lives
    beside this file and is removed afterwards.
    """
    root = Path(__file__).resolve().parent / (".tmp-ai-" + uuid.uuid4().hex)
    root.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(root))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("reply, expected", [
    ("B", 1),
    ("b", 1),
    ("选项 B", 1),
    ("B. 2", 1),
    ("2", 1),
    ("AB", None),
    ("A 或 B", None),
    ("", None),
    ("?", None),
    ("E", None),
    ("我想应该是 A", 0),
])
def test_parse_choice(reply, expected):
    assert parse_choice(reply, 4) == expected


def test_parse_fill_strips_labels_and_refuses_hedges():
    assert parse_fill("答案：北京") == "北京"
    assert parse_fill("上海\n因为它是直辖市") == "上海"
    assert parse_fill("?") == ""
    assert parse_fill("") == ""


def test_settings_round_trip_and_key_never_returned(settings_root):
    saved = save_settings({
        "enabled": True,
        "provider_id": "acme",
        "model": "demo-model",
        "providers": [{
            "id": "acme",
            "label": "Acme",
            "base_url": "https://api.example.com/v1/",
            "models": ["demo-model"],
            "api_key": "secret-key",
        }],
    })
    provider = saved.active
    assert provider is not None
    assert provider.base_url == "https://api.example.com/v1"
    assert provider.api_key == "secret-key"
    payload = saved.as_payload()
    assert payload["has_api_key"] is True
    assert "secret-key" not in json.dumps(payload)
    assert "secret-key" not in repr(saved)
    # DeepSeek ships as a read-only preset; nothing is stored until it is added.
    assert [preset["id"] for preset in payload["presets"]] == ["deepseek"]
    assert payload["providers"][0]["id"] == "acme"

    loaded = load_settings()
    assert loaded == saved


def test_saving_without_key_keeps_the_stored_one(settings_root):
    first = {"id": "acme", "label": "Acme", "base_url": "https://api.example.com",
             "models": ["m"]}
    save_settings({"enabled": True, "provider_id": "acme", "model": "m",
                   "providers": [dict(first, api_key="keep-me")]})
    again = save_settings({"enabled": False, "provider_id": "acme", "model": "m",
                           "providers": [dict(first)]})
    provider = again.active
    assert provider is not None
    assert provider.api_key == "keep-me"
    assert again.enabled is False


def test_plain_http_is_rejected(settings_root):
    with pytest.raises(AIError):
        save_settings({"enabled": True, "base_url": "http://api.example.com", "model": "m"})


def test_practice_page_start_gate_is_clicked_when_the_paper_is_empty():
    """A 练习 set opens on 开始练习: the scan is empty, so the gate has to be passed."""
    page = FakePage([scan_payload([], best=""), scan_payload([question(1)])],
                    start_gate="0|开始练习")
    result = answer_chapter_quiz(page, FakeControl(), FakeClient())
    assert result["status"] == STATUS_ANSWERED
    assert sum(CALL_START in call for call in page.calls) == 1


def test_quiz_page_is_not_probed_for_a_start_gate():
    """A 章节测验 has no gate; asking for one would click the first 继续学习 button it saw."""
    page = FakePage(scan_payload([question(1)]), start_gate="0|开始练习")
    answer_chapter_quiz(page, FakeControl(), FakeClient())
    assert not any(CALL_START in call for call in page.calls)


def test_enabled_without_key_fails_closed():
    client = AIClient(AISettings(enabled=True, base_url="https://api.example.com", model="m"))
    with pytest.raises(AIError) as caught:
        client.ask("hello")
    assert caught.value.code == ERROR_AI_DISABLED


def test_inline_data_images_survive_question_parsing():
    raw = question(1, options=[
        {"L": "A", "text": "", "img": "data:image/png;base64,AAAA"},
        {"L": "B", "text": "plain"},
    ])
    raw["images"] = ["data:image/jpeg;base64,BBBB"]
    parsed = quiz_module._question(raw, 1)
    assert parsed is not None
    assert parsed.images == ("data:image/jpeg;base64,BBBB",)
    assert parsed.option_images == ("data:image/png;base64,AAAA",)


@pytest.fixture()
def paper_root():
    """A writable directory beside the test file (tmp_path is blocked here)."""
    root = Path(__file__).resolve().parent / (".tmp-paper-" + uuid.uuid4().hex)
    root.mkdir(parents=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_encrypted_screenshot_is_written_beside_the_paper(paper_root, monkeypatch):
    from studyflow.core import paths
    monkeypatch.setattr(paths, "install_root", lambda: paper_root)
    page = FakePage(scan_payload([question(1, encrypted=True, stem="")]))
    result = answer_chapter_quiz(page, FakeControl(), FakeClient(choice=1))
    assert result["status"] == STATUS_ANSWERED
    paper_path = Path(result["paper"])
    assert paper_path.parent == paper_root / "StudyFlow题目"
    assert (paper_path.parent / "q1-card.jpg").read_bytes() == b"jpeg-bytes"
    assert "![题目截图](q1-card.jpg)" in paper_path.read_text("utf-8")


def test_encrypted_markdown_uses_the_screenshot_transcript(paper_root, monkeypatch):
    from studyflow.core import paths
    monkeypatch.setattr(paths, "install_root", lambda: paper_root)
    page = FakePage(scan_payload([question(1, encrypted=True, stem="以下物品惌,惑惏惒禁携惍惎使用惐是")]))
    transcript = "以下物品中，宿舍严禁携带或使用的是（ ）。\nA. 酒精炉\nB. 热得快"
    client = FakeClient(choice=1, transcript=transcript)
    result = answer_chapter_quiz(page, FakeControl(), client)
    assert result["status"] == STATUS_ANSWERED
    assert client.transcribe_calls == [b"jpeg-bytes"]
    text = Path(result["paper"]).read_text("utf-8")
    assert "以下文字由题目截图逐字转写" in text
    assert "以下物品中，宿舍严禁携带或使用的是" in text
    assert "惌,惑惏惒" not in text
    assert "勿直接阅读" not in text


class ClipFailsPage:
    """A page whose cropped capture fails but whose viewport capture works."""

    def __init__(self) -> None:
        self.clips: list[dict | None] = []

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):
        return json.dumps({"x": 10, "y": 20, "width": 300, "height": 200})

    def screenshot_jpeg(self, quality: int = 70, *, clip=None) -> bytes:
        self.clips.append(clip)
        if clip is not None:
            raise RuntimeError("clip outside viewport")
        return b"viewport-jpeg"


def test_card_shot_falls_back_to_the_viewport_when_the_clip_fails():
    page = ClipFailsPage()
    assert quiz_module._card_shot(page, "1", 1) == b"viewport-jpeg"
    assert len(page.clips) == 3


class TinyClipPage:
    """A page whose crop is a near-blank frame but whose viewport has content."""

    def __init__(self) -> None:
        self.clips: list[dict | None] = []

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):
        return json.dumps({"x": 10, "y": 20, "width": 300, "height": 200})

    def screenshot_jpeg(self, quality: int = 70, *, clip=None) -> bytes:
        self.clips.append(clip)
        return b"x" * 100 if clip is not None else b"y" * 1000


def test_tiny_clip_is_replaced_with_the_larger_viewport_shot():
    page = TinyClipPage()
    assert quiz_module._card_shot(page, "1", 1) == b"y" * 1000
    assert len(page.clips) == 2


class ViewportClipPage:
    def __init__(self, shot: bytes = b"v" * 9000) -> None:
        self.shot = shot
        self.view_clips: list[dict | None] = []

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):
        return json.dumps({"x": 12, "y": 24, "width": 320, "height": 240})

    def screenshot_jpeg(self, quality: int = 70, *, clip=None):
        return b"full-frame"

    def screenshot_jpeg_viewport(self, quality: int = 70, *, clip=None):
        self.view_clips.append(clip)
        return self.shot


def test_card_shot_uses_a_fast_viewport_crop_when_supported():
    page = ViewportClipPage()
    assert quiz_module._card_shot(page, "0.0.0", 1) == b"v" * 9000
    assert page.view_clips == [{"x": 12.0, "y": 24.0, "width": 320.0,
                                "height": 240.0, "scale": 2}]


def test_paper_saves_inline_stem_and_option_images(paper_root):
    from studyflow.platforms.xuexitong.browser import paper as paper_module

    parsed = quiz_module.Question(
        index=1, kind="single", stem="", options=(("A", ""), ("B", "")),
        has_input=False, encrypted=True, revealed=False,
        images=("data:image/png;base64,AAAA",),
        option_images=("", "data:image/jpeg;base64,BBBB"),
    )
    written = paper_module.write_paper(
        base_dir=paper_root, questions=[parsed], course="课程", chapter="章节",
        mode="assist", answers={1: "B"}, shots={1: b"jpeg-bytes"},
    )
    assert written is not None
    text = written.read_text("utf-8")
    assert "![题目截图](q1-card.jpg)" in text
    assert "![题干图1](q1-stem-1.png)" in text
    assert "![B](q1-optB.jpg)" in text
    assert (written.parent / "q1-stem-1.png").read_bytes() == b"\x00\x00\x00"
    assert (written.parent / "q1-optB.jpg").read_bytes() == b"\x04\x10\x41"


FIXTURES = Path(__file__).resolve().parent / "fixtures"

_Q1_RAW = "以下物品惌,惑惏惒禁携惍惎使用惐是( )。（5.0分）"
_Q1_TEXT = "以下物品中,宿舍严禁携带或使用的是( )。（5.0分）"
_Q2_RAW = "下图惘惙惕电行为中,惖惓合宿惏惕电惗全规范的是( )。（5.0分）"
_Q2_TEXT = "下图四处用电行为中,不符合宿舍用电安全规范的是( )。（5.0分）"
_Q3_RAW = "在宿舍惌,惚惞厝为惛惝会引发火灾惐是( )。（5.0分）"
_Q3_TEXT = "在宿舍中,以下行为可能会引发火灾的是( )。（5.0分）"


def _cxsecret_font() -> dict:
    data = base64.b64encode((FIXTURES / "cxsecret-sample.ttf").read_bytes()).decode("ascii")
    return {"family": "font-cxsecret", "data": data}


def test_cxsecret_font_decodes_the_live_chapter_stems():
    from studyflow.platforms.xuexitong.browser import cxsecret

    mapping = cxsecret.glyph_map((FIXTURES / "cxsecret-sample.ttf").read_bytes())
    assert len(mapping) >= 18
    assert cxsecret.decode_text(_Q1_RAW, mapping) == _Q1_TEXT
    assert cxsecret.decode_text(_Q2_RAW, mapping) == _Q2_TEXT
    assert cxsecret.decode_text(_Q3_RAW, mapping) == _Q3_TEXT


def test_decoded_plain_text_question_moves_to_the_text_channel(paper_root, monkeypatch):
    from studyflow.core import paths
    monkeypatch.setattr(paths, "install_root", lambda: paper_root)
    raw = question(3, kind="multi", stem="", options=[
        option("A", "大量囤积指甲油"),
        option("B", "将空气清新剂放在有日照的阳台上"),
        option("C", "用LED小彩灯装饰书桌和床"),
        option("D", "在床上边玩手机边充电"),
    ])
    raw.update({"rawStem": _Q3_RAW, "encrypted": True})
    payload = scan_payload([raw])
    payload["webfont"] = True
    page = FakePage(payload, fonts=[_cxsecret_font()])
    client = FakeClient(multi=[0, 1, 2])
    result = answer_chapter_quiz(page, FakeControl(), client)

    assert result["status"] == STATUS_ANSWERED
    assert page.screenshots == 0
    assert client.multi_calls[0][0] == _Q3_TEXT
    assert client.multi_calls[0][1] == (
        "大量囤积指甲油", "将空气清新剂放在有日照的阳台上",
        "用LED小彩灯装饰书桌和床", "在床上边玩手机边充电",
    )
    assert client.transcribe_calls == []
    text = Path(result["paper"]).read_text("utf-8")
    assert _Q3_TEXT in text
    assert "惌,惚惞厝为" not in text
    assert "由题目截图逐字转写" not in text


def test_decoded_picture_question_keeps_vision_and_real_stem(paper_root, monkeypatch):
    from studyflow.core import paths
    monkeypatch.setattr(paths, "install_root", lambda: paper_root)
    img = "data:image/png;base64,AAAA"
    raw = question(1, kind="multi", stem="", options=[
        {"L": "A", "text": "", "img": img},
        {"L": "B", "text": "", "img": img},
        {"L": "C", "text": "", "img": img},
        {"L": "D", "text": "", "img": img},
    ])
    raw.update({
        "rawStem": _Q1_RAW,
        "encrypted": True,
        "images": [img, img, img, img],
    })
    payload = scan_payload([raw])
    payload["webfont"] = True
    page = FakePage(payload, fonts=[_cxsecret_font()])
    client = FakeClient(multi=[0, 1, 3])
    result = answer_chapter_quiz(page, FakeControl(), client)

    assert result["status"] == STATUS_ANSWERED
    assert page.screenshots == 1
    assert client.multi_calls[0][0] == _Q1_TEXT
    assert client.multi_calls[0][1] == ("A", "B", "C", "D")
    assert client.multi_calls[0][2] == b"jpeg-bytes"
    assert client.transcribe_calls == []
    text = Path(result["paper"]).read_text("utf-8")
    assert _Q1_TEXT in text
    assert "惌,惑惏惒" not in text
    assert "由题目截图逐字转写" not in text
    assert "![题目截图]" not in text


def test_single_stem_picture_is_sent_instead_of_a_crop(paper_root, monkeypatch):
    from studyflow.core import paths
    monkeypatch.setattr(paths, "install_root", lambda: paper_root)
    raw = question(2, kind="multi", stem="", options=[
        option("A", "图中A处"), option("B", "图中B处"),
        option("C", "图中C处"), option("D", "图中D处"),
    ])
    raw.update({
        "rawStem": _Q2_RAW,
        "encrypted": True,
        "images": ["data:image/png;base64,BBBB"],
    })
    payload = scan_payload([raw])
    payload["webfont"] = True
    page = FakePage(payload, fonts=[_cxsecret_font()])
    client = FakeClient(multi=[0, 1, 2, 3])
    result = answer_chapter_quiz(page, FakeControl(), client)

    assert result["status"] == STATUS_ANSWERED
    assert page.screenshots == 0
    assert client.multi_calls[0][0] == _Q2_TEXT
    assert client.multi_calls[0][2] == b"\x04\x10A"
