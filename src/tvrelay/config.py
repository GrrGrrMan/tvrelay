"""Configuration and .env loading for tvrelay."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_RTMP_URL = "rtmps://a.rtmps.youtube.com:443/live2"
DEFAULT_RTMP_BACKUP_URL = "rtmps://b.rtmps.youtube.com:443/live2?backup=1"
DEFAULT_QUALITY_ORDER = ("full_hd1", "hd1", "sd2", "sd1", "best")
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
    rtmp_backup_url: str = DEFAULT_RTMP_BACKUP_URL
    stream_key: str = ""
    youtube_watch_url: str = ""
    api_token: str = ""
    quality_order: tuple[str, ...] = DEFAULT_QUALITY_ORDER
    streamlink_bin: str = "streamlink"
    ffmpeg_bin: str = "ffmpeg"
    cookies_file: str = ""
    user_agent: str = "Mozilla/5.0"
    resolve_timeout_sec: int = 10
    auto_reconnect: bool = True
    stall_timeout_sec: int = 25
    startup_timeout_sec: int = 45
    stream_timeout_sec: int = 20
    rw_timeout_sec: int = 15
    offline_wait_minutes: float = 5.0
    allowed_shortener_hosts: tuple[str, ...] = DEFAULT_ALLOWED_SHORTENER_HOSTS
    presets: tuple[Preset, ...] = field(default_factory=tuple)


def _default_streamlink_bin() -> str:
    candidate = Path(sys.executable).with_name("streamlink")
    if candidate.is_file():
        return str(candidate)
    return "streamlink"


def _parse_bool(val: object, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return default


def _parse_quality_order(stream_cfg: dict) -> tuple[str, ...]:
    env_quality = os.environ.get("TVRELAY_QUALITY", "").strip()
    if env_quality:
        items = tuple(q.strip() for q in env_quality.split(",") if q.strip())
        if items:
            return items

    raw_order = stream_cfg.get("quality_order")
    if isinstance(raw_order, list):
        items = tuple(str(q).strip() for q in raw_order if str(q).strip())
        if items:
            return items

    legacy = str(stream_cfg.get("quality", "")).strip()
    if legacy:
        items = [q.strip() for q in legacy.split(",") if q.strip()]
        if items and items[-1] != "best":
            items.append("best")
        if items:
            return tuple(items)

    return DEFAULT_QUALITY_ORDER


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
    ).strip()
    rtmp_backup_url = os.environ.get(
        "TVRELAY_RTMP_BACKUP_URL", str(stream_cfg.get("rtmp_backup_url", DEFAULT_RTMP_BACKUP_URL))
    ).strip()
    stream_key = os.environ.get("TVRELAY_YT_KEY", "").strip()
    api_token = os.environ.get("TVRELAY_API_TOKEN", "").strip()
    youtube_watch_url = os.environ.get(
        "TVRELAY_WATCH_URL", str(stream_cfg.get("youtube_watch_url", ""))
    ).strip()
    quality_order = _parse_quality_order(stream_cfg)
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

    auto_reconnect = _parse_bool(
        os.environ.get("TVRELAY_AUTO_RECONNECT", stream_cfg.get("auto_reconnect", True)),
        True,
    )
    stall_timeout_sec = max(5, min(180, int(stream_cfg.get("stall_timeout_sec", 25))))
    startup_timeout_sec = max(10, min(180, int(stream_cfg.get("startup_timeout_sec", 45))))
    stream_timeout_sec = max(5, min(120, int(stream_cfg.get("stream_timeout_sec", 20))))
    rw_timeout_sec = max(5, min(120, int(stream_cfg.get("rw_timeout_sec", 15))))
    offline_wait_minutes = max(0.0, float(stream_cfg.get("offline_wait_minutes", 5.0)))

    return Settings(
        host=host,
        port=port,
        rtmp_url=rtmp_url,
        rtmp_backup_url=rtmp_backup_url,
        stream_key=stream_key,
        youtube_watch_url=youtube_watch_url,
        api_token=api_token,
        quality_order=quality_order,
        streamlink_bin=streamlink_bin,
        ffmpeg_bin=ffmpeg_bin,
        cookies_file=cookies_file,
        user_agent=user_agent,
        resolve_timeout_sec=resolve_timeout_sec,
        auto_reconnect=auto_reconnect,
        stall_timeout_sec=stall_timeout_sec,
        startup_timeout_sec=startup_timeout_sec,
        stream_timeout_sec=stream_timeout_sec,
        rw_timeout_sec=rw_timeout_sec,
        offline_wait_minutes=offline_wait_minutes,
        allowed_shortener_hosts=allowed_hosts,
        presets=presets,
    )