"""Course remaining count is read-only and never assumes unobserved work is done."""
import json

import pytest
from bs4 import BeautifulSoup
from studyflow.platforms.xuexitong import adapter

COURSE = "10:20:30"
CHAPTER = '<div class="chapter_unit"><li><div id="cur42"><a class="clicktitle">第一节</a></div></li></div>'


class FakeSession:
    def __init__(self, html, cards=()):
        self.html = html
        self.cards = list(cards)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def close(self):
        pass

    def get(self, url, *, params, allow_redirects, **_kwargs):
        assert not allow_redirects
        self.calls.append((url, params))
        if url == adapter.CHAPTERS_URL:
            assert params["courseid"] == "10" and params["clazzid"] == "20"
            body = self.html
        else:
            assert url == adapter.CARDS_URL and params["knowledgeid"] == "42"
            body = "mArg=" + json.dumps({"attachments": self.cards if not params["num"] else []}) + ";"
        return type("Response", (), {"status_code": 200, "is_redirect": False, "text": body})()


@pytest.mark.parametrize(("completed", "expected"), [(34, 34), (68, 0)])
def test_official_count_uses_total_minus_completed_without_opening_cards(monkeypatch, completed, expected):
    session = FakeSession(f"<header>已完成任务点 <b>{completed}</b> / <b>68</b></header>" + CHAPTER)
    monkeypatch.setattr(adapter, "_session", lambda: session)
    got = adapter.XuexitongAdapter().pending_tasks(COURSE)
    assert got == {"pending": expected, "tasks": [], "checked_chapters": 0,
                   "pending_chapters": None, "truncated": False, "errors": 0,
                   "source": "course_counter"}
    assert [url for url, _ in session.calls] == [adapter.CHAPTERS_URL]


@pytest.mark.parametrize("html", [
    "<p>34/68</p>",
    "<p>已完成任务点 69/68</p>",
    "<p>已完成任务点 34/68</p><p>任务点进度 12/68</p>",
    '<div class="chapter_unit">已完成任务点 2/4</div>',
])
def test_non_authoritative_ratios_are_unknown(html):
    assert adapter.XuexitongAdapter._official_pending(BeautifulSoup(html, "html.parser")) is None


def test_fallback_counts_only_evidenced_pending_jobs_and_caps_only_the_sample(monkeypatch):
    cards = [{"type": "video", "jobid": str(i), "isPassed": False} for i in range(24)]
    cards += [{"type": "video", "jobid": "90"},
              {"type": "video", "jobid": "91", "job": False, "isPassed": False},
              {"type": "video", "jobid": "92", "isPassed": True},
              {"type": "video", "objectId": "unbound", "isPassed": False}, cards[0]]
    session = FakeSession(CHAPTER, cards)
    monkeypatch.setattr(adapter, "_session", lambda: session)
    got = adapter.XuexitongAdapter().pending_tasks(COURSE)
    assert got["pending"] == 24 and len(got["tasks"]) == 20
    assert (got["source"], got["truncated"], got["checked_chapters"]) == ("chapter_scan", True, 1)


def test_empty_or_unrecognized_response_does_not_prove_zero_remaining(monkeypatch):
    session = FakeSession("<main>课程数据暂未返回</main>")
    monkeypatch.setattr(adapter, "_session", lambda: session)
    got = adapter.XuexitongAdapter().pending_tasks(COURSE)
    assert (got["pending"], got["source"], got["truncated"]) == (0, "chapter_scan", True)
