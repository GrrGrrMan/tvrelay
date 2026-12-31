# tvrelay

Minimal Python 3.11 HTTP server and CLI that pipes `streamlink --stdout` directly into `ffmpeg -c copy -f flv` for YouTube RTMPS ingest, with a mobile-friendly web UI for pasting share text or tapping presets.

Zero external Python runtime dependencies outside `streamlink` and the Python 3.11 standard library (`tomllib`).

## Features

* **Zero-copy relay:** Video data flows directly through an OS pipe (`streamlink` -> `ffmpeg`) with ~2-4% CPU load and ~115 MiB total RSS.
* **Self-healing reconnect:** Recovers automatically from transient Wi-Fi drops, CDN token resets, and YouTube socket recycles with backoff (`2s -> 5s -> 10s -> 20s -> 30s`).
* **Silent stall watchdog:** Monitors `ffmpeg -progress` output; if `total_size` stops advancing for >25 seconds during a live stream, terminates the pipeline and reconnects.
* **Automatic quality step-down:** Drops unsupported renditions immediately on HEVC/FLV mux errors, and steps down quality rungs after repeated rapid crashes.
* **YouTube backup ingest failover:** Alternates between primary and backup RTMP servers if the primary connection fails.
* **5-minute offline auto-stop:** If the source room ends (`No playable streams found`), polls gently for 5 minutes to survive room restarts, then terminates to `idle` (never checks viewer count).
* **Mobile PWA UI:** Mobile layout with live status indicators, channel presets, and single-tap start/stop controls.

## Quick Local Run

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp config.example.toml config.toml
cp .env.example .env
# Edit .env and set TVRELAY_YT_KEY
.venv/bin/tvrelay serve
```

## Endpoints

* `GET /` -- Mobile web UI (accepts `?url=` or `?text=` prefill)
* `GET /healthz` -- Liveness probe
* `GET /manifest.json` -- Web app manifest (note: Android `share_target` requires HTTPS)
* `GET /api/status` -- Current state (`idle`, `starting`, `live`, `reconnecting`, `waiting_offline`), uptime, ingest endpoint, retry count, offline timer, and redacted logs
* `POST /api/start` -- Accepts JSON (`{"url": "..."}`), form-urlencoded, or raw `text/plain`
* `POST /api/stop` -- Stops active `streamlink` and `ffmpeg` process groups immediately

## Configuration (`config.toml`)

Key options with defaults:

```toml
[server]
host = "0.0.0.0"
port = 8090

[stream]
rtmp_url = "rtmps://a.rtmps.youtube.com:443/live2"
rtmp_backup_url = "rtmps://b.rtmps.youtube.com:443/live2?backup=1"
quality_order = ["full_hd1", "hd1", "sd2", "sd1", "best"]
auto_reconnect = true
stall_timeout_sec = 25
startup_timeout_sec = 45
stream_timeout_sec = 20
rw_timeout_sec = 15
offline_wait_minutes = 5.0
```

## Testing

```bash
pytest -q
```