"""CLI entrypoint for tvrelay."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import urllib.error
import urllib.request

from .config import load_settings
from .pipeline import RelayManager
from .web import create_server


def _cmd_serve(args: argparse.Namespace) -> int:
    settings = load_settings(args.config, args.env)
    manager = RelayManager(settings)
    server = create_server(manager)

    def _shutdown(signum: int, _frame: object) -> None:
        print(f"tvrelay received signal {signum}; shutting down...", flush=True)
        manager.stop(reason=f"Stopped on signal {signum}")
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    print(
        f"tvrelay listening on http://{settings.host}:{settings.port} "
        f"(key_configured={bool(settings.stream_key)}, presets={len(settings.presets)})",
        flush=True,
    )
    try:
        server.serve_forever()
    except SystemExit:
        pass
    finally:
        manager.stop(reason="Server shutdown")
        server.server_close()
    return 0


def _local_request(port: int, method: str, path: str, token: str, payload: dict | None = None) -> int:
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(resp.read().decode("utf-8", errors="replace"))
            return 0
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8", errors="replace"), file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"Connection error: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tvrelay", description="Livestream relay to YouTube RTMPS")
    parser.add_argument("--config", default=None, help="Path to config.toml")
    parser.add_argument("--env", default=None, help="Path to .env file")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("serve", help="Run the HTTP server and relay manager")
    sub.add_parser("status", help="Fetch /api/status from local daemon")
    p_start = sub.add_parser("start", help="Start relaying a link via local daemon")
    p_start.add_argument("url", help="Stream URL, room ID, or share text")
    sub.add_parser("stop", help="Stop the active relay via local daemon")

    args = parser.parse_args(argv)
    if args.command == "serve":
        return _cmd_serve(args)

    settings = load_settings(args.config, args.env)
    if args.command == "status":
        return _local_request(settings.port, "GET", "/api/status", settings.api_token)
    if args.command == "start":
        return _local_request(settings.port, "POST", "/api/start", settings.api_token, {"url": args.url})
    if args.command == "stop":
        return _local_request(settings.port, "POST", "/api/stop", settings.api_token)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())