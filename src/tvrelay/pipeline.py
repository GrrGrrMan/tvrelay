"""Shell-free streamlink -> ffmpeg RTMPS relay manager with clean teardown."""

from __future__ import annotations

import collections
import os
import signal
import subprocess
import threading
import time
from typing import Any

from .config import Settings
from .resolver import extract_and_resolve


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


class RelayManager:
    """Manages a single active streamlink -> ffmpeg relay pipeline."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._run_id = 0
        self._sl_proc: subprocess.Popen[bytes] | None = None
        self._ff_proc: subprocess.Popen[str] | None = None
        self._url = ""
        self._started_at: float | None = None
        self._last_error = ""
        self._logs: collections.deque[str] = collections.deque(maxlen=60)
        self._sl_exit: int | None = None
        self._ff_exit: int | None = None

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

    def _detect_known_error(self, line: str) -> str:
        low = line.lower()
        if "not compatible with flv" in low and ("hevc" in low or "h265" in low):
            return (
                "Source uses HEVC (H.265), which Debian 12 ffmpeg 5.1 cannot mux into FLV. "
                "Try a different quality setting or point ffmpeg_bin to a static FFmpeg 6+ ARM64 binary."
            )
        if "unable to find channel" in low or "no playable streams found" in low:
            return "Channel is offline or no playable streams were found."
        if "failed to open" in low and "rtmp" in low:
            return "Failed to connect to YouTube RTMPS ingest server (check stream key and network)."
        return ""

    def _build_streamlink_cmd(self, url: str) -> list[str]:
        cmd = [self.settings.streamlink_bin, "--stdout", "--loglevel", "info"]
        if self.settings.cookies_file:
            cmd.extend(["--http-cookies-file", self.settings.cookies_file])
        cmd.extend(["--", url, self.settings.quality])
        return cmd

    def _build_ffmpeg_cmd(self) -> list[str]:
        target = f"{self.settings.rtmp_url}/{self.settings.stream_key}"
        return [
            self.settings.ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "warning",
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

    def _stop_unlocked(self) -> None:
        self._run_id += 1
        ff_proc = self._ff_proc
        sl_proc = self._sl_proc
        self._ff_proc = None
        self._sl_proc = None
        self._url = ""
        self._started_at = None

        _terminate_process_group(sl_proc)
        _terminate_process_group(ff_proc)

    def stop(self, reason: str = "Stopped by user") -> None:
        with self._lock:
            had_proc = self._is_running_unlocked()
            self._stop_unlocked()
            if had_proc:
                self._log_locked(reason)

    def _is_running_unlocked(self) -> bool:
        sl_alive = self._sl_proc is not None and self._sl_proc.poll() is None
        ff_alive = self._ff_proc is not None and self._ff_proc.poll() is None
        return sl_alive and ff_alive

    def _pump_bytes_stream(self, run_id: int, pipe: Any, prefix: str) -> None:
        try:
            for raw in iter(pipe.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._log_locked(f"{prefix}: {line}")
                    hint = self._detect_known_error(line)
                    if hint:
                        self._last_error = hint
        except Exception:
            pass

    def _pump_text_stream(self, run_id: int, pipe: Any, prefix: str) -> None:
        try:
            for raw in iter(pipe.readline, ""):
                line = raw.strip()
                if not line:
                    continue
                with self._lock:
                    if run_id != self._run_id:
                        return
                    self._log_locked(f"{prefix}: {line}")
                    hint = self._detect_known_error(line)
                    if hint:
                        self._last_error = hint
        except Exception:
            pass

    def _monitor(
        self,
        run_id: int,
        sl_proc: subprocess.Popen[bytes],
        ff_proc: subprocess.Popen[str],
    ) -> None:
        while True:
            with self._lock:
                if run_id != self._run_id:
                    return
            sl_rc = sl_proc.poll()
            ff_rc = ff_proc.poll()
            if sl_rc is not None or ff_rc is not None:
                break
            time.sleep(0.5)

        if ff_rc is not None and sl_rc is None:
            _terminate_process_group(sl_proc)
            sl_rc = sl_proc.poll()
        elif sl_rc is not None and ff_rc is None:
            try:
                ff_proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                _terminate_process_group(ff_proc)
            ff_rc = ff_proc.poll()

        with self._lock:
            if run_id != self._run_id:
                return
            self._sl_exit = sl_rc
            self._ff_exit = ff_rc
            self._sl_proc = None
            self._ff_proc = None
            self._started_at = None
            self._log_locked(f"Relay stopped (streamlink={sl_rc}, ffmpeg={ff_rc})")
            if not self._last_error and (sl_rc not in (0, None) or ff_rc not in (0, None)):
                self._last_error = f"Relay exited unexpectedly (streamlink={sl_rc}, ffmpeg={ff_rc})."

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

        sl_cmd = self._build_streamlink_cmd(url)
        ff_cmd = self._build_ffmpeg_cmd()

        with self._lock:
            self._stop_unlocked()
            run_id = self._run_id
            self._last_error = ""
            self._sl_exit = None
            self._ff_exit = None
            self._log_locked(f"Starting relay: {url} (quality={self.settings.quality})")

            sl_proc: subprocess.Popen[bytes] | None = None
            try:
                sl_proc = subprocess.Popen(
                    sl_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
                assert sl_proc.stdout is not None
                ff_proc = subprocess.Popen(
                    ff_cmd,
                    stdin=sl_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                )
                # Close parent copy so EOF/SIGPIPE propagates cleanly.
                sl_proc.stdout.close()
            except OSError as exc:
                self._last_error = f"Failed to launch pipeline: {self._redact(str(exc))}"
                self._log_locked(self._last_error)
                if sl_proc is not None and sl_proc.stdout is not None:
                    sl_proc.stdout.close()
                _terminate_process_group(sl_proc)
                return False, self._last_error

            self._sl_proc = sl_proc
            self._ff_proc = ff_proc
            self._url = url
            self._started_at = time.time()

            threading.Thread(
                target=self._pump_bytes_stream,
                args=(run_id, sl_proc.stderr, "streamlink"),
                daemon=True,
            ).start()
            threading.Thread(
                target=self._pump_text_stream,
                args=(run_id, ff_proc.stdout, "ffmpeg"),
                daemon=True,
            ).start()
            threading.Thread(
                target=self._monitor,
                args=(run_id, sl_proc, ff_proc),
                daemon=True,
            ).start()

        return True, url

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self._is_running_unlocked()
            uptime = int(time.time() - self._started_at) if (running and self._started_at) else 0
            return {
                "configured": bool(self.settings.stream_key),
                "running": running,
                "url": self._url if running else "",
                "uptime": uptime,
                "last_error": self._last_error,
                "streamlink_exit": self._sl_exit,
                "ffmpeg_exit": self._ff_exit,
                "logs": list(self._logs)[-25:],
                "presets": [{"name": p.name, "url": p.url} for p in self.settings.presets],
                "auth_required": bool(self.settings.api_token),
            }