"""prismxxt StudyFlow：学习通页面操作层（chaoxing.py）的离线测试。

页面层只通过 evaluate() 和页面打交道，所以这里用一个会记录表达式、按 @sf-* 标记
返回预置结果的假页面代替真实浏览器：不联网、不开浏览器、每个用例都在毫秒级完成。
测试同时锁住几条从参考实现里带过来的硬结论：标签走满不等于本章做完、未激活标签
不猜任务点类型、未登录必须显式报错而不是继续点页面。
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from studyflow.platforms.xuexitong.browser import chaoxing as cs  # noqa: E402
from studyflow.platforms.xuexitong.browser.control import TaskControl  # noqa: E402

STUDY_URL = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=100&clazzid=200"


class InstantControl(TaskControl):
    """记录 sleep 但不真正等待的控制对象，让测试不花等待时间。"""

    def __init__(self) -> None:
        super().__init__()
        self.sleeps: list = []

    def sleep(self, seconds, *, slice_seconds=0.2):  # noqa: ANN001, ANN201
        self.sleeps.append(float(seconds))
        self.throw_if_stopped()


class FakePage:
    """按 @sf-* 标记返回预置结果的假页面（duck-typed cdp.Page）。"""

    def __init__(self, responses=None, url=STUDY_URL) -> None:
        self.responses = dict(responses or {})
        self.current_url = url
        self.navigations: list = []
        self.expressions: list = []
        self.follow_navigation = False

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):  # noqa: ANN001
        self.expressions.append(expression or "")
        match = re.search("@sf-[a-z-]+", expression or "")
        if match is None:
            raise AssertionError("没有标记的表达式")
        key = match.group(0)
        if key not in self.responses:
            raise AssertionError("缺少预置结果: " + key)
        value = self.responses[key]
        if isinstance(value, Exception):
            raise value
        return value(expression) if callable(value) else value

    def url(self):
        return self.current_url

    def navigate(self, url, *, wait=True, timeout=45.0):  # noqa: ANN001
        self.navigations.append(url)
        if self.follow_navigation:
            self.current_url = url

    def count(self, marker):
        return sum(1 for item in self.expressions if marker in item)


class FrameFakePage(FakePage):
    """带 studentcourse 帧执行环境的假页面。

    学通目录帧会放宽 document.domain，主文档读不到它；真实实现通过 CDP 在帧内执行。
    """

    def __init__(self, responses=None, url=STUDY_URL, frame_responses=None) -> None:
        super().__init__(responses, url=url)
        self.frame_responses = dict(frame_responses or {})
        self.frame_expressions: list = []

    def evaluate_in_frame(self, url_fragment, expression, *, await_promise=True, timeout=30.0):  # noqa: ANN001
        self.frame_expressions.append(expression or "")
        match = re.search("@sf-[a-z-]+", expression or "")
        if match is None:
            raise AssertionError("没有标记的帧表达式")
        key = match.group(0)
        if key not in self.frame_responses:
            raise AssertionError("缺少预置帧结果: " + key)
        value = self.frame_responses[key]
        if isinstance(value, Exception):
            raise value
        return value(expression) if callable(value) else value

    def count_frame(self, marker):
        return sum(1 for item in self.frame_expressions if marker in item)


def make_page(responses, url=STUDY_URL):
    return FakePage(responses, url=url)


def make_xp(page, control=None):
    page_object = cs.XuexitongPage(page, control=control or InstantControl())
    page_object.OPEN_TIMEOUT = 0.15
    page_object.TAB_TIMEOUT = 0.10
    page_object.POLL_INTERVAL = 0.01
    return page_object


def chapter_row(cid, title, course="100", clazz="200", pending=None, done=False, level=0):
    return {
        "onclick": "toOld('%s','%s','%s');" % (course, cid, clazz),
        "title": title,
        "markedDone": done,
        "pendingKnown": pending is not None,
        "pending": pending or 0,
        "level": level,
    }


def logged_in():
    return {"href": STUDY_URL, "phone": False, "pwd": False, "marker": True, "bodyLength": 900}


CATALOG_HTML = """
<html><body>
  <div class="chapter_unit">
    <ul>
      <li><div id="cur777"><a class="clicktitle">1.1 绪论</a>
        <span class="bntHoverTips">待完成</span></div></li>
      <li><div id="cur778"><a class="clicktitle">1.2 小结</a>
        <span class="bntHoverTips">已完成</span></div></li>
    </ul>
  </div>
</body></html>
"""


class XuexitongLoginTest(unittest.TestCase):
    """登录态判断：只认页面证据，不猜。"""

    def test_跳到通行证页面视为未登录(self):
        page = make_page({"@sf-login-state": {"href": "https://passport2.chaoxing.com/login", "bodyLength": 2000}})
        self.assertFalse(make_xp(page).is_logged_in())

    def test_登录表单在场视为未登录(self):
        page = make_page({"@sf-login-state": {"href": STUDY_URL, "phone": True, "pwd": True, "bodyLength": 2000}})
        self.assertFalse(make_xp(page).is_logged_in())

    def test_空间导航标记视为已登录(self):
        page = make_page({"@sf-login-state": logged_in()})
        self.assertTrue(make_xp(page).is_logged_in())

    def test_没有标记时正文足够长也算已登录(self):
        page = make_page({"@sf-login-state": {"href": STUDY_URL, "bodyLength": 41}})
        self.assertTrue(make_xp(page).is_logged_in())

    def test_正文过短不算已登录(self):
        page = make_page({"@sf-login-state": {"href": STUDY_URL, "bodyLength": 40}})
        self.assertFalse(make_xp(page).is_logged_in())


class XuexitongChapterIdTest(unittest.TestCase):
    """目录行的章节号只能从 toOld 的第二个参数取。"""

    def test_取第二个参数并去掉引号(self):
        self.assertEqual(cs.chapter_id_of('toOld("100","777","200")'), "777")
        self.assertEqual(cs.chapter_id_of("toOld('100', '777', '200');"), "777")

    def test_同一门课的不同章节不会串号(self):
        # 参考实现的教训：onclick 里第一个参数是课程号，全局松散匹配会把所有章节都识别成第一节。
        first = cs.chapter_id_of("toOld('100','501','200');")
        second = cs.chapter_id_of("toOld('100','502','200');")
        self.assertEqual((first, second), ("501", "502"))

    def test_分区表头没有章节号(self):
        self.assertEqual(cs.chapter_id_of(""), "")
        self.assertEqual(cs.chapter_id_of("return false;"), "")


class XuexitongCatalogTest(unittest.TestCase):
    """目录解析：索引、层级、未完成三态。"""

    def test_目录行解析并按顺序编号(self):
        rows = [
            {"onclick": "", "title": "第一章", "level": 0},
            chapter_row("777", "1.1 绪论", level=1),
            chapter_row("778", "1.2 小结", level=1),
        ]
        page = make_page({"@sf-chapter-list": rows})
        nodes = make_xp(page).chapter_nodes()
        self.assertEqual([node["chapter_id"] for node in nodes], ["777", "778"])
        self.assertEqual([node["index"] for node in nodes], [1, 2])
        self.assertEqual([node["title"] for node in nodes], ["1.1 绪论", "1.2 小结"])
        self.assertEqual([node["level"] for node in nodes], [1, 1])

    def test_未完成状态三态(self):
        rows = [
            chapter_row("801", "已完成", done=True, pending=0),
            chapter_row("802", "还有待完成", pending=3),
            chapter_row("803", "页面没说", pending=None),
        ]
        page = make_page({"@sf-chapter-list": rows})
        flags = [node["unfinished"] for node in make_xp(page).chapter_nodes()]
        self.assertEqual(flags, [False, True, None])

    def test_待完成任务点数优先于误加的完成标记(self):
        # 2.2 这类行可能同时带着旧的“已完成”痕迹和真实的待完成计数；
        # 只要页面给出了待完成数，就不能把它当成已完成跳过。
        page = make_page({"@sf-chapter-list": [
            chapter_row("804", "2.2 校园常见的火灾隐患", done=True, pending=2),
        ]})
        nodes = make_xp(page).chapter_nodes()
        self.assertEqual([node["unfinished"] for node in nodes], [True])

    def test_标题被裁剪且折叠空白(self):
        page = make_page({"@sf-chapter-list": [chapter_row("901", "  很长的标题  带   空格 " + "甲" * 80)]})
        node = make_xp(page).chapter_nodes()[0]
        self.assertNotIn("  ", node["title"])
        self.assertEqual(len(node["title"]), 60)


    def test_页面读取失败转换为不可达错误(self):
        # 页面层的错误码是给编排器分支用的，消息里不允许出现地址、cookie 或正文。
        page = make_page({"@sf-chapter-list": RuntimeError("boom https://secret/x?a=1")})
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).chapter_nodes()
        self.assertEqual(ctx.exception.code, cs.ERROR_PAGE_UNREACHABLE)
        self.assertEqual(str(ctx.exception), cs.ERROR_PAGE_UNREACHABLE)
        self.assertNotIn("secret", ctx.exception.detail)


class XuexitongTitleTest(unittest.TestCase):
    """课程名与章节名。"""

    def test_课程名来自页面标题且折叠空白(self):
        page = make_page({"@sf-title": "  高等数学（上）  "})
        self.assertEqual(make_xp(page).course_title(), "高等数学（上）")


class XuexitongKindTest(unittest.TestCase):
    """任务点类型只认参考实现用过的信号。"""

    def test_视频链接(self):
        self.assertEqual(cs.kind_of_job_url("https://mooc1.chaoxing.com/ananas/modules/video/index.html"), "video")
        self.assertEqual(cs.kind_of_job_url("https://p.ananas.chaoxing.com/star3/insertvideo?a=1"), "video")

    def test_视频优先于文档(self):
        # 视频模块的地址里也可能带 modules/，所以判断顺序必须是 video 先于 document。
        self.assertEqual(cs.kind_of_job_url("https://x.chaoxing.com/modules/video/insertdoc/a.pdf"), "video")

    def test_文档链接(self):
        self.assertEqual(cs.kind_of_job_url("https://mooc1.chaoxing.com/ananas/modules/pdf/index.html"), "document")
        self.assertEqual(cs.kind_of_job_url("https://x.chaoxing.com/a/b.pdf"), "document")

    def test_测验链接(self):
        self.assertEqual(cs.kind_of_job_url("https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=9"), "quiz")
        self.assertEqual(cs.kind_of_job_url("https://mooc1.chaoxing.com/mooc-ans/selectWorkQuestionYiPiYue?id=1"), "quiz")

    def test_外链与未知(self):
        self.assertEqual(cs.kind_of_job_url("https://example.com/lesson/1"), "external")
        self.assertEqual(cs.kind_of_job_url("https://mooc1.chaoxing.com/knowledge/cards?num=0"), "unknown")
        self.assertEqual(cs.kind_of_job_url("about:blank"), "unknown")
        self.assertEqual(cs.kind_of_job_url(""), "unknown")

    def test_标签兜底分类(self):
        self.assertEqual(cs.kind_of_label("1课程视频"), "video")
        self.assertEqual(cs.kind_of_label("2章节测验"), "quiz")
        self.assertEqual(cs.kind_of_label("3拓展阅读"), "document")
        self.assertEqual(cs.kind_of_label("4外部链接"), "external")
        self.assertEqual(cs.kind_of_label("5随堂练习"), "practice")
        self.assertEqual(cs.kind_of_label("6章节练习"), "practice")
        # 练习 sits before 测验 in the needle table, or 随堂练习 would read as a quiz.
        self.assertEqual(cs.kind_of_label(""), "unknown")
        self.assertEqual(cs.kind_of_label("第一章"), "unknown")


class XuexitongCourseFlowTest(unittest.TestCase):
    """进课程流程：详情页是 Vue 渲染的，必须走 进入课程 → 章节。"""

    def test_直接进入章节目录页(self):
        page = make_page(
            {
                "@sf-login-state": logged_in(),
                "@sf-chapter-list": [chapter_row("777", "1.1 绪论", level=1)],
            }
        )
        make_xp(page).open_course("100:200:300")
        target = page.navigations[0]
        self.assertIn("/mycourse/studentcourse", target)
        self.assertNotIn("stucoursemiddle", target)
        for fragment in ("courseid=100", "clazzid=200", "cpi=300", "ut=s"):
            self.assertIn(fragment, target)
        self.assertEqual(page.count("@sf-enter-course"), 0)

    def test_未登录直接报错(self):
        page = make_page({"@sf-login-state": {"href": "https://passport2.chaoxing.com/login"}})
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_course("100:200:300")
        self.assertEqual(ctx.exception.code, cs.ERROR_NOT_LOGGED_IN)

    def test_课程号格式非法是调用方错误(self):
        page = make_page({})
        with self.assertRaises(ValueError):
            make_xp(page).open_course("100:200")

    def test_没有进入课程按钮(self):
        page = make_page(
            {"@sf-login-state": logged_in(), "@sf-enter-course": {"study": False, "clicked": False}}
        )
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_course("100:200:300")
        self.assertEqual(ctx.exception.code, cs.ERROR_PAGE_UNREACHABLE)

    def test_进入课程后学习页没打开(self):
        page = make_page(
            {
                "@sf-login-state": logged_in(),
                "@sf-enter-course": {"study": False, "clicked": True},
                "@sf-study-ready": False,
            }
        )
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_course("100:200:300")
        self.assertEqual(ctx.exception.code, cs.ERROR_PAGE_UNREACHABLE)

    def test_目录没加载(self):
        page = make_page(
            {
                "@sf-login-state": logged_in(),
                "@sf-enter-course": {"study": True, "clicked": False},
                "@sf-chapter-list": [],
                "@sf-click-text": True,
                "@sf-chapter-count": False,
            }
        )
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_course("100:200:300")
        self.assertEqual(ctx.exception.code, cs.ERROR_PAGE_UNREACHABLE)
        self.assertEqual(page.count("@sf-click-text"), 1)

    def test_章节页签不渲染时改用接口目录(self):
        # 与 ref/chaoxing 的 get_course_point 一致：目录 HTML 由 studentcourse 直接提供，
        # 不依赖章节页签是否把行渲染进 DOM。
        page = make_page(
            {
                "@sf-login-state": logged_in(),
                "@sf-enter-course": {"study": True, "clicked": False},
                "@sf-chapter-list": [],
                "@sf-click-text": True,
                "@sf-chapter-count": False,
                "@sf-fetch-catalog": {
                    "ok": True, "status": 200, "url": "https://mooc2-ans.chaoxing.com/x",
                    "text": CATALOG_HTML,
                },
            }
        )
        page_object = make_xp(page)
        page_object.open_course("100:200:300")
        nodes = page_object.chapter_nodes()
        self.assertEqual([node["chapter_id"] for node in nodes], ["777", "778"])
        self.assertEqual([node["title"] for node in nodes], ["1.1 绪论", "1.2 小结"])
        self.assertEqual([node["unfinished"] for node in nodes], [True, False])
        # 目录只抓一次，后续章节复用缓存。
        self.assertEqual(page.count("@sf-fetch-catalog"), 1)

    def test_接口目录兜底后调用平台toOld打开章节(self):
        page = make_page(
            {
                "@sf-login-state": logged_in(),
                "@sf-enter-course": {"study": True, "clicked": False},
                "@sf-chapter-list": [],
                "@sf-click-text": True,
                "@sf-chapter-count": False,
                "@sf-fetch-catalog": {
                    "ok": True, "status": 200, "url": "https://mooc2-ans.chaoxing.com/x",
                    "text": CATALOG_HTML,
                },
                "@sf-to-old": True,
                "@sf-error-page": False,
                "@sf-on-chapter": True,
                "@sf-cards-state": {"hasCards": True, "num": 0},
                "@sf-task-ready": True,
            }
        )
        page.follow_navigation = True
        page_object = make_xp(page)
        page_object.open_course("100:200:300")
        before = len(page.navigations)
        page_object.open_course("100:200:300", chapter_id="777")
        self.assertEqual(len(page.navigations), before)
        self.assertEqual(page.count("@sf-to-old"), 1)
        self.assertEqual(page.count("@sf-open-chapter"), 0)

    def test_章节直链复用现有地址的enc(self):
        working = (
            "https://mooc1.chaoxing.com/mycourse/studentstudy"
            "?chapterId=1289885358&courseId=269581637&clazzid=160590039"
            "&cpi=486046292&enc=21854499de571&mooc2=1"
        )
        page = make_page(
            {
                "@sf-error-page": False,
                "@sf-on-chapter": True,
                "@sf-task-ready": True,
            },
            url=working,
        )
        page.follow_navigation = True
        page_object = make_xp(page)
        page_object._course_id = "269581637:160590039:486046292"
        self.assertTrue(page_object._open_chapter_direct("1289885363"))
        self.assertEqual(len(page.navigations), 1)
        target = page.navigations[0]
        # 只换 chapterId，enc/cpi 等页面签名原样保留。
        self.assertIn("chapterId=1289885363", target)
        self.assertIn("enc=21854499de571", target)
        self.assertNotIn("chapterId=1289885358", target)

    def test_没有可用章节地址时调用平台toOld(self):
        page = make_page(
            {
                "@sf-to-old": True,
                "@sf-error-page": False,
                "@sf-on-chapter": True,
                "@sf-task-ready": True,
            }
        )
        page_object = make_xp(page)
        page_object._course_id = "100:200:300"
        self.assertTrue(page_object._open_chapter_direct("777"))
        self.assertEqual(page.count("@sf-to-old"), 1)
        # 绝不能再凭空拼一个带 chapterId 但没有 enc 的 studentstudy 地址。
        self.assertEqual(
            [url for url in page.navigations if "/mycourse/studentstudy" in url], []
        )

    def test_enc校验失败立即放弃直链(self):
        working = (
            "https://mooc1.chaoxing.com/mycourse/studentstudy"
            "?chapterId=777&courseId=100&clazzid=200&cpi=300&enc=stale&mooc2=1"
        )
        page = make_page(
            {
                "@sf-error-page": True,
                "@sf-to-old": False,
            },
            url=working,
        )
        page.follow_navigation = True
        page_object = make_xp(page)
        page_object._course_id = "100:200:300"
        self.assertFalse(page_object._open_chapter_direct("888"))
        self.assertEqual(
            len([url for url in page.navigations if "/mycourse/studentstudy" in url]), 1
        )
        self.assertIn("/mooc-ans/visit/stucoursemiddle", page.navigations[-1])
        self.assertEqual(page_object._studentstudy_url, "")

    def test_目录帧跨源时从帧内读取章节(self):
        page = FrameFakePage(
            {"@sf-chapter-list": []},
            frame_responses={"@sf-chapter-list": [chapter_row("777", "1.1 绪论", level=1)]},
        )
        page_object = make_xp(page)
        page_object._course_id = "100:200:300"
        nodes = page_object.chapter_nodes()
        self.assertEqual([node["chapter_id"] for node in nodes], ["777"])
        self.assertEqual(page.count_frame("@sf-chapter-list"), 1)

    def test_目录帧跨源时在帧内点击章节(self):
        page = FrameFakePage(
            {
                "@sf-chapter-list": [],
                "@sf-open-chapter": False,
                "@sf-click-text": True,
                "@sf-on-chapter": True,
                "@sf-error-page": False,
                "@sf-task-ready": True,
            },
            frame_responses={
                "@sf-chapter-list": [chapter_row("777", "1.1 绪论", level=1)],
                "@sf-open-chapter": True,
            },
        )
        page_object = make_xp(page)
        page_object._course_id = "100:200:300"
        page_object.open_chapter("777")
        self.assertEqual(page.count_frame("@sf-open-chapter"), 1)

    def test_点击文本优先点可交互的a标签(self):
        # 泛雅左侧导航把事件绑在 <a data-url=...>，内部 span 只改 pageHeader。
        self.assertIn("tag !== 'A'", cs._JS_COMMON)

    def test_共享目录不会跳过章节面板展开(self):
        """并行标签页共享目录缓存时，仍要先展开本章标签页的章节侧栏。"""
        page = make_page(
            {
                "@sf-login-state": logged_in(),
                "@sf-enter-course": {"study": True, "clicked": False},
                "@sf-chapter-list": [],
                "@sf-click-text": True,
                "@sf-chapter-count": True,
            }
        )
        page_object = make_xp(page)
        page_object.prime_catalog("100:200:300", [
            {"chapter_id": "777", "title": "1.1 绪论", "index": 1,
             "unfinished": True, "level": 1},
        ])
        page_object.open_course("100:200:300")
        self.assertEqual(page.count("@sf-click-text"), 1)
        self.assertFalse(any("studentstudy" in url for url in page.navigations))

    def test_点击后没有跳转时调用平台toOld(self):
        holder = {}

        def on_chapter(expression):  # noqa: ANN001
            return holder["page"].count("@sf-to-old") > 0

        page = make_page(
            {
                "@sf-chapter-list": [chapter_row("777", "1.1 绪论", level=1)],
                "@sf-open-chapter": True,
                "@sf-on-chapter": on_chapter,
                "@sf-to-old": True,
                "@sf-error-page": False,
                "@sf-cards-state": {"hasCards": True, "num": 0},
                "@sf-task-ready": True,
            }
        )
        holder["page"] = page
        page.follow_navigation = True
        page_object = make_xp(page)
        page_object._course_id = "100:200:300"
        page_object.open_chapter("777")
        self.assertEqual(page.count("@sf-to-old"), 1)
        self.assertFalse(any("studentstudy" in url for url in page.navigations))

    def test_打开章节后返回章节标题(self):
        url = "https://mooc1.chaoxing.com/mooc-ans/knowledge/cards?courseid=100&clazzid=200&chapterId=777&num=0"
        page = make_page(
            {
                "@sf-login-state": logged_in(),
                "@sf-enter-course": {"study": True, "clicked": False},
                "@sf-chapter-list": [chapter_row("777", "1.1 绪论", level=1)],
                "@sf-cards-state": {"hasCards": True, "num": 0},
                "@sf-task-ready": True,
            },
            url=url,
        )
        page_object = make_xp(page)
        page_object.open_course("100:200:300", chapter_id="777")
        self.assertEqual(page_object.chapter_title(), "1.1 绪论")
        # url 已经在本章且卡片已渲染时不再重复点击目录。
        self.assertEqual(page.count("@sf-open-chapter"), 0)

    def test_章节号非法(self):
        page = make_page({})
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_chapter("../../etc/passwd")
        self.assertEqual(ctx.exception.code, cs.ERROR_CHAPTER_NOT_FOUND)

    def test_目录里没有这一章(self):
        page = make_page(
            {
                "@sf-chapter-list": [chapter_row("777", "1.1 绪论", level=1)],
                "@sf-open-chapter": False,
                "@sf-click-text": True,
            }
        )
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_chapter("999")
        self.assertEqual(ctx.exception.code, cs.ERROR_CHAPTER_NOT_FOUND)


TABS_TWO = [
    {"index": 1, "label": "1课程视频", "active": False, "markedDone": True, "onclick": ""},
    {"index": 2, "label": "2章节测验", "active": True, "markedDone": False, "onclick": ""},
]

POINT_QUIZ = {
    "order": 0,
    "done": False,
    "url": "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=9",
    "video": False,
    "audio": False,
    "document": False,
    "work": True,
    "inView": True,
    "label": "章节测验",
}


class XuexitongTaskTabTest(unittest.TestCase):
    """任务点（标签分页）识别与完成判定。"""

    def test_标签分类(self):
        page = make_page(
            {
                "@sf-task-tabs": TABS_TWO,
                "@sf-job-points": [POINT_QUIZ],
                "@sf-page-done": False,
                "@sf-chapter-list": [chapter_row("777", "1.1", level=1)],
            }
        )
        tabs = make_xp(page).task_tabs()
        self.assertEqual([tab["index"] for tab in tabs], [1, 2])
        self.assertEqual([tab["kind"] for tab in tabs], ["video", "quiz"])
        self.assertEqual([tab["done"] for tab in tabs], [True, False])

    def test_未激活标签不猜类型(self):
        tabs = [{"index": 1, "label": "1任务点一", "active": False, "markedDone": False, "onclick": ""}]
        page = make_page(
            {
                "@sf-task-tabs": tabs,
                "@sf-job-points": [POINT_QUIZ],
                "@sf-page-done": False,
                "@sf-chapter-list": [chapter_row("777", "1.1", level=1)],
            }
        )
        tab = make_xp(page).task_tabs()[0]
        self.assertEqual(tab["kind"], "unknown")
        self.assertFalse(tab["done"])
        # 非激活标签不应去读当前卡片页，避免把这一页的类型贴到别的标签上。
        self.assertEqual(page.count("@sf-job-points"), 0)

    def test_标签走满不等于本章做完(self):
        # 参考实现的血泪教训：tabIndex 走满、最后一个标签的测验没做，却被判成本章完成，
        # 那个测验从此不再被处理。这里必须仍报未完成。
        page = make_page(
            {
                "@sf-task-tabs": TABS_TWO,
                "@sf-job-points": [POINT_QUIZ],
                "@sf-page-done": False,
                "@sf-chapter-list": [chapter_row("777", "1.1", level=1)],
            }
        )
        self.assertFalse(make_xp(page).is_chapter_finished())

    def test_全部标签完成才算完成(self):
        tabs = [
            {"index": 1, "label": "1课程视频", "active": False, "markedDone": True, "onclick": ""},
            {"index": 2, "label": "2章节测验", "active": True, "markedDone": True, "onclick": ""},
        ]
        page = make_page(
            {"@sf-task-tabs": tabs, "@sf-job-points": [], "@sf-page-done": True, "@sf-chapter-list": []}
        )
        self.assertTrue(make_xp(page).is_chapter_finished())

    def test_没有任务点不算完成(self):
        page = make_page({"@sf-task-tabs": [], "@sf-job-points": [], "@sf-page-done": None})
        self.assertFalse(make_xp(page).is_chapter_finished())

    def test_记住本次已完成的标签(self):
        page = make_page(
            {
                "@sf-task-tabs": TABS_TWO,
                "@sf-job-points": [POINT_QUIZ],
                "@sf-page-done": False,
                "@sf-cards-num": True,
                "@sf-open-tab": True,
                "@sf-chapter-list": [chapter_row("777", "1.1", level=1)],
            },
            url="https://mooc1.chaoxing.com/mooc-ans/knowledge/cards?chapterId=777&num=0",
        )
        page_object = make_xp(page)
        page.responses["@sf-page-done"] = True
        page_object.open_task_tab(2)
        self.assertIn("@sf-cards-num", " ".join(page.expressions))
        # 平台随后把卡片页改成别的任务点，已确认完成的标签仍要记住。
        page.responses["@sf-page-done"] = False
        done = {tab["index"]: tab["done"] for tab in page_object.task_tabs()}
        self.assertTrue(done[2])

    def test_切换任务点优先调用平台函数(self):
        # 参考实现的硬结论：模拟点击可能被遮挡或只改高亮，平台的
        # changeDisplayContent 才会同步改 cards iframe 的 num。
        self.assertIn("@sf-open-tab", cs._JS_OPEN_TAB)
        self.assertLess(
            cs._JS_OPEN_TAB.index("changeDisplayContent.apply"),
            cs._JS_OPEN_TAB.index("li.click()"),
        )

    def test_切换后标签仍未激活必须报错(self):
        # 不能把「没切过去」当成「习题页没有题」继续扫描上一页。
        page = make_page(
            {
                "@sf-task-tabs": TABS_TWO,
                "@sf-cards-num": False,
                "@sf-open-tab": True,
                "@sf-click-tab": True,
                "@sf-tab-active": False,
                "@sf-chapter-list": [chapter_row("777", "1.1", level=1)],
            },
            url="https://mooc1.chaoxing.com/mooc-ans/knowledge/cards?chapterId=777&num=0",
        )
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_task_tab(2)
        self.assertEqual(ctx.exception.code, cs.ERROR_NO_TASK_POINTS)

    def test_切换越界任务点报错(self):
        page = make_page({"@sf-task-tabs": TABS_TWO, "@sf-chapter-list": []})
        with self.assertRaises(cs.XuexitongPageError) as ctx:
            make_xp(page).open_task_tab(9)
        self.assertEqual(ctx.exception.code, cs.ERROR_NO_TASK_POINTS)

    def test_当前任务点优先未完成且在视口内(self):
        points = [
            {"order": 0, "done": True, "url": "https://mooc1.chaoxing.com/ananas/modules/video/a", "inView": False},
            {"order": 1, "done": False, "url": "", "document": True, "inView": False, "label": "文档"},
            {"order": 2, "done": False, "url": "", "work": True, "inView": True, "label": "测验"},
        ]
        page = make_page({"@sf-job-points": points})
        self.assertEqual(make_xp(page).current_task_kind(), "quiz")

    def test_全部完成时当前任务点未知(self):
        points = [{"order": 0, "done": True, "url": "https://mooc1.chaoxing.com/ananas/modules/video/a"}]
        page = make_page({"@sf-job-points": points})
        self.assertEqual(make_xp(page).current_task_kind(), "unknown")

    def test_没有卡片时按激活标签兜底(self):
        tabs = [{"index": 1, "label": "2章节测验", "active": True, "markedDone": False, "onclick": ""}]
        page = make_page({"@sf-job-points": [], "@sf-task-tabs": tabs})
        self.assertEqual(make_xp(page).current_task_kind(), "quiz")

    def test_测验地址来自任务点(self):
        page = make_page({"@sf-job-points": [POINT_QUIZ]})
        self.assertEqual(make_xp(page).quiz_url(), POINT_QUIZ["url"])

    def test_测验地址兜底取页面链接(self):
        link = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=9"
        page = make_page({"@sf-job-points": [], "@sf-task-tabs": [], "@sf-work-link": link})
        self.assertEqual(make_xp(page).quiz_url(), link)

    def test_测验地址不存在时返回None(self):
        page = make_page({"@sf-job-points": [], "@sf-task-tabs": [], "@sf-work-link": ""})
        self.assertIsNone(make_xp(page).quiz_url())

    def test_练习任务点按标签归类(self):
        # 随堂练习 is served through the same work module as a 章节测验, so only the tab
        # label can tell the two apart; structure-first would call it a quiz.
        point = {"order": 0, "done": False, "label": "3随堂练习", "inView": True,
                 "url": "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=9",
                 "work": True}
        page = make_page({"@sf-job-points": [point]})
        self.assertEqual(make_xp(page).current_task_kind(), "practice")

    def test_练习标签的任务点也算答题任务(self):
        tabs = [{"index": 1, "label": "3随堂练习", "active": True,
                 "markedDone": False, "onclick": ""}]
        page = make_page({"@sf-job-points": [], "@sf-task-tabs": tabs,
                          "@sf-page-done": False})
        kinds = {tab["index"]: tab["kind"] for tab in make_xp(page).task_tabs()}
        self.assertEqual(kinds[1], "practice")


if __name__ == "__main__":
    unittest.main()
