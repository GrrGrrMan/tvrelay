import json
import threading
import urllib.error
import urllib.request

from tvrelay.config import Preset, Settings
from tvrelay.pipeline import RelayManager
from tvrelay.web import create_server


def _start_test_server(api_token=""):
    settings = Settings(
        host="127.0.0.1",
        port=0,
        stream_key="",
        api_token=api_token,
        presets=(Preset(name="Demo", url="https://live.douyin.com/646454278948"),),
    )
    manager = RelayManager(settings)
    server = create_server(manager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def test_healthz_and_status():
    server, port = _start_test_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz") as r:
            assert json.loads(r.read()) == {"ok": True}
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status") as r:
            data = json.loads(r.read())
            assert data["configured"] is False
            assert data["running"] is False
            assert data["state"] == "idle"
            assert data["reconnect_attempts"] == 0
            assert data["offline_remaining_sec"] == 0
            assert data["presets"] == [{"name": "Demo", "url": "https://live.douyin.com/646454278948"}]
    finally:
        server.shutdown()
        server.server_close()


def test_start_missing_key_returns_400():
    server, port = _start_test_server()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/start",
            data=b"https://live.douyin.com/646454278948",
            headers={"Content-Type": "text/plain"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req)
            assert False, "expected HTTP 400"
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            body = json.loads(exc.read())
            assert body["ok"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_auth_token_enforced():
    server, port = _start_test_server(api_token="secret123")
    try:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status")
            assert False, "expected HTTP 401"
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/status",
            headers={"Authorization": "Bearer secret123"},
        )
        with urllib.request.urlopen(req) as r:
            assert r.status == 200
    finally:
        server.shutdown()
        server.server_close()


def test_404_and_favicon_204():
    server, port = _start_test_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico") as r:
            assert r.status == 204
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/does-not-exist")
            assert False, "expected HTTP 404"
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.shutdown()
        server.server_close()