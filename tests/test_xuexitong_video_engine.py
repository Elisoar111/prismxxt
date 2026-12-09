"""Video playback, stall handling and completion gating, without a browser.

Every page here is a fake that records the injected expressions and replays canned
player states, so the tests below pin down the decisions (when is a video finished,
when is it stuck, when has the page been left) rather than the DOM.
"""
from __future__ import annotations

import pytest

from studyflow.platforms.xuexitong.browser.control import TaskAborted
from studyflow.platforms.xuexitong.browser.keepalive import Keepalive
from studyflow.platforms.xuexitong.browser.video import (
    ERROR_VIDEO_INCOMPLETE,
    ERROR_VIDEO_STALLED,
    VideoError,
    VideoSession,
    play_to_end,
    prepare,
    read_video,
)

CHAPTER_A = "https://mooc1.chaoxing.com/knowledge/cards?clazzid=1&courseid=2&chapterId=777"
CHAPTER_B = "https://mooc1.chaoxing.com/knowledge/cards?clazzid=1&courseid=2&chapterId=888"


def state(
    *,
    found: bool = True,
    paused: bool = False,
    current: float = 0.0,
    duration: float = 0.0,
    rate: float = 1.0,
    muted: bool = True,
    finished: bool = False,
    job_finished: bool = False,
) -> dict:
    return {
        "found": found,
        "paused": paused,
        "current": current,
        "duration": duration,
        "rate": rate,
        "muted": muted,
        "finished": finished,
        "jobFinished": job_finished,
        "src": "https://v.chaoxing.com/media/1.mp4",
    }


class FakeControl:
    """Virtual clock: sleep() only moves time, so tests never really wait."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self.stopped = False
        self.paused = False

    def throw_if_stopped(self) -> None:
        if self.stopped:
            raise TaskAborted()

    def wait_while_paused(self) -> None:
        while self.paused:
            self.sleep(0.2)

    def sleep(self, seconds: float, *, slice_seconds: float = 0.2) -> None:
        self.now += float(seconds)
        self.sleeps.append(float(seconds))


class FakeVideoPage:
    def __init__(self, states=None, *, urls=None) -> None:
        self.states = list(states or [])
        self.urls = list(urls or [CHAPTER_A])
        self.expressions: list[str] = []
        self.nudges = 0
        self.reads = 0

    def url(self) -> str:
        # Advancing through the queue is how "the page moved to another chapter" is
        # staged without a browser.
        if len(self.urls) > 1:
            return self.urls.pop(0)
        return self.urls[0]

    def evaluate(self, expression, *, await_promise: bool = True, timeout: float = 30.0):
        self.expressions.append(expression)
        if "ch:video:nudge" in expression:
            self.nudges += 1
            return True
        if "ch:video:read" in expression:
            self.reads += 1
            return self._next(advance=True)
        if "ch:video:prepare" in expression:
            return self._next(advance=False)
        return 1

    def _next(self, *, advance: bool) -> dict:
        if not self.states:
            return state(found=False)
        if advance and len(self.states) > 1:
            return dict(self.states.pop(0))
        return dict(self.states[0])


def test_read_video_returns_the_element_snapshot():
    page = FakeVideoPage([state(current=12.5, duration=600.0, muted=False)])
    session = read_video(page)
    assert isinstance(session, VideoSession)
    assert session.found is True
    assert session.current == 12.5
    assert session.duration == 600.0
    assert session.muted is False


def test_prepare_never_touches_rate_at_the_default_speed():
    page = FakeVideoPage([state(current=3.0, duration=300.0)])
    prepare(page, speed=1.0)
    expression = page.expressions[-1]
    # WANT === 0 means the script never writes playbackRate (a raised rate is detected).
    assert "const WANT = 0.0;" in expression
    assert "if (WANT > 1)" in expression
    assert "v.muted = true" in expression


def test_prepare_writes_rate_only_above_one_x_and_clamps_at_two():
    page = FakeVideoPage([state()])
    prepare(page, speed=1.5)
    assert "const WANT = 1.5;" in page.expressions[-1]
    prepare(page, speed=3.0)
    assert "const WANT = 2.0;" in page.expressions[-1]
    prepare(page, speed=1.0, muted=True)
    assert "MUTE = 1" in page.expressions[-1]
    prepare(page, speed=1.0, muted=False)
    assert "MUTE = 0" in page.expressions[-1]


def test_completed_when_the_element_reports_ended():
    page = FakeVideoPage(
        [state(current=5.0, duration=100.0), state(current=100.0, duration=100.0, finished=True)]
    )
    assert play_to_end(page, FakeControl(), stall_seconds=180.0) == "completed"


def test_completion_follows_the_platform_flag_not_the_clock():
    # Halfway through, but the platform says the point is finished: that is the only
    # signal allowed to end it early.
    page = FakeVideoPage(
        [
            state(current=50.0, duration=100.0, job_finished=False),
            state(current=50.0, duration=100.0, job_finished=False),
            state(current=50.0, duration=100.0, job_finished=True),
        ]
    )
    assert play_to_end(page, FakeControl(), stall_seconds=180.0) == "completed"


def test_near_the_end_without_the_flag_needs_three_confirmations():
    page = FakeVideoPage([state(current=99.0, duration=100.0, job_finished=False)])
    assert play_to_end(page, FakeControl(), stall_seconds=180.0) == "completed"
    # One poll at the tolerance boundary is not enough, by design.
    assert page.reads >= 3


def test_duration_alone_never_completes_a_video():
    page = FakeVideoPage([state(current=10.0, duration=1200.0)])
    with pytest.raises(VideoError) as excinfo:
        play_to_end(page, FakeControl(), stall_seconds=180.0, max_seconds=2.0)
    assert excinfo.value.code == ERROR_VIDEO_INCOMPLETE


def test_stall_nudges_then_gives_up():
    # currentTime never moves: two nudges are allowed, the third attempt fails closed.
    page = FakeVideoPage([state(current=10.0, duration=600.0)])
    with pytest.raises(VideoError) as excinfo:
        play_to_end(page, FakeControl(), stall_seconds=1.0, max_nudges=2)
    assert excinfo.value.code == ERROR_VIDEO_STALLED
    assert page.nudges == 2
    nudge_expression = [e for e in page.expressions if "ch:video:nudge" in e][0]
    # The nudge seeks back to the recorded position and re-issues play().
    assert "v.currentTime = POS" in nudge_expression
    assert "v.paused" in nudge_expression


def test_nudge_does_not_change_the_rate():
    page = FakeVideoPage([state(current=10.0, duration=600.0)])
    with pytest.raises(VideoError):
        play_to_end(page, FakeControl(), stall_seconds=1.0, max_nudges=1)
    nudge_expression = [e for e in page.expressions if "ch:video:nudge" in e][0]
    assert "playbackRate" not in nudge_expression


def test_resumes_a_paused_player_before_any_stall_logic():
    page = FakeVideoPage(
        [
            state(current=20.0, duration=100.0, paused=True),
            state(current=40.0, duration=100.0, paused=False),
            state(current=100.0, duration=100.0, finished=True),
        ]
    )
    control = FakeControl()
    assert play_to_end(page, control) == "completed"
    prepares = [e for e in page.expressions if "ch:video:prepare" in e]
    # One prepare to enter, at least one more to resume the pause.
    assert len(prepares) >= 2


def test_left_when_the_page_moves_to_another_chapter():
    page = FakeVideoPage([state(current=5.0, duration=100.0)], urls=[CHAPTER_A, CHAPTER_B])
    assert play_to_end(page, FakeControl()) == "left"


def test_unsupported_when_there_is_no_video():
    page = FakeVideoPage([state(found=False)])
    assert play_to_end(page, FakeControl()) == "unsupported"


def test_vanished_player_after_progress_is_incomplete_not_completed():
    page = FakeVideoPage([state(current=30.0, duration=100.0), state(found=False)])
    with pytest.raises(VideoError) as excinfo:
        play_to_end(page, FakeControl())
    assert excinfo.value.code == ERROR_VIDEO_INCOMPLETE


def test_vanished_player_with_the_platform_flag_is_completed():
    page = FakeVideoPage([state(current=30.0, duration=100.0), state(found=False, job_finished=True)])
    assert play_to_end(page, FakeControl()) == "completed"


def test_on_tick_reports_about_once_per_second():
    ticks: list[dict] = []
    page = FakeVideoPage(
        [
            state(current=1.0, duration=600.0),
            state(current=2.0, duration=600.0),
            state(current=3.0, duration=600.0),
            state(current=4.0, duration=600.0),
            state(current=5.0, duration=600.0),
            state(current=600.0, duration=600.0, finished=True),
        ]
    )
    assert play_to_end(page, FakeControl(), on_tick=ticks.append) == "completed"
    assert len(ticks) >= 2
    for tick in ticks:
        assert set(tick) == {"position", "duration", "paused", "rate"}


def test_stop_is_honoured_promptly():
    page = FakeVideoPage([state(current=1.0, duration=600.0)])
    control = FakeControl()
    control.stopped = True
    with pytest.raises(TaskAborted):
        play_to_end(page, control)


class _ResumeControl(FakeControl):
    """Starts paused, then "the user presses 继续" after a couple of waits."""

    def __init__(self) -> None:
        super().__init__()
        self.paused = True
        self.waits = 0

    def wait_while_paused(self) -> None:
        while self.paused:
            self.sleep(0.2)
            self.waits += 1
            if self.waits >= 2:
                self.paused = False


def test_pausing_the_task_really_stops_the_player_and_resume_restarts_it():
    page = FakeVideoPage(
        [
            state(current=10.0, duration=100.0),
            state(current=60.0, duration=100.0),
            state(current=100.0, duration=100.0, finished=True),
        ]
    )
    control = _ResumeControl()
    assert play_to_end(page, control) == "completed"
    pauses = [e for e in page.expressions if "ch:video:pause" in e]
    assert pauses, "暂停任务 must pause the page's player, not only the loop"
    assert "v.pause()" in pauses[0]
    prepares = [e for e in page.expressions if "ch:video:prepare" in e]
    # One prepare to enter the video, one more to restart it after 继续.
    assert len(prepares) >= 2
    assert control.waits >= 2


def test_keepalive_tick_never_writes_a_rate():
    page = FakeVideoPage([state()])
    keepalive = Keepalive(page)
    keepalive.start(FakeControl())
    assert keepalive.tick() is True
    joined = "\n".join(page.expressions)
    assert "ch:keep:install" in joined
    assert "ch:keep:tick" in joined
    assert "playbackRate =" not in joined


def test_keepalive_is_silent_while_paused_and_released_by_stop():
    page = FakeVideoPage([state()])
    control = FakeControl()
    keepalive = Keepalive(page)
    keepalive.start(control)
    control.paused = True
    assert keepalive.tick() is False
    keepalive.stop()
    assert any("ch:keep:block" in e for e in page.expressions)
