"""Configuration and .env loading for tvrelay."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_RTMP_URL = "rtmps://a.rtmps.youtube.com:443/live2"
DEFAULT_ALLOWED_SHORTENER_HOSTS = (
    "v.douyin.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "b23.tv",
)


@dataclass(frozen=True)
class Preset:
    name: str
    url: str


@dataclass(frozen=True)
class Settings:
    host: str = "0.0.0.0"
    port: int = 8090
    rtmp_url: str = DEFAULT_RTMP_URL
    stream_key: str = ""
    api_token: str = ""
    quality: str = "best"
    streamlink_bin: str = "streamlink"
    ffmpeg_bin: str = "ffmpeg"
    cookies_file: str = ""
    user_agent: str = "Mozilla/5.0"
    resolve_timeout_sec: int = 10
    allowed_shortener_hosts: tuple[str, ...] = DEFAULT_ALLOWED_SHORTENER_HOSTS
    presets: tuple[Preset, ...] = field(default_factory=tuple)


def _default_streamlink_bin() -> str:
    candidate = Path(sys.executable).with_name("streamlink")
    if candidate.is_file():
        return str(candidate)
    return "streamlink"


def load_dotenv(path: Path) -> None:
    """Minimal stdlib .env loader (does not override existing env vars)."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            os.environ.setdefault(key, val)


def load_settings(
    config_path: str | Path | None = None,
    env_path: str | Path | None = None,
) -> Settings:
    """Load settings from optional .env file, optional TOML config, and env vars."""
    resolved_env = Path(env_path or os.environ.get("TVRELAY_ENV", ".env"))
    load_dotenv(resolved_env)

    resolved_cfg = Path(config_path or os.environ.get("TVRELAY_CONFIG", "config.toml"))
    data: dict = {}
    if resolved_cfg.is_file():
        with resolved_cfg.open("rb") as f:
            data = tomllib.load(f)

    server_cfg = data.get("server", {})
    stream_cfg = data.get("stream", {})
    raw_presets = data.get("presets", [])

    presets = tuple(
        Preset(name=str(p["name"]).strip(), url=str(p["url"]).strip())
        for p in raw_presets
        if isinstance(p, dict) and p.get("name") and p.get("url")
    )

    raw_hosts = stream_cfg.get("allowed_shortener_hosts")
    if isinstance(raw_hosts, list) and raw_hosts:
        allowed_hosts = tuple(str(h).strip().lower() for h in raw_hosts if str(h).strip())
    else:
        allowed_hosts = DEFAULT_ALLOWED_SHORTENER_HOSTS

    host = os.environ.get("TVRELAY_HOST", str(server_cfg.get("host", "0.0.0.0")))
    port = int(os.environ.get("TVRELAY_PORT", str(server_cfg.get("port", 8090))))
    rtmp_url = os.environ.get(
        "TVRELAY_RTMP_URL", str(stream_cfg.get("rtmp_url", DEFAULT_RTMP_URL))
    ).rstrip("/")
    stream_key = os.environ.get("TVRELAY_YT_KEY", "").strip()
    api_token = os.environ.get("TVRELAY_API_TOKEN", "").strip()
    quality = os.environ.get("TVRELAY_QUALITY", str(stream_cfg.get("quality", "best"))).strip() or "best"
    streamlink_bin = os.environ.get(
        "TVRELAY_STREAMLINK_BIN", str(stream_cfg.get("streamlink_bin", ""))
    ).strip() or _default_streamlink_bin()
    ffmpeg_bin = os.environ.get(
        "TVRELAY_FFMPEG_BIN", str(stream_cfg.get("ffmpeg_bin", "ffmpeg"))
    ).strip() or "ffmpeg"
    cookies_file = os.environ.get(
        "TVRELAY_COOKIES_FILE", str(stream_cfg.get("cookies_file", ""))
    ).strip()
    user_agent = str(stream_cfg.get("user_agent", "Mozilla/5.0")).strip() or "Mozilla/5.0"
    resolve_timeout_sec = max(3, min(30, int(stream_cfg.get("resolve_timeout_sec", 10))))

    return Settings(
        host=host,
        port=port,
        rtmp_url=rtmp_url,
        stream_key=stream_key,
        api_token=api_token,
        quality=quality,
        streamlink_bin=streamlink_bin,
        ffmpeg_bin=ffmpeg_bin,
        cookies_file=cookies_file,
        user_agent=user_agent,
        resolve_timeout_sec=resolve_timeout_sec,
        allowed_shortener_hosts=allowed_hosts,
        presets=presets,
    )