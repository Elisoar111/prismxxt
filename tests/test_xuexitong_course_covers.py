"""Offline fixtures for the cover fields returned by the Chaoxing course list."""

import pytest

from studyflow.platforms.xuexitong.adapter import XuexitongAdapter, _absolute_image
from studyflow.services.bridge import _course_payload


HOST = "p.ananas.chaoxing.com"
PATH = "/star3/270_160c/0123456789abcdef.jpg"
COVER = f"https://{HOST}{PATH}"


@pytest.mark.parametrize("candidate", [
    f"http://{HOST}{PATH}", f"HTTP://{HOST.upper()}:80{PATH}", f"//{HOST}{PATH}",
    f"HTTPS://{HOST}{PATH}", f"https://{HOST}{PATH}",
])
def test_supported_cover_transport_normalizes_to_https(candidate):
    assert _absolute_image(candidate + "?width=270&height=160#image") == COVER + "?width=270&height=160#image"


def test_other_valid_https_sources_are_not_rewritten_and_cover_fits_ipc():
    url = "https://static.example.org:8443/中国%20课程.png?v=2"
    assert _absolute_image(url) == url
    boundary = "https://example.org/" + "x" * (500 - len("example.org/"))
    assert _absolute_image(boundary) == boundary
    assert _absolute_image(boundary + "x") == ""
    assert _absolute_image(boundary[:-1] + "🙂") == ""


@pytest.mark.parametrize("candidate", [
    "http://static.example.org/course.jpg",
    f"http://{HOST}.example.org{PATH}", f"http://{HOST}:8080{PATH}",
    f"http://{HOST}@example.org{PATH}", f"https://fixture@{HOST}{PATH}",
    f"http://{HOST}\\@example.org{PATH}", f"https://{HOST}:65536{PATH}",
    f"https://{HOST}:0{PATH}", f"https://{HOST}/", f"https://{HOST}/a%zz.jpg",
    f"https://{HOST}/a b.jpg", f"https://{HOST}/a\tb.jpg", f"https://{HOST}/a\u0000b.jpg",
    "https:///cover.jpg", "https://?cover.jpg", "https://-example.org/cover.jpg",
    "/star3/cover.jpg", "data:image/png;base64,AA", "javascript:alert(1)",
])
def test_unsupported_or_invalid_urls_are_not_emitted(candidate):
    assert _absolute_image(candidate) == ""


def card(markup="", *, entry="", style=""):
    return f'''<div class="course" style='{style}'>
      <input class="courseId" value="9"><input class="clazzId" value="8">
      {markup}
      <a href="/visit/stucoursemiddle?courseid=9&amp;clazzid=8&amp;cpi=7">{entry}</a>
      <span class="course-name" title="课程"></span>
    </div>'''


@pytest.mark.parametrize("html, expected", [
    (card(f'''<img src="https://example.org/avatar.jpg">
      <div class="course-cover"><img src="https://example.org/placeholder.gif"
        data-src="http://{HOST}{PATH}?w=270&amp;h=160"></div>'''), COVER + "?w=270&h=160"),
    (card(f'''<img class="course-cover" src="https://example.org/placeholder.gif"
      data-src="http://example.org/unsupported.jpg" data-original="//{HOST}{PATH}">'''), COVER),
    (card(f'''<img src="https://example.org/avatar.jpg"><div class="course-cover"
      style='background: URL("http://{HOST}{PATH}?v=1&amp;crop=b(c)") center / cover'>
      </div>'''), COVER + "?v=1&crop=b(c)"),
    (card(f'''<div class="Mcon1img"><img src="data:image/png;base64,AA"
      imagedata="//{HOST}{PATH}"></div>'''), COVER),
    (card(entry=f'<img src="http://{HOST}{PATH}">'), COVER),
    (card(style=f'color: red; BACKGROUND-IMAGE: URL(http://{HOST}{PATH})'), COVER),
    (card('<img src="https://example.org/avatar.jpg"><div class="badge" '
          'style="background-image: url(https://example.org/badge.jpg)"></div>'), ""),
    (card('<img class="course-cover" src="http://example.org/cover.jpg">'), ""),
])
def test_actual_cover_is_selected_and_kept_in_the_ipc_payload(html, expected):
    [course] = XuexitongAdapter._parse_courses(html, set())
    assert course.cover_url == expected
    assert _course_payload(course)["cover_url"] == expected
