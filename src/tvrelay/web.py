"""Threaded stdlib HTTP server and mobile-first UI for tvrelay."""

from __future__ import annotations

import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .pipeline import RelayManager

MAX_BODY_BYTES = 16 * 1024

MANIFEST_JSON = json.dumps(
    {
        "name": "TV Relay",
        "short_name": "TV Relay",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#10131a",
        "theme_color": "#10131a",
        "icons": [
            {
                "src": "/icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
            }
        ],
        "share_target": {
            "action": "/",
            "method": "GET",
            "params": {"title": "title", "text": "text", "url": "url"},
        },
    },
    ensure_ascii=False,
)

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <rect width="128" height="128" rx="28" fill="#1a1f2b"/>
  <rect x="20" y="28" width="88" height="60" rx="10" fill="none" stroke="#3b82f6" stroke-width="8"/>
  <polygon points="56,46 56,70 78,58" fill="#4ade80"/>
  <line x1="44" y1="100" x2="84" y2="100" stroke="#9ca3af" stroke-width="8" stroke-linecap="round"/>
</svg>
"""

INDEX_HTML = """<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<meta name="theme-color" content="#10131a">
<link rel="manifest" href="/manifest.json">
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<title>TV Relay</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;padding:18px;background:#10131a;color:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
  .card{max-width:480px;margin:0 auto;background:#1a1f2b;border-radius:18px;padding:20px;box-shadow:0 8px 30px rgba(0,0,0,.35)}
  h1{margin:0 0 12px;font-size:24px;display:flex;align-items:center;justify-content:space-between;gap:8px}
  .badge{font-size:13px;padding:6px 12px;border-radius:999px;font-weight:700;display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
  .dot{width:8px;height:8px;border-radius:50%;display:inline-block}
  .live{background:#14532d;color:#4ade80}.live .dot{background:#4ade80}
  .starting,.reconnecting,.waiting_offline{background:#451a03;color:#fde68a}
  .starting .dot,.reconnecting .dot,.waiting_offline .dot{background:#fbbf24}
  .idle{background:#2a3140;color:#9ca3af}.idle .dot{background:#9ca3af}
  button{width:100%;border:0;border-radius:14px;padding:16px;font-size:19px;font-weight:700;cursor:pointer;margin-top:10px}
  button:disabled{opacity:.55;cursor:not-allowed}
  .preset{background:#2563eb;color:#fff}
  .go{background:#16a34a;color:#fff}
  .stop{background:#dc2626;color:#fff}
  textarea,input{width:100%;border-radius:14px;border:1px solid #374151;background:#0f131b;color:#fff;padding:12px;font-size:16px;margin-top:12px}
  textarea{height:96px;resize:none}
  .info{font-size:14px;color:#9ca3af;margin:8px 0 0;word-break:break-all}
  .meta{font-size:12px;color:#6b7280;margin:4px 0 0;word-break:break-all}
  .warn{margin-top:10px;padding:10px 12px;border-radius:10px;background:#451a03;color:#fde68a;font-size:14px;display:none}
  .err{margin-top:10px;padding:10px 12px;border-radius:10px;background:#450a0a;color:#fca5a5;font-size:14px;display:none}
  .msg{margin-top:10px;font-size:15px;min-height:22px;color:#fde047}

  /* Non-intrusive YouTube sync banner */
  .yt-banner{margin-top:14px;background:#131c2e;border:1px solid #1e3a8a;border-radius:14px;padding:14px;display:none;animation:fadeIn .2s ease}
  .yt-header{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px}
  .yt-title{font-size:14px;font-weight:700;color:#93c5fd}
  .yt-close{background:none;border:none;color:#9ca3af;font-size:18px;line-height:1;cursor:pointer;padding:0 4px;width:auto;margin:0}
  .yt-desc{font-size:13px;color:#94a3b8;line-height:1.4;margin-bottom:10px}
  .yt-actions{display:flex;gap:8px;align-items:center}
  .yt-btn{flex:1;display:inline-block;background:#dc2626;color:#fff;text-decoration:none;text-align:center;padding:12px;border-radius:10px;font-size:15px;font-weight:700}
  .yt-btn:active{background:#b91c1c}
  .yt-cfg-btn{width:42px;border:1px solid #334155;background:#0f172a;color:#94a3b8;border-radius:10px;padding:10px;font-size:16px;cursor:pointer;margin:0}

  details{margin-top:16px;color:#9ca3af;font-size:12px}
  pre{background:#0b0e14;padding:10px;border-radius:10px;overflow-x:auto;white-space:pre-wrap;margin-top:8px;max-height:240px}
  @keyframes fadeIn{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:translateY(0)}}
</style>
</head>
<body>
<div class="card">
  <h1><span>TV Relay</span><span id="badge" class="badge idle"><span class="dot"></span><span id="badgeText">Idle</span></span></h1>
  <div id="info" class="info">Open YouTube on the TV to watch.</div>
  <div id="meta" class="meta"></div>
  <div id="configWarn" class="warn"></div>
  <div id="lastErr" class="err"></div>
  <div id="presets"></div>
  <textarea id="url" placeholder="Paste Douyin / TikTok share text or link..."></textarea>
  <button id="playBtn" class="go">Play on TV</button>
  <button id="stopBtn" class="stop">Stop</button>

  <!-- Non-intrusive YouTube TV History sync card -->
  <div id="ytBanner" class="yt-banner">
    <div class="yt-header">
      <span class="yt-title">📺 TV Watch History Sync</span>
      <button type="button" class="yt-close" onclick="dismissYtBanner()" title="Dismiss">✕</button>
    </div>
    <div class="yt-desc">Open once on this phone so it appears at the top of your TV YouTube app's History:</div>
    <div class="yt-actions">
      <a id="ytLinkBtn" href="#" target="_blank" rel="noopener noreferrer" class="yt-btn">▶ Open in YouTube</a>
      <button type="button" class="yt-cfg-btn" onclick="promptYtUrl()" title="Configure YouTube Stream Link">⚙</button>
    </div>
  </div>

  <div id="authBox" style="display:none">
    <input id="token" type="password" placeholder="API token">
  </div>
  <div id="msg" class="msg"></div>
  <details>
    <summary>Logs</summary>
    <pre id="logs"></pre>
  </details>
</div>
<script>
const el = id => document.getElementById(id);
let busy = false;
let presetsRendered = false;
let serverYtUrl = '';
let bannerDismissed = false;

const tokenInput = el('token');
tokenInput.value = localStorage.getItem('tvrelay_token') || '';
tokenInput.addEventListener('change', () => {
  localStorage.setItem('tvrelay_token', tokenInput.value.trim());
});

const qp = new URLSearchParams(window.location.search);
const shared = qp.get('url') || qp.get('text') || '';
if (shared) {
  el('url').value = shared;
}

const STATE_LABELS = {
  idle: 'Idle',
  starting: 'Connecting',
  live: 'LIVE',
  reconnecting: 'Reconnecting',
  waiting_offline: 'Waiting'
};

const fmt = s => {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return (h ? h + 'h ' : '') + m + 'm ' + sec + 's';
};

function authHeaders(extra) {
  const h = Object.assign({}, extra || {});
  const t = tokenInput.value.trim();
  if (t) h['Authorization'] = 'Bearer ' + t;
  return h;
}

function getActiveYtUrl() {
  return localStorage.getItem('tvrelay_yt_url') || serverYtUrl || '';
}

function updateYtBanner(isRunning) {
  const banner = el('ytBanner');
  const btn = el('ytLinkBtn');
  const targetUrl = getActiveYtUrl();

  if (!isRunning || bannerDismissed) {
    banner.style.display = 'none';
    return;
  }

  banner.style.display = 'block';
  if (targetUrl) {
    btn.href = targetUrl;
    btn.onclick = null;
    btn.textContent = '▶ Open in YouTube';
  } else {
    btn.href = '#';
    btn.onclick = (e) => { e.preventDefault(); promptYtUrl(); };
    btn.textContent = '⚙ Set YouTube Link';
  }
}

function dismissYtBanner() {
  bannerDismissed = true;
  el('ytBanner').style.display = 'none';
}

function promptYtUrl() {
  const cur = getActiveYtUrl();
  const input = prompt('Enter your YouTube stream watch link (e.g. https://youtu.be/xxx):', cur);
  if (input !== null) {
    const trimmed = input.trim();
    if (trimmed) {
      localStorage.setItem('tvrelay_yt_url', trimmed);
    } else {
      localStorage.removeItem('tvrelay_yt_url');
    }
    updateYtBanner(true);
  }
}

async function refresh() {
  try {
    const r = await fetch('/api/status', {headers: authHeaders()});
    if (!r.ok) {
      if (r.status === 401) el('authBox').style.display = 'block';
      return;
    }
    const d = await r.json();
    const st = d.state || (d.running ? 'live' : 'idle');
    serverYtUrl = d.youtube_watch_url || '';

    el('badge').className = 'badge ' + st;
    el('badgeText').textContent = STATE_LABELS[st] || st;
    el('info').textContent = d.running
      ? (d.url + ' (' + fmt(d.uptime) + ')')
      : 'Open YouTube on the TV to watch.';
    if (d.running) {
      const parts = [];
      if (d.active_ingest) parts.push('ingest: ' + d.active_ingest);
      if (d.reconnect_attempts > 0) parts.push('retries: ' + d.reconnect_attempts);
      if (d.state === 'waiting_offline' && d.offline_remaining_sec > 0) {
        parts.push('auto-stop in ' + fmt(d.offline_remaining_sec));
      }
      el('meta').textContent = parts.join(' | ');
    } else {
      el('meta').textContent = '';
      bannerDismissed = false;
    }

    updateYtBanner(d.running);

    const cw = el('configWarn');
    if (!d.configured) {
      cw.style.display = 'block';
      cw.textContent = 'Missing TVRELAY_YT_KEY in /opt/tvrelay/.env on the server.';
    } else {
      cw.style.display = 'none';
    }
    const le = el('lastErr');
    if (d.last_error && st !== 'live') {
      le.style.display = 'block';
      le.textContent = d.last_error;
    } else {
      le.style.display = 'none';
    }
    el('authBox').style.display = d.auth_required ? 'block' : 'none';
    el('logs').textContent = (d.logs || []).join('\\n');
    if (!presetsRendered && Array.isArray(d.presets)) {
      const box = el('presets');
      box.textContent = '';
      d.presets.forEach(x => {
        const btn = document.createElement('button');
        btn.className = 'preset';
        btn.textContent = x.name;
        btn.onclick = () => sendStart(x.url);
        box.appendChild(btn);
      });
      presetsRendered = true;
    }
  } catch (e) {}
}

function setBusy(state) {
  busy = state;
  el('playBtn').disabled = state;
  el('stopBtn').disabled = state;
}

async function sendStart(url) {
  if (busy) return;
  const trimmed = (url || '').trim();
  if (!trimmed) {
    el('msg').textContent = 'Paste a link first.';
    return;
  }
  setBusy(true);
  bannerDismissed = false;
  el('msg').textContent = 'Connecting...';
  try {
    const r = await fetch('/api/start', {
      method: 'POST',
      headers: authHeaders({'Content-Type': 'application/json'}),
      body: JSON.stringify({url: trimmed})
    });
    const d = await r.json();
    el('msg').textContent = (r.ok && d.ok) ? 'Started. Open YouTube on the TV.' : ('Error: ' + (d.message || r.status));
    if (r.ok && d.ok) el('url').value = '';
  } catch (e) {
    el('msg').textContent = 'Network error: ' + e;
  } finally {
    setBusy(false);
    refresh();
  }
}

async function sendStop() {
  if (busy) return;
  setBusy(true);
  try {
    const r = await fetch('/api/stop', {method: 'POST', headers: authHeaders()});
    el('msg').textContent = r.ok ? 'Stopped.' : ('Error: ' + r.status);
    bannerDismissed = false;
  } catch (e) {
    el('msg').textContent = 'Network error: ' + e;
  } finally {
    setBusy(false);
    refresh();
  }
}

el('playBtn').onclick = () => sendStart(el('url').value);
el('stopBtn').onclick = () => sendStop();
refresh();
setInterval(refresh, 2500);
</script>
</body>
</html>
"""


def _parse_start_payload(body: str, content_type: str) -> str:
    ctype = content_type.split(";", 1)[0].strip().lower()
    if ctype == "application/json":
        obj = json.loads(body) if body else {}
        if isinstance(obj, dict):
            return str(obj.get("url") or obj.get("text") or "")
        return ""
    if ctype == "application/x-www-form-urlencoded":
        qs = parse_qs(body)
        return str((qs.get("url") or qs.get("text") or [""])[0])
    try:
        obj = json.loads(body)
        if isinstance(obj, dict):
            return str(obj.get("url") or obj.get("text") or "")
    except json.JSONDecodeError:
        pass
    return body


def make_handler(manager: RelayManager) -> type[BaseHTTPRequestHandler]:
    api_token = manager.settings.api_token

    class RelayHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            if args and isinstance(args[0], str) and "/api/status" in args[0]:
                return
            print(f"{self.address_string()} - {fmt % args}", flush=True)

        def _send_bytes(self, body: bytes, content_type: str, code: int = 200) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, obj: dict[str, Any], code: int = 200) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(data, "application/json; charset=utf-8", code)

        def _authorized(self) -> bool:
            if not api_token:
                return True
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                candidate = auth[7:].strip()
            else:
                candidate = self.headers.get("X-TVRelay-Token", "").strip()
            return bool(candidate) and hmac.compare_digest(candidate, api_token)

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/healthz":
                self._send_json({"ok": True})
                return
            if path == "/api/status":
                if not self._authorized():
                    self._send_json({"ok": False, "message": "Unauthorized"}, 401)
                    return
                self._send_json(manager.status())
                return
            if path == "/manifest.json":
                self._send_bytes(MANIFEST_JSON.encode("utf-8"), "application/manifest+json; charset=utf-8")
                return
            if path == "/icon.svg":
                self._send_bytes(ICON_SVG.encode("utf-8"), "image/svg+xml")
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/":
                self._send_bytes(INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            self._send_json({"ok": False, "message": "Not found"}, 404)

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            if path not in ("/api/start", "/api/stop"):
                self._send_json({"ok": False, "message": "Not found"}, 404)
                return
            if not self._authorized():
                self._send_json({"ok": False, "message": "Unauthorized"}, 401)
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json({"ok": False, "message": "Invalid Content-Length"}, 400)
                return

            if length < 0 or length > MAX_BODY_BYTES:
                self._send_json({"ok": False, "message": "Request body too large"}, 413)
                return

            raw_body = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""

            if path == "/api/stop":
                manager.stop()
                self._send_json({"ok": True})
                return

            raw_text = _parse_start_payload(raw_body, self.headers.get("Content-Type", ""))
            ok, msg = manager.start(raw_text)
            self._send_json({"ok": ok, "message": msg}, 200 if ok else 400)

    return RelayHandler


def create_server(manager: RelayManager) -> ThreadingHTTPServer:
    handler = make_handler(manager)
    return ThreadingHTTPServer((manager.settings.host, manager.settings.port), handler)