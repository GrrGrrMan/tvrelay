"""Self-healing streamlink -> ffmpeg RTMPS relay manager."""

from __future__ import annotations

import collections
import os
import signal
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .config import Settings
from .resolver import extract_and_resolve

_BACKOFF_SCHEDULE = (2.0, 5.0, 10.0, 20.0, 30.0)
_OFFLINE_POLL_FIRST_SEC = 30.0
_OFFLINE_POLL_NEXT_SEC = 60.0
_STABLE_RUN_SEC = 60.0
_FAST_FAIL_SEC = 20.0
_MAX_CONNECT_FAILURES = 6
_MAX_AUTH_FAILURES = 3


def build_rtmp_target(base_url: str, stream_key: str) -> str:
    """Append stream key to RTMP(S) path while keeping query params (e.g. ?backup=1) at the end."""
    parts = urlsplit(base_url.strip())
    path = parts.path.rstrip("/")
    new_path = f"{path}/{stream_key}"
    return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))


def _terminate_process_group(proc: subprocess.Popen[Any] | None, timeout_sec: float = 3.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        try:
            proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            os.killpg(pgid, signal.SIGKILL)
            proc.wait(timeout=2.0)
    except (ProcessLookupError, PermissionError, OSError):
        pass


class _AttemptSignals:
    """Thread-safe per-attempt diagnostics collected from streamlink and ffmpeg pipes."""

    def __init__(self, startup_at: float) -> None:
        self.lock = threading.Lock()
        self.startup_at = startup_at
        self.last_progress_at = startup_at
        self.total_size = 0
        self.saw_media = False
        self.is_offline = False
        self.is_codec_error = False
        self.is_connect_error = False
        self.is_auth_error = False
        self.hint = ""

    def record_total_size(self, size: int) -> bool:
        with self.lock:
            if size > self.total_size:
                first = not self.saw_media
                self.total_size = size
                self.saw_media = True
                self.last_progress_at = time.monotonic()
                return first
            return False

    def snapshot_stall(self, now: float) -> tuple[bool, float]:
        with self.lock:
            return self.saw_media, now - self.last_progress_at


class RelayManager:
    """Manages a single active streamlink -> ffmpeg relay with hybrid self-healing."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._run_id = 0
        self._stop_event: threading.Event | None = None
        self._sl_proc: subprocess.Popen[bytes] | None = None
        self._ff_proc: subprocess.Popen[str] | None = None

        self._state = "idle"  # idle | starting | live | reconnecting | waiting_offline
        self._url = ""
        self._session_started_at: float | None = None
        self._last_error = ""
        self._logs: collections.deque[str] = collections.deque(maxlen=80)
        self._sl_exit: int | None = None
        self._ff_exit: int | None = None
        self._reconnect_attempts = 0
        self._active_quality = ""
        self._active_ingest = "primary"
        self._offline_remaining_sec = 0

    def _redact(self, msg: str) -> str:
        secret = self.settings.stream_key
        if secret:
            return msg.replace(secret, "[REDACTED]")
        return msg

    def _log_locked(self, msg: str) -> None:
        clean = self._redact(msg.strip())
        if not clean:
            return
        stamp = time.strftime("%H:%M:%S")
        self._logs.append(f"[{stamp}] {clean}")

    def log(self, msg: str) -> None:
        with self._lock:
            self._log_locked(msg)

    def _classify_line(self, signals: _AttemptSignals, prefix: str, line: str) -> None:
        low = line.lower()
        with signals.lock:
            if any(
                p in low
                for p in (
                    "no playable streams found",
                    "unable to find channel",
                    "channel is offline",
                    "live stream is currently unavailable",
                )
            ):
                signals.is_offline = True
                signals.hint = "Source is offline (no active stream found)."
                return

            if "not compatible with flv" in low and ("hevc" in low or "h265" in low or "av1" in low):
                signals.is_codec_error = True
                signals.hint = (
                    "Source codec is not compatible with legacy FLV on Debian 12 ffmpeg 5.1. "
                    "Trying lower quality rung or set ffmpeg_bin to a static FFmpeg 6+ ARM64 binary."
                )
                return

            if any(
                p in low
                for p in (
                    "netstream.publish.badname",
                    "invalid stream key",
                    "403 forbidden",
                    "unauthorized",
                    "publish rejected",
                )
            ):
                signals.is_auth_error = True
                signals.hint = "YouTube rejected the stream key or publish request."
                return

            if prefix == "ffmpeg" and not signals.saw_media and any(
                p in low
                for p in (
                    "failed to open",
                    "connection refused",
                    "connection reset",
                    "input/output error",
                    "i/o error",
                    "broken pipe",
                    "timed out",
                    "error number -",
                )
            ):
                signals.is_connect_error = True
                signals.hint = "Failed to connect to YouTube RTMPS ingest server."

    def _quality_spec(self, idx: int) -> str:
        order = self.settings.quality_order or ("best",)
        clamped = max(0, min(idx, len(order) - 1))
        return ",".join(order[clamped:])

    def _ingest_url(self, use_backup: bool) -> tuple[str, str]:
        if use_backup and self.settings.rtmp_backup_url:
            return "backup", build_rtmp_target(self.settings.rtmp_backup_url, self.settings.stream_key)
        return "primary", build_rtmp_target(self.settings.rtmp_url, self.settings.stream_key)

    def _build_streamlink_cmd(self, url: str, quality_spec: str) -> list[str]:
        cmd = [
            self.settings.streamlink_bin,
            "--stdout",
            "--loglevel",
            "info",
            "--stream-timeout",
            str(self.settings.stream_timeout_sec),
        ]
        if self.settings.cookies_file:
            cmd.extend(["--http-cookies-file", self.settings.cookies_file])
        cmd.extend(["--", url, quality_spec])
        return cmd

    def _build_ffmpeg_cmd(self, target: str) -> list[str]:
        return [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-progress",
            "pipe:1",
            "-stats_period",
            "2",
            "-loglevel",
            "warning",
            "-rw_timeout",
            str(self.settings.rw_timeout_sec * 1_000_000),
            "-fflags",
            "+genpts",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-flvflags",
            "no_duration_filesize",
            "-f",
            "flv",
            target,
        ]

    def _stop_unlocked(self) -> tuple[subprocess.Popen[bytes] | None, subprocess.Popen[str] | None]:
        self._run_id += 1
        if self._stop_event is not None:
            self._stop_event.set()
            self._stop_event = None
        sl_proc = self._sl_proc
        ff_proc = self._ff_proc
        self._sl_proc = None
        self._ff_proc = None
        self._state = "idle"
        self._url = ""
        self._session_started_at = None
        self._offline_remaining_sec = 0
        return sl_proc, ff_proc

    def stop(self, reason: str = "Stopped by user") -> None:
        with self._lock:
            was_active = self._state != "idle"
            sl_proc, ff_proc = self._stop_unlocked()
            if was_active:
                self._log_locked(reason)
        _terminate_process_group(sl_proc)
        _terminate_process_group(ff_proc)

    def _pump_bytes_stderr(
        self,
        run_id: int,
        pipe: Any,
        prefix: str,
        signals: _AttemptSignals,
    ) -> None:
        try:
            for raw in iter(pipe.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                self._classify_line(signals, prefix, line)
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._log_locked(f"{prefix}: {line}")
        except Exception:
            pass

    def _pump_text_stderr(
        self,
        run_id: int,
        pipe: Any,
        prefix: str,
        signals: _AttemptSignals,
    ) -> None:
        try:
            for raw in iter(pipe.readline, ""):
                line = raw.strip()
                if not line:
                    continue
                self._classify_line(signals, prefix, line)
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._log_locked(f"{prefix}: {line}")
        except Exception:
            pass

    def _pump_ffmpeg_progress(
        self,
        run_id: int,
        pipe: Any,
        signals: _AttemptSignals,
    ) -> None:
        try:
            for raw in iter(pipe.readline, ""):
                line = raw.strip()
                if not line.startswith("total_size="):
                    continue
                val = line.split("=", 1)[1].strip()
                if not val.isdigit():
                    continue
                first_bytes = signals.record_total_size(int(val))
                if first_bytes:
                    with self._lock:
                        if run_id != self._run_id:
                            return
                        if self._state == "starting":
                            self._state = "live"
                            self._last_error = ""
                            self._offline_remaining_sec = 0
                            self._log_locked("Stream is LIVE (media flowing to YouTube).")
        except Exception:
            pass

    def _sleep_with_countdown(
        self,
        run_id: int,
        stop_event: threading.Event,
        seconds: float,
        offline_deadline: float | None = None,
    ) -> bool:
        """Sleep interruptibly. Returns True if stopped early."""
        end = time.monotonic() + max(0.0, seconds)
        while True:
            if stop_event.is_set():
                return True
            now = time.monotonic()
            if offline_deadline is not None:
                rem = max(0, int(round(offline_deadline - now)))
                with self._lock:
                    if run_id != self._run_id:
                        return True
                    self._offline_remaining_sec = rem
            left = end - now
            if left <= 0:
                return False
            stop_event.wait(timeout=min(1.0, left))

    def _supervisor_loop(
        self,
        run_id: int,
        stop_event: threading.Event,
        url: str,
    ) -> None:
        order = self.settings.quality_order or ("best",)
        quality_idx = 0
        use_backup = False
        backoff_idx = 0
        fast_failures = 0
        connect_failures = 0
        auth_failures = 0
        offline_since: float | None = None
        offline_polls = 0
        attempt = 0

        while not stop_event.is_set():
            attempt += 1
            quality_spec = self._quality_spec(quality_idx)
            ingest_name, target = self._ingest_url(use_backup)
            attempt_start = time.monotonic()
            signals = _AttemptSignals(attempt_start)

            with self._lock:
                if run_id != self._run_id:
                    return
                self._state = "starting"
                self._active_quality = quality_spec
                self._active_ingest = ingest_name
                self._reconnect_attempts = max(0, attempt - 1)
                self._sl_exit = None
                self._ff_exit = None
                self._log_locked(
                    f"Starting attempt #{attempt}: {url} (quality={quality_spec}, ingest={ingest_name})"
                )

            sl_proc: subprocess.Popen[bytes] | None = None
            ff_proc: subprocess.Popen[str] | None = None
            try:
                sl_proc = subprocess.Popen(
                    self._build_streamlink_cmd(url, quality_spec),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
                assert sl_proc.stdout is not None
                ff_proc = subprocess.Popen(
                    self._build_ffmpeg_cmd(target),
                    stdin=sl_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    start_new_session=True,
                )
                sl_proc.stdout.close()
            except OSError as exc:
                err_msg = f"Failed to launch pipeline: {self._redact(str(exc))}"
                if sl_proc is not None and sl_proc.stdout is not None:
                    sl_proc.stdout.close()
                _terminate_process_group(sl_proc)
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._last_error = err_msg
                    self._state = "idle"
                    self._url = ""
                    self._session_started_at = None
                    self._log_locked(err_msg)
                return

            with self._lock:
                if run_id != self._run_id:
                    _terminate_process_group(sl_proc)
                    _terminate_process_group(ff_proc)
                    return
                self._sl_proc = sl_proc
                self._ff_proc = ff_proc

            t_sl_err = threading.Thread(
                target=self._pump_bytes_stderr,
                args=(run_id, sl_proc.stderr, "streamlink", signals),
                daemon=True,
            )
            t_ff_out = threading.Thread(
                target=self._pump_ffmpeg_progress,
                args=(run_id, ff_proc.stdout, signals),
                daemon=True,
            )
            t_ff_err = threading.Thread(
                target=self._pump_text_stderr,
                args=(run_id, ff_proc.stderr, "ffmpeg", signals),
                daemon=True,
            )
            t_sl_err.start()
            t_ff_out.start()
            t_ff_err.start()

            stalled = False
            while not stop_event.is_set():
                sl_rc = sl_proc.poll()
                ff_rc = ff_proc.poll()
                if sl_rc is not None or ff_rc is not None:
                    break

                saw_media, idle_for = signals.snapshot_stall(time.monotonic())
                limit = self.settings.stall_timeout_sec if saw_media else self.settings.startup_timeout_sec
                if idle_for >= limit:
                    stalled = True
                    break

                stop_event.wait(timeout=0.5)

            if stop_event.is_set():
                _terminate_process_group(sl_proc)
                _terminate_process_group(ff_proc)
                return

            if stalled:
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._log_locked(
                        f"Watchdog: no media progress for {int(signals.snapshot_stall(time.monotonic())[1])}s; restarting pipeline."
                    )
                _terminate_process_group(sl_proc)
                _terminate_process_group(ff_proc)
                sl_rc = sl_proc.poll()
                ff_rc = ff_proc.poll()
            elif ff_proc.poll() is not None and sl_proc.poll() is None:
                _terminate_process_group(sl_proc)
                sl_rc = sl_proc.poll()
                ff_rc = ff_proc.poll()
            else:
                with signals.lock:
                    had_media = signals.saw_media
                if had_media:
                    try:
                        ff_proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        _terminate_process_group(ff_proc)
                else:
                    _terminate_process_group(ff_proc)
                sl_rc = sl_proc.poll()
                ff_rc = ff_proc.poll()

            for reader in (t_sl_err, t_ff_out, t_ff_err):
                reader.join(timeout=0.5)

            run_duration = time.monotonic() - attempt_start
            with self._lock:
                if run_id != self._run_id:
                    return
                self._sl_proc = None
                self._ff_proc = None
                self._sl_exit = sl_rc
                self._ff_exit = ff_rc
                self._log_locked(
                    f"Attempt #{attempt} ended (streamlink={sl_rc}, ffmpeg={ff_rc}, duration={int(run_duration)}s, stalled={stalled})"
                )

            with signals.lock:
                is_offline = signals.is_offline
                is_codec_error = signals.is_codec_error
                is_connect_error = signals.is_connect_error
                is_auth_error = signals.is_auth_error
                saw_media = signals.saw_media
                hint = signals.hint

            if saw_media:
                offline_since = None
                offline_polls = 0
                connect_failures = 0
                auth_failures = 0

            # 1. Fatal auth / key rejection
            if is_auth_error:
                auth_failures += 1
                if auth_failures >= _MAX_AUTH_FAILURES:
                    self._finish_idle(run_id, hint or "YouTube rejected the stream key.")
                    return

            # 2. Source is offline (no stream to pull; does NOT check viewer count)
            if is_offline and not saw_media:
                wait_limit_sec = self.settings.offline_wait_minutes * 60.0
                if not self.settings.auto_reconnect or wait_limit_sec <= 0:
                    self._finish_idle(run_id, "Source is offline (no active stream found).")
                    return

                now = time.monotonic()
                if offline_since is None:
                    offline_since = now
                deadline = offline_since + wait_limit_sec
                remaining = deadline - now
                if remaining <= 0:
                    mins = f"{self.settings.offline_wait_minutes:g}"
                    self._finish_idle(run_id, f"Source stayed offline for {mins} minutes; stopped.")
                    return

                offline_polls += 1
                delay = min(
                    remaining,
                    _OFFLINE_POLL_FIRST_SEC if offline_polls == 1 else _OFFLINE_POLL_NEXT_SEC,
                )
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._state = "waiting_offline"
                    self._last_error = (
                        f"Source offline. Waiting up to {int(round(remaining))}s before auto-stop."
                    )
                    self._offline_remaining_sec = int(round(remaining))
                    self._log_locked(
                        f"Source offline; next check in {int(round(delay))}s ({int(round(remaining))}s left before stop)."
                    )
                if self._sleep_with_countdown(run_id, stop_event, delay, offline_deadline=deadline):
                    return
                continue

            # If auto-reconnect is disabled, stop on first error/drop.
            if not self.settings.auto_reconnect:
                msg = hint or f"Relay exited (streamlink={sl_rc}, ffmpeg={ff_rc})."
                self._finish_idle(run_id, msg)
                return

            # 3. Codec incompatible with legacy FLV -> skip rung immediately
            if is_codec_error:
                if quality_idx < len(order) - 1:
                    quality_idx += 1
                    fast_failures = 0
                    next_spec = self._quality_spec(quality_idx)
                    self._set_reconnecting(
                        run_id,
                        f"Codec incompatible with FLV; stepping down quality to {next_spec}.",
                    )
                    if self._sleep_with_countdown(run_id, stop_event, 2.0):
                        return
                    continue
                self._finish_idle(run_id, hint or "Source codec is incompatible with FLV.")
                return

            # 4. Ingest connect failure -> toggle primary <-> backup RTMP(S)
            if is_connect_error and not saw_media:
                connect_failures += 1
                if connect_failures >= _MAX_CONNECT_FAILURES:
                    self._finish_idle(
                        run_id,
                        "Failed to connect to both primary and backup YouTube RTMPS ingest servers.",
                    )
                    return
                if self.settings.rtmp_backup_url:
                    use_backup = not use_backup

            # 5. Normal drop / stall backoff & rapid-failure quality step-down
            if run_duration >= _STABLE_RUN_SEC and saw_media and not stalled:
                backoff_idx = 0
                fast_failures = 0
                delay = _BACKOFF_SCHEDULE[0]
            else:
                if run_duration < _FAST_FAIL_SEC and not is_connect_error:
                    fast_failures += 1
                    if fast_failures >= 2 and quality_idx < len(order) - 1:
                        quality_idx += 1
                        fast_failures = 0
                        self.log(
                            f"Repeated rapid failures; stepping down quality to {self._quality_spec(quality_idx)}."
                        )
                delay = _BACKOFF_SCHEDULE[min(backoff_idx, len(_BACKOFF_SCHEDULE) - 1)]
                backoff_idx = min(backoff_idx + 1, len(_BACKOFF_SCHEDULE) - 1)

            reason = hint or ("Stream stalled; reconnecting..." if stalled else "Stream dropped; reconnecting...")
            self._set_reconnecting(run_id, f"{reason} Retry in {int(delay)}s.")
            if self._sleep_with_countdown(run_id, stop_event, delay):
                return

    def _set_reconnecting(self, run_id: int, message: str) -> None:
        with self._lock:
            if run_id != self._run_id:
                return
            self._state = "reconnecting"
            self._last_error = message
            self._offline_remaining_sec = 0
            self._log_locked(message)

    def _finish_idle(self, run_id: int, message: str) -> None:
        with self._lock:
            if run_id != self._run_id:
                return
            self._state = "idle"
            self._url = ""
            self._session_started_at = None
            self._offline_remaining_sec = 0
            self._last_error = message
            self._log_locked(message)

    def start(self, raw_text: str) -> tuple[bool, str]:
        if not self.settings.stream_key:
            return False, "Missing TVRELAY_YT_KEY in environment or .env"

        url = extract_and_resolve(
            raw_text,
            allowed_shortener_hosts=self.settings.allowed_shortener_hosts,
            timeout_sec=self.settings.resolve_timeout_sec,
            user_agent=self.settings.user_agent,
            log_fn=self.log,
        )
        if not url:
            return False, "No valid link found"

        with self._lock:
            sl_proc, ff_proc = self._stop_unlocked()
            run_id = self._run_id
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._state = "starting"
            self._url = url
            self._session_started_at = time.time()
            self._last_error = ""
            self._sl_exit = None
            self._ff_exit = None
            self._reconnect_attempts = 0
            self._active_quality = self._quality_spec(0)
            self._active_ingest = "primary"
            self._offline_remaining_sec = 0

        _terminate_process_group(sl_proc)
        _terminate_process_group(ff_proc)

        threading.Thread(
            target=self._supervisor_loop,
            args=(run_id, stop_event, url),
            daemon=True,
        ).start()
        return True, url

    def status(self) -> dict[str, Any]:
        with self._lock:
            active = self._state != "idle"
            uptime = (
                int(time.time() - self._session_started_at)
                if (active and self._session_started_at)
                else 0
            )
            return {
                "configured": bool(self.settings.stream_key),
                "running": active,
                "state": self._state,
                "url": self._url if active else "",
                "youtube_watch_url": self.settings.youtube_watch_url,
                "uptime": uptime,
                "active_quality": self._active_quality if active else "",
                "active_ingest": self._active_ingest if active else "",
                "reconnect_attempts": self._reconnect_attempts,
                "offline_remaining_sec": self._offline_remaining_sec,
                "last_error": self._last_error,
                "streamlink_exit": self._sl_exit,
                "ffmpeg_exit": self._ff_exit,
                "logs": list(self._logs)[-30:],
                "presets": [{"name": p.name, "url": p.url} for p in self.settings.presets],
                "auth_required": bool(self.settings.api_token),
            }