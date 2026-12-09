"""Fixed public proxy fallbacks for official GitHub Release installer assets.

These untrusted services only transport bytes. Release metadata and SHA-256
always come directly from GitHub. Never proxy account credentials or API calls.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

PROXIES = ("gh-proxy.org", "v4.gh-proxy.org", "v6.gh-proxy.org", "gh-proxy.com", "ghfast.top")
# Only gh-proxy.com currently forwards api.github.com. The other public
# mirrors are limited to github.com release assets and redirects.
API_PROXIES = ("gh-proxy.com",)
API_ORIGIN = "https://api.github.com"
RELEASE_PREFIX = "/Elisoar111/prismxxt/releases/download/"
TAG_PATTERN = re.compile(r"v?\d+(?:\.\d+){1,3}(?:-[A-Za-z0-9.-]+)?")
ASSET_PATTERN = re.compile(r"[A-Za-z0-9._-]+")


def trusted_release_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "github.com"
            or parts.query or parts.fragment or not parts.path.startswith(RELEASE_PREFIX)):
        return False
    suffix = parts.path[len(RELEASE_PREFIX):].split("/")
    return (len(suffix) == 2 and bool(TAG_PATTERN.fullmatch(suffix[0]))
            and bool(ASSET_PATTERN.fullmatch(suffix[1]))
            and suffix[1] not in (".", ".."))


def proxy_url(url: str, domain: str) -> str:
    if domain not in PROXIES or not trusted_release_url(url):
        raise ValueError("Untrusted GitHub Release proxy target")
    return "https://" + domain + "/" + url


def ordered_proxies(mirror: str = "auto") -> list[str]:
    if mirror == "auto":
        return list(PROXIES)
    if mirror not in PROXIES:
        raise ValueError("INVALID_UPDATE_SETTINGS")
    return [mirror, *(proxy for proxy in PROXIES if proxy != mirror)]


def source_order(choice: str, fallback: bool, mirror: str = "auto") -> list[str]:
    """Source labels are fixed; changing the order never changes the SHA-256."""
    if choice not in ("auto", "github", "proxy") or type(fallback) is not bool:
        raise ValueError("INVALID_UPDATE_SETTINGS")
    proxies = ordered_proxies(mirror)
    if choice == "github":
        return ["github", *proxies] if fallback else ["github"]
    if choice == "proxy":
        return [*proxies, "github"] if fallback else proxies
    return [*proxies, "github"] if fallback else proxies[:1]


def api_endpoints(choice: str, fallback: bool, mirror: str = "auto") -> list[str]:
    """Release-API bases for update checks; only API-capable proxies are used."""
    if choice not in ("auto", "github", "proxy") or type(fallback) is not bool:
        raise ValueError("INVALID_UPDATE_SETTINGS")
    ordered_proxies(mirror)
    if choice == "github":
        return [API_ORIGIN]
    preferred = [proxy for proxy in API_PROXIES if proxy == mirror]
    endpoints = [
        "https://" + proxy + "/" + API_ORIGIN
        for proxy in (preferred or list(API_PROXIES))
    ]
    if fallback:
        endpoints.append(API_ORIGIN)
    return endpoints
