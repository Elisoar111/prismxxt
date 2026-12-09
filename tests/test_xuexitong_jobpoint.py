"""prismxxt StudyFlow：学习通任务点度量层（jobpoint.py）的离线测试。

度量层存在的唯一理由是平台自己的计数全不可信：jobUnfinishCount 在 studentstudy 上
根本不存在、getJobCount() 于是恒为 0、knowledgeJobCount 是「已完成数」而不是总数、
「已完成任务点 d/t」是整个课程的口径。所以这里既验证枚举与计数来自任务点列表本身，
也验证即便页面给出了那些计数，结论也不会被它们带走。
"""

from __future__ import annotations

import dataclasses
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from studyflow.platforms.xuexitong.browser import chaoxing as cs  # noqa: E402
from studyflow.platforms.xuexitong.browser import jobpoint as jp  # noqa: E402
from studyflow.platforms.xuexitong.browser.control import TaskControl  # noqa: E402

CHAPTER_URL = "https://mooc1.chaoxing.com/mooc-ans/knowledge/cards?courseid=100&chapterId=777&num=0"

TABS_TWO = [
    {"index": 1, "label": "1课程视频", "active": False, "markedDone": True, "onclick": ""},
    {"index": 2, "label": "2章节测验", "active": True, "markedDone": False, "onclick": ""},
]

POINT_VIDEO_DONE = {
    "order": 0,
    "done": True,
    "url": "https://mooc1.chaoxing.com/ananas/modules/video/index.html",
    "inView": True,
    "label": "课程视频",
}

POINT_QUIZ = {
    "order": 1,
    "done": False,
    "url": "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=9",
    "work": True,
    "inView": True,
    "label": "章节测验",
}


class InstantControl(TaskControl):
    """立即返回的 sleep，保证测试不花等待时间。"""

    def sleep(self, seconds, *, slice_seconds=0.2):  # noqa: ANN001, ANN201
        self.throw_if_stopped()


class FakePage:
    """按 @sf-* 标记返回预置结果的假页面（duck-typed cdp.Page）。"""

    def __init__(self, responses=None, url=CHAPTER_URL) -> None:
        self.responses = dict(responses or {})
        self.current_url = url
        self.expressions: list = []

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):  # noqa: ANN001
        self.expressions.append(expression or "")
        match = re.search("@sf-[a-z-]+", expression or "")
        if match is None:
            raise AssertionError("没有标记的表达式")
        key = match.group(0)
        if key not in self.responses:
            raise AssertionError("缺少预置结果: " + key)
        value = self.responses[key]
        if callable(value):
            return value(expression)
        if isinstance(value, Exception):
            raise value
        return value

    def url(self):
        return self.current_url

    def navigate(self, url, *, wait=True, timeout=45.0):  # noqa: ANN001
        self.current_url = url

    def count(self, marker):
        return sum(1 for item in self.expressions if marker in item)


def make_xp(page):
    page_object = cs.XuexitongPage(page, control=InstantControl())
    page_object.OPEN_TIMEOUT = 0.1
    page_object.TAB_TIMEOUT = 0.05
    page_object.POLL_INTERVAL = 0.01
    return page_object


def tabbed(responses=None):
    base = {
        "@sf-task-tabs": TABS_TWO,
        "@sf-job-points": [POINT_QUIZ],
        "@sf-page-done": False,
        "@sf-chapter-list": [],
    }
    base.update(responses or {})
    return FakePage(base)


class XuexitongEnumerateTest(unittest.TestCase):
    """枚举：未完成和已完成都要在，顺序就是页面顺序。"""

    def test_枚举按页面顺序给出全部任务点(self):
        points = jp.enumerate_task_points(make_xp(tabbed()))
        self.assertEqual([point.tab_index for point in points], [1, 2])
        self.assertEqual([point.done for point in points], [True, False])
        self.assertEqual([point.kind for point in points], ["video", "quiz"])
        self.assertEqual([point.label for point in points], ["1课程视频", "2章节测验"])
        for point in points:
            self.assertTrue(point.uid.startswith("tab-"))

    def test_只取未完成的(self):
        pending = jp.unfinished_task_points(make_xp(tabbed()))
        self.assertEqual([point.tab_index for point in pending], [2])
        self.assertEqual(pending[0].kind, "quiz")

    def test_任务点全完成时未完成列表为空(self):
        tabs = [
            {"index": 1, "label": "1课程视频", "active": True, "markedDone": True, "onclick": ""},
        ]
        points = jp.enumerate_task_points(make_xp(tabbed({"@sf-task-tabs": tabs})))
        self.assertEqual(len(points), 1)
        self.assertEqual(jp.unfinished_task_points(make_xp(tabbed({"@sf-task-tabs": tabs}))), [])

    def test_任务点是冻结数据类(self):
        point = jp.enumerate_task_points(make_xp(tabbed()))[0]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            point.done = False  # type: ignore[misc]

    def test_非分页章节退化为卡片列表(self):
        page = FakePage(
            {
                "@sf-task-tabs": [],
                "@sf-job-points": [POINT_VIDEO_DONE, POINT_QUIZ],
                "@sf-page-done": False,
            }
        )
        points = jp.enumerate_task_points(make_xp(page))
        self.assertEqual([point.tab_index for point in points], [0, 0])
        self.assertEqual([point.kind for point in points], ["video", "quiz"])
        self.assertEqual([point.done for point in points], [True, False])
        for point in points:
            self.assertTrue(point.uid.startswith("card-"))

    def test_接受裸页面对象(self):
        points = jp.enumerate_task_points(tabbed())
        self.assertEqual(len(points), 2)

    def test_没有任务点时为空(self):
        page = FakePage({"@sf-task-tabs": [], "@sf-job-points": [], "@sf-page-done": None})
        self.assertEqual(jp.enumerate_task_points(make_xp(page)), [])


class XuexitongCompletionTest(unittest.TestCase):
    """完成度只从任务点列表数出来，绝不读平台聚合计数。"""

    def test_完成数来自任务点列表(self):
        self.assertEqual(jp.chapter_completion(make_xp(tabbed())), (1, 2))

    def test_即使平台计数说没有未完成也不采信(self):
        # 这是实测过的三种假象：计数输入不存在、getJobCount 恒 0、knowledgeJobCount 是
        # 已完成数。任务点列表说还有 1 个没做完，答案就必须是 (1, 2)。
        page = tabbed(
            {
                "@sf-aggregates": {
                    "jobUnfinishCount": 0,
                    "getJobCount": 0,
                    "knowledgeJobCount": 11,
                    "catalogProgress": [40, 40],
                }
            }
        )
        self.assertEqual(jp.chapter_completion(make_xp(page)), (1, 2))

    def test_平台计数只作诊断返回(self):
        page = tabbed({"@sf-aggregates": {"jobUnfinishCount": None, "getJobCount": 0, "knowledgeJobCount": 5, "catalogProgress": [7, 12]}})
        counters = jp.platform_counters(make_xp(page))
        self.assertEqual(counters["getJobCount"], 0)
        self.assertEqual(counters["knowledgeJobCount"], 5)
        self.assertEqual(counters["catalogProgress"], [7, 12])
        self.assertIsNone(counters["jobUnfinishCount"])

    def test_计数器读不到时全为空值(self):
        page = tabbed({"@sf-aggregates": RuntimeError("no aggregate")})
        counters = jp.platform_counters(page)
        self.assertEqual(
            counters,
            {"jobUnfinishCount": None, "getJobCount": None, "knowledgeJobCount": None, "catalogProgress": None},
        )

    def test_空章节是零不是完成(self):
        page = FakePage({"@sf-task-tabs": [], "@sf-job-points": [], "@sf-page-done": None})
        self.assertEqual(jp.chapter_completion(make_xp(page)), (0, 0))

    def test_全部完成(self):
        tabs = [
            {"index": 1, "label": "1课程视频", "active": True, "markedDone": True, "onclick": ""},
        ]
        self.assertEqual(jp.chapter_completion(make_xp(tabbed({"@sf-task-tabs": tabs}))), (1, 1))


if __name__ == "__main__":
    unittest.main()
