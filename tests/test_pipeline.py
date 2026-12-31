import time
from pathlib import Path

from tvrelay.config import Settings
from tvrelay.pipeline import RelayManager, build_rtmp_target


def _write_exec(path: Path, body: str) -> str:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_build_rtmp_target_preserves_query():
    assert (
        build_rtmp_target("rtmps://a.rtmps.youtube.com:443/live2", "KEY123")
        == "rtmps://a.rtmps.youtube.com:443/live2/KEY123"
    )
    assert (
        build_rtmp_target("rtmps://b.rtmps.youtube.com:443/live2?backup=1", "KEY123")
        == "rtmps://b.rtmps.youtube.com:443/live2/KEY123?backup=1"
    )


def test_hevc_steps_down_quality_and_redacts_key(tmp_path: Path):
    log_file = tmp_path / "sl_args.txt"
    sl = _write_exec(
        tmp_path / "sl.py",
        f"""
import sys, time
with open({str(log_file)!r}, "a", encoding="utf-8") as f:
    f.write(sys.argv[-1] + "\\n")
sys.stdout.buffer.write(b"x")
sys.stdout.flush()
time.sleep(2)
""",
    )
    ff = _write_exec(
        tmp_path / "ff.py",
        """
import sys, time
with open(__file__ + ".count", "a+") as f:
    f.seek(0)
    n = len(f.read().splitlines())
    f.write("1\\n")
if n == 0:
    sys.stderr.write(f"Video codec hevc not compatible with flv key={sys.argv[-1]}\\n")
    sys.stderr.flush()
    sys.exit(1)
sys.stdout.write("total_size=4096\\nprogress=continue\\n")
sys.stdout.flush()
time.sleep(10)
""",
    )
    settings = Settings(
        stream_key="SECRETXYZ",
        quality_order=("full_hd1", "hd1", "best"),
        streamlink_bin=sl,
        ffmpeg_bin=ff,
        stall_timeout_sec=10,
        startup_timeout_sec=10,
    )
    mgr = RelayManager(settings)
    ok, _ = mgr.start("https://live.douyin.com/646454278948")
    assert ok
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            st = mgr.status()
            if st["state"] == "live":
                break
            time.sleep(0.1)
        st = mgr.status()
        assert st["state"] == "live", st
        assert st["active_quality"] == "hd1,best", st
        assert "SECRETXYZ" not in "\n".join(st["logs"])
        assert "[REDACTED]" in "\n".join(st["logs"])
        recorded = log_file.read_text(encoding="utf-8").splitlines()
        assert recorded[0] == "full_hd1,hd1,best"
        assert recorded[1] == "hd1,best"
    finally:
        mgr.stop()


def test_rtmp_connect_error_alternates_backup(tmp_path: Path):
    targets = tmp_path / "targets.txt"
    sl = _write_exec(tmp_path / "sl.py", "import time\ntime.sleep(5)\n")
    ff = _write_exec(
        tmp_path / "ff.py",
        f"""
import sys, time
with open({str(targets)!r}, "a", encoding="utf-8") as f:
    f.write(sys.argv[-1] + "\\n")
if "backup=1" not in sys.argv[-1]:
    sys.stderr.write("Failed to open rtmps://primary\\n")
    sys.stderr.flush()
    sys.exit(1)
sys.stdout.write("total_size=8192\\nprogress=continue\\n")
sys.stdout.flush()
time.sleep(10)
""",
    )
    settings = Settings(
        stream_key="MYKEY",
        rtmp_url="rtmps://a.rtmps.youtube.com:443/live2",
        rtmp_backup_url="rtmps://b.rtmps.youtube.com:443/live2?backup=1",
        streamlink_bin=sl,
        ffmpeg_bin=ff,
        stall_timeout_sec=10,
        startup_timeout_sec=10,
    )
    mgr = RelayManager(settings)
    ok, _ = mgr.start("https://live.douyin.com/646454278948")
    assert ok
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            st = mgr.status()
            if st["state"] == "live":
                break
            time.sleep(0.1)
        st = mgr.status()
        assert st["state"] == "live", st
        assert st["active_ingest"] == "backup", st
        seen = targets.read_text(encoding="utf-8").splitlines()
        assert seen[0] == "rtmps://a.rtmps.youtube.com:443/live2/MYKEY"
        assert seen[1] == "rtmps://b.rtmps.youtube.com:443/live2/MYKEY?backup=1"
    finally:
        mgr.stop()


def test_offline_waits_then_autostops(tmp_path: Path):
    sl = _write_exec(
        tmp_path / "sl.py",
        """
import sys
sys.stderr.write("error: No playable streams found on this URL\\n")
sys.stderr.flush()
sys.exit(1)
""",
    )
    ff = _write_exec(tmp_path / "ff.py", "import time\ntime.sleep(5)\n")
    settings = Settings(
        stream_key="MYKEY",
        streamlink_bin=sl,
        ffmpeg_bin=ff,
        offline_wait_minutes=0.01,
    )
    mgr = RelayManager(settings)
    ok, _ = mgr.start("https://live.douyin.com/646454278948")
    assert ok
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        st = mgr.status()
        if st["state"] == "idle":
            break
        time.sleep(0.1)
    st = mgr.status()
    assert st["state"] == "idle", st
    assert "stayed offline" in st["last_error"], st


def test_stall_watchdog_triggers_reconnect(tmp_path: Path):
    count_file = tmp_path / "runs.txt"
    sl = _write_exec(tmp_path / "sl.py", "import time\ntime.sleep(15)\n")
    ff = _write_exec(
        tmp_path / "ff.py",
        f"""
import sys, time
with open({str(count_file)!r}, "a+", encoding="utf-8") as f:
    f.seek(0)
    n = len(f.read().splitlines())
    f.write("run\\n")
sys.stdout.write("total_size=1024\\nprogress=continue\\n")
sys.stdout.flush()
if n == 0:
    time.sleep(15)
for i in range(2, 10):
    time.sleep(0.5)
    sys.stdout.write(f"total_size={{i * 1024}}\\nprogress=continue\\n")
    sys.stdout.flush()
""",
    )
    settings = Settings(
        stream_key="MYKEY",
        streamlink_bin=sl,
        ffmpeg_bin=ff,
        stall_timeout_sec=2,
        startup_timeout_sec=4,
    )
    mgr = RelayManager(settings)
    ok, _ = mgr.start("https://live.douyin.com/646454278948")
    assert ok
    try:
        deadline = time.monotonic() + 9.0
        while time.monotonic() < deadline:
            if count_file.exists() and len(count_file.read_text().splitlines()) >= 2:
                break
            time.sleep(0.1)
        assert count_file.exists() and len(count_file.read_text().splitlines()) >= 2
        assert any("Watchdog: no media progress" in l for l in mgr.status()["logs"])
    finally:
        mgr.stop()