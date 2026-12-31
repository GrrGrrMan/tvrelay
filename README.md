# tvrelay

Minimal Python 3.11 HTTP server and CLI that pipes `streamlink --stdout` directly into `ffmpeg -c copy -f flv` for YouTube RTMPS ingest, with a mobile-friendly web UI for pasting share text or tapping presets.

Zero external Python runtime dependencies outside `streamlink` and the Python 3.11 standard library (`tomllib`).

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

* `GET /` -- Mobile web UI (also accepts `?url=` or `?text=` prefill)
* `GET /healthz` -- Liveness probe
* `GET /manifest.json` -- Web app manifest (note: Android `share_target` requires HTTPS)
* `GET /api/status` -- Running state, uptime, presets, redacted logs, and exit codes
* `POST /api/start` -- Accepts JSON (`{"url": "..."}`), form-urlencoded, or raw `text/plain`
* `POST /api/stop` -- Stops active `streamlink` and `ffmpeg` process groups cleanly

## Notes

* **HEVC sources:** Debian 12 ships `ffmpeg 5.1`, which cannot mux HEVC into legacy FLV. If a stream fails with `hevc not compatible with flv`, pick a different quality in `config.toml` or set `ffmpeg_bin` to a static FFmpeg 6+ ARM64 binary with Enhanced RTMP support.
* **Native Share Sheet over LAN HTTP:** Use HTTP Shortcuts (Android) or Apple Shortcuts (iOS) sending a raw `POST` to `/api/start`, or expose the port over HTTPS with `tailscale serve`.
* **Testing:** `pytest -q`