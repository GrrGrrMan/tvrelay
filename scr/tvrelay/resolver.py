"""Safe URL extraction and short-link resolution for Douyin / TikTok share text."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_DOUYIN_ROOM_ID_RE = re.compile(r"^\d{6,}$")
_DOUYIN_LIVE_PATH_RE = re.compile(r"^/(\d+)(?:/|$)")
_TIKTOK_LIVE_PATH_RE = re.compile(r"^/@([^/]+)/live(?:/|$)")
_TRAILING_PUNCT = ".,;!?，。！？、）】》」』)"

RedirectResolver = Callable[[str, int, str], str]


def _host_matches_allowlist(hostname: str, allowlist: tuple[str, ...]) -> bool:
    host = hostname.lower().rstrip(".")
    return any(host == entry or host.endswith(f".{entry}") for entry in allowlist)


def _normalize_known_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""

    host = parsed.hostname.lower().rstrip(".")
    qs = parse_qs(parsed.query)

    # Douyin search / share links often embed live_web_rid=<digits>
    rid_vals = qs.get("live_web_rid")
    if rid_vals and rid_vals[0].isdigit() and (host == "douyin.com" or host.endswith(".douyin.com")):
        return f"https://live.douyin.com/{rid_vals[0]}"

    # Canonical Douyin live room URL
    if host == "live.douyin.com":
        m = _DOUYIN_LIVE_PATH_RE.match(parsed.path)
        if m:
            return f"https://live.douyin.com/{m.group(1)}"

    # Canonical TikTok live URL (strips tracking query noise)
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        m = _TIKTOK_LIVE_PATH_RE.match(parsed.path)
        if m:
            return f"https://www.tiktok.com/@{m.group(1)}/live"

    return url


def default_curl_resolver(url: str, timeout_sec: int, user_agent: str) -> str:
    """Resolve HTTP(S) redirects safely using curl (blocks non-HTTP schemes)."""
    proc = subprocess.run(
        [
            "curl",
            "-sSL",
            "--proto",
            "=http,https",
            "--proto-redir",
            "=http,https",
            "--max-redirs",
            "5",
            "--max-time",
            str(timeout_sec),
            "-A",
            user_agent,
            "-o",
            "/dev/null",
            "-w",
            "%{url_effective}",
            "--",
            url,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    eff = proc.stdout.strip()
    parsed = urlsplit(eff)
    if proc.returncode == 0 and parsed.scheme in ("http", "https") and parsed.hostname:
        return eff
    return url


def extract_and_resolve(
    raw_text: str,
    allowed_shortener_hosts: tuple[str, ...],
    timeout_sec: int = 10,
    user_agent: str = "Mozilla/5.0",
    resolver: RedirectResolver = default_curl_resolver,
    log_fn: Callable[[str], None] | None = None,
) -> str:
    """Extract a livestream URL from arbitrary share text and normalize it."""
    text = (raw_text or "").strip()
    if not text:
        return ""

    if _DOUYIN_ROOM_ID_RE.match(text):
        return f"https://live.douyin.com/{text}"

    match = _URL_RE.search(text)
    if not match:
        return ""

    url = match.group(0).rstrip(_TRAILING_PUNCT)
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""

    normalized = _normalize_known_url(url)
    if normalized != url:
        return normalized

    if _host_matches_allowlist(parsed.hostname, allowed_shortener_hosts):
        try:
            url = resolver(url, timeout_sec, user_agent)
        except Exception as exc:
            if log_fn:
                log_fn(f"Redirect resolve warning: {exc}")

    return _normalize_known_url(url)