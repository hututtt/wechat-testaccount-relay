#!/usr/bin/env python3
"""WeChat test-account relay for Muse guest entry.

Receives Official Account callbacks, queues inbound messages for Muse to
poll, and sends replies via the customer-service message API using
stable_token (isolated from the normal access_token, so existing Qinglong
template pushes keep working).

Stdlib only. Config via environment:
  WX_APPID, WX_SECRET, WX_TOKEN   test-account credentials + callback token
  RELAY_TOKEN                     bearer token Muse uses to poll/reply
  PORT                            listen port (default 8787)
  DATA_DIR                        queue/state directory (default ./data)
"""
import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

APPID = os.environ.get("WX_APPID", "")
SECRET = os.environ.get("WX_SECRET", "")
WX_TOKEN = os.environ.get("WX_TOKEN", "")
RELAY_TOKEN = os.environ.get("RELAY_TOKEN", "")
PORT = int(os.environ.get("PORT", "8787"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
QUEUE_FILE = DATA_DIR / "queue.json"
STATE_FILE = DATA_DIR / "state.json"
SEEN_FILE = DATA_DIR / "seen.json"      # dedup across polls (WeChat retries)
SENT_FILE = DATA_DIR / "sent_keys.json"  # reply idempotency keys
MAX_TEXT_BYTES = 2000  # customer-service text limit is 2048 bytes UTF-8
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 10 * 1024 * 1024
# Feature list shown when a guest sends 功能/help. Each deployment should
# set FEATURE_TEXT in .env to its own list (backslash-n = line break);
# the default below is only an example.
FEATURE_TEXT = os.environ.get("FEATURE_TEXT", "").replace(chr(92) + "n", chr(10)) or """我能做的事都在这里啦：
1. 聊天问答
2. 画图
（部署者请在 .env 里设置 FEATURE_TEXT，列出你自己的功能）"""
FEATURE_TRIGGERS = {"功能", "你能做什么", "你有什么功能", "help", "菜单"}


lock = threading.Lock()
_token_cache = {"value": "", "expires_at": 0}


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    tmp.replace(path)


def check_signature(params):
    sig = params.get("signature", [""])[0]
    ts = params.get("timestamp", [""])[0]
    nonce = params.get("nonce", [""])[0]
    if not (sig and ts and nonce and WX_TOKEN):
        return False
    digest = hashlib.sha1("".join(sorted([WX_TOKEN, ts, nonce])).encode()).hexdigest()
    return hmac.compare_digest(digest, sig)


def stable_token():
    now = time.time()
    if _token_cache["value"] and now < _token_cache["expires_at"] - 300:
        return _token_cache["value"]
    body = json.dumps({
        "grant_type": "client_credential",
        "appid": APPID,
        "secret": SECRET,
        "force_refresh": False,
    }).encode()
    req = urllib.request.Request(
        "https://api.weixin.qq.com/cgi-bin/stable_token",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read())
    if "access_token" not in data:
        raise RuntimeError(f"stable_token failed: {data}")
    _token_cache["value"] = data["access_token"]
    _token_cache["expires_at"] = now + int(data.get("expires_in", 7200))
    return _token_cache["value"]


def send_customer_text(openid, content):
    token = stable_token()
    body = json.dumps({
        "touser": openid,
        "msgtype": "text",
        "text": {"content": content},
    }, ensure_ascii=False).encode()
    req = urllib.request.Request(
        f"https://api.weixin.qq.com/cgi-bin/message/custom/send?access_token={token}",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def upload_temp_image(image_bytes, filename="image.jpg"):
    """Upload a temporary image material, return media_id."""
    token = stable_token()
    boundary = "----wxrelay" + hashlib.md5(image_bytes[:1024]).hexdigest()
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "jpg"
    ctype = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
             "gif": "image/gif"}.get(ext, "image/jpeg")
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="media"; filename="{filename}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode() + image_bytes + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"https://api.weixin.qq.com/cgi-bin/media/upload?access_token={token}&type=image",
        data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())
    if "media_id" not in data:
        raise RuntimeError(f"media upload failed: {data}")
    return data["media_id"]


def send_customer_image(openid, image_bytes, filename="image.jpg"):
    media_id = upload_temp_image(image_bytes, filename)
    token = stable_token()
    body = json.dumps({
        "touser": openid,
        "msgtype": "image",
        "image": {"media_id": media_id},
    }).encode()
    req = urllib.request.Request(
        f"https://api.weixin.qq.com/cgi-bin/message/custom/send?access_token={token}",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def wx_get(path):
    token = stable_token()
    sep = "&" if "?" in path else "?"
    req = urllib.request.Request(
        f"https://api.weixin.qq.com{path}{sep}access_token={token}")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def download_media(media_id):
    """Fetch temporary media (e.g. a guest voice message) from WeChat."""
    token = stable_token()
    req = urllib.request.Request(
        f"https://api.weixin.qq.com/cgi-bin/media/get?access_token={token}"
        f"&media_id={media_id}")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
        ctype = resp.headers.get("Content-Type", "application/octet-stream")
    if "json" in ctype:
        raise RuntimeError(f"media/get failed: {data[:200]!r}")
    return data, ctype


def wx_post(path, payload):
    token = stable_token()
    sep = "&" if "?" in path else "?"
    body = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(
        f"https://api.weixin.qq.com{path}{sep}access_token={token}",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def upload_temp_video(video_bytes, filename="video.mp4", title="", description=""):
    token = stable_token()
    boundary = "----wxrelay" + hashlib.md5(video_bytes[:1024]).hexdigest()
    meta = json.dumps({"title": title or "video",
                       "introduction": description}, ensure_ascii=False)
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="media"; filename="{filename}"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode() + video_bytes + (
        f"\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="description"\r\n\r\n'
        f"{meta}\r\n--{boundary}--\r\n"
    ).encode()
    req = urllib.request.Request(
        f"https://api.weixin.qq.com/cgi-bin/media/upload?access_token={token}&type=video",
        data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    if "media_id" not in data:
        raise RuntimeError(f"video upload failed: {data}")
    return data["media_id"]


def send_customer_video(openid, video_bytes, filename="video.mp4", title="", description=""):
    media_id = upload_temp_video(video_bytes, filename, title, description)
    token = stable_token()
    body = json.dumps({
        "touser": openid,
        "msgtype": "video",
        "video": {"media_id": media_id, "title": title or "video",
                  "description": description},
    }, ensure_ascii=False).encode()
    req = urllib.request.Request(
        f"https://api.weixin.qq.com/cgi-bin/message/custom/send?access_token={token}",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def dedup_key(msg):
    if msg.get("msgid"):
        return f"msg:{msg['msgid']}"
    return f"evt:{msg['openid']}:{msg.get('event')}:{msg.get('create_time')}"


def enqueue(msg):
    with lock:
        seen = load_json(SEEN_FILE, [])
        key = dedup_key(msg)
        if key in seen:
            return False
        seen.append(key)
        save_json(SEEN_FILE, seen[-1000:])
        queue = load_json(QUEUE_FILE, [])
        msg = {**msg, "id": key}
        queue.append(msg)
        save_json(QUEUE_FILE, queue[-500:])
        state = load_json(STATE_FILE, {})
        if msg.get("event") == "unsubscribe":
            state.pop(msg["openid"], None)
        else:
            # each inbound interaction opens a fresh 48h/5-message window
            state[msg["openid"]] = {"window_start": time.time(), "sent": 0}
        save_json(STATE_FILE, state)
        return True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        return RELAY_TOKEN and hmac.compare_digest(
            self.headers.get("Authorization", ""), f"Bearer {RELAY_TOKEN}")

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        if parsed.path == "/wx":
            if check_signature(params):
                self._send(200, params.get("echostr", [""])[0], "text/plain")
            else:
                self._send(403, "bad signature", "text/plain")
        elif parsed.path == "/healthz":
            self._send(200, json.dumps({"ok": True}))
        elif parsed.path == "/api/userinfo":
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            openid = params.get("openid", [""])[0]
            if not openid:
                return self._send(400, json.dumps({"error": "openid required"}))
            try:
                info = wx_get(f"/cgi-bin/user/info?openid={openid}&lang=zh_CN")
                keep = {k: info.get(k) for k in
                        ("openid", "nickname", "headimgurl", "subscribe", "subscribe_time")}
                self._send(200, json.dumps(keep, ensure_ascii=False))
            except Exception as exc:
                self._send(502, json.dumps({"error": str(exc)}))
        elif parsed.path == "/api/media":
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            media_id = params.get("media_id", [""])[0]
            if not media_id:
                return self._send(400, json.dumps({"error": "media_id required"}))
            try:
                data, ctype = download_media(media_id)
                self._send(200, json.dumps({
                    "content_type": ctype,
                    "data_base64": base64.b64encode(data).decode(),
                }))
            except Exception as exc:
                self._send(502, json.dumps({"error": str(exc)}))
        elif parsed.path == "/api/templates":
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            try:
                result = wx_get("/cgi-bin/template/get_all_private_template")
                self._send(200, json.dumps(result, ensure_ascii=False))
            except Exception as exc:
                self._send(502, json.dumps({"error": str(exc)}))
        elif parsed.path == "/api/pending":
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            # Do NOT clear here: the poller acks via /api/ack after it has
            # replied, so a crashed worker redelivers instead of losing mail.
            with lock:
                queue = load_json(QUEUE_FILE, [])
            self._send(200, json.dumps({"messages": queue}, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        if parsed.path == "/wx":
            if not check_signature(params):
                return self._send(403, "bad signature", "text/plain")
            try:
                root = ET.fromstring(raw)
                get = lambda tag: (root.findtext(tag) or "").strip()
                msg = {
                    "openid": get("FromUserName"),
                    "msgtype": get("MsgType"),
                    "event": get("Event"),
                    "content": get("Content"),
                    "pic_url": get("PicUrl"),
                    "recognition": get("Recognition"),
                    "media_id": get("MediaId"),
                    "format": get("Format"),
                    "location_x": get("Location_X"),
                    "location_y": get("Location_Y"),
                    "label": get("Label"),
                    "event_key": get("EventKey"),
                    "msgid": get("MsgId"),
                    "create_time": get("CreateTime"),
                    "received_at": int(time.time()),
                }
                if msg["openid"] and (msg["content"] or msg["recognition"] or msg["msgtype"] in ("image", "event", "voice", "location")):
                    if (msg["msgtype"] == "text"
                            and msg["content"].strip().lower() in FEATURE_TRIGGERS):
                        # hard-coded feature list: reply directly, no worker
                        if enqueue(msg):
                            with lock:
                                queue = [m for m in load_json(QUEUE_FILE, [])
                                         if m.get("id") != dedup_key(msg)]
                                save_json(QUEUE_FILE, queue)
                                state = load_json(STATE_FILE, {})
                                rec = state.get(msg["openid"],
                                                {"window_start": time.time(), "sent": 0})
                                rec["sent"] = rec.get("sent", 0) + 1
                                state[msg["openid"]] = rec
                                save_json(STATE_FILE, state)
                            try:
                                send_customer_text(msg["openid"], FEATURE_TEXT)
                            except Exception:
                                pass
                    else:
                        enqueue(msg)
            except Exception:
                pass
            # passive-reply "success" immediately; real reply goes via API
            self._send(200, "success", "text/plain")
        elif parsed.path == "/api/menu":
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            try:
                menu = json.loads(raw)
            except Exception:
                return self._send(400, json.dumps({"error": "bad payload"}))
            try:
                result = wx_post("/cgi-bin/menu/create", menu)
                self._send(200, json.dumps(result, ensure_ascii=False))
            except Exception as exc:
                self._send(502, json.dumps({"error": str(exc)}))
        elif parsed.path == "/api/template":
            # Template messages are not bound by the 48h/5 customer-service
            # window; they can reach any follower anytime.
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            try:
                payload = json.loads(raw)
                body = {"touser": payload["openid"],
                        "template_id": payload["template_id"],
                        "data": payload["data"]}
                if payload.get("url"):
                    body["url"] = payload["url"]
            except Exception:
                return self._send(400, json.dumps({"error": "bad payload"}))
            try:
                result = wx_post("/cgi-bin/message/template/send", body)
                self._send(200, json.dumps(result, ensure_ascii=False))
            except Exception as exc:
                self._send(502, json.dumps({"error": str(exc)}))
        elif parsed.path == "/api/ack":
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            try:
                ids = set(json.loads(raw)["ids"])
            except Exception:
                return self._send(400, json.dumps({"error": "bad payload"}))
            with lock:
                queue = [m for m in load_json(QUEUE_FILE, [])
                         if m.get("id") not in ids]
                save_json(QUEUE_FILE, queue)
            self._send(200, json.dumps({"ok": True, "remaining": len(queue)}))
        elif parsed.path in ("/api/reply", "/api/reply-image", "/api/reply-video"):
            if not self._authed():
                return self._send(401, json.dumps({"error": "unauthorized"}))
            try:
                payload = json.loads(raw)
                openid = payload["openid"]
                idem_key = payload.get("idempotency_key", "")
                image_bytes = video_bytes = None
                filename = payload.get("filename", "")
                title = payload.get("title", "")
                description = payload.get("description", "")
                if parsed.path == "/api/reply-image":
                    image_bytes = base64.b64decode(payload["image_base64"])
                    filename = filename or "image.jpg"
                    content = None
                elif parsed.path == "/api/reply-video":
                    video_bytes = base64.b64decode(payload["video_base64"])
                    filename = filename or "video.mp4"
                    content = None
                else:
                    content = payload["content"]
            except Exception:
                return self._send(400, json.dumps({"error": "bad payload"}))
            if content is not None and len(content.encode()) > MAX_TEXT_BYTES:
                return self._send(413, json.dumps(
                    {"error": "content too long; split into <=2000-byte chunks"}))
            if image_bytes is not None and len(image_bytes) > MAX_IMAGE_BYTES:
                return self._send(413, json.dumps({"error": "image too large"}))
            if video_bytes is not None and len(video_bytes) > MAX_VIDEO_BYTES:
                return self._send(413, json.dumps({"error": "video too large"}))
            with lock:
                if idem_key and idem_key in load_json(SENT_FILE, []):
                    return self._send(200, json.dumps(
                        {"errcode": 0, "duplicate": True}))
                state = load_json(STATE_FILE, {})
                rec = state.get(openid, {"window_start": 0, "sent": 0})
                if time.time() - rec["window_start"] > 48 * 3600:
                    return self._send(409, json.dumps({"error": "48h window expired"}))
                if rec["sent"] >= 5:
                    return self._send(409, json.dumps({"error": "5-message quota used"}))
                rec["sent"] += 1  # reserve; rolled back if the send fails
                state[openid] = rec
                save_json(STATE_FILE, state)
            try:
                if video_bytes is not None:
                    result = send_customer_video(openid, video_bytes, filename,
                                                 title, description)
                elif image_bytes is not None:
                    result = send_customer_image(openid, image_bytes, filename)
                else:
                    result = send_customer_text(openid, content)
                if result.get("errcode", 0) != 0:
                    raise RuntimeError(f"wechat errcode: {result}")
            except Exception as exc:
                with lock:  # failed send must not burn the 5-message quota
                    state = load_json(STATE_FILE, {})
                    if openid in state and state[openid]["sent"] > 0:
                        state[openid]["sent"] -= 1
                        save_json(STATE_FILE, state)
                return self._send(502, json.dumps({"error": str(exc)}))
            if idem_key:
                with lock:
                    sent = load_json(SENT_FILE, [])
                    sent.append(idem_key)
                    save_json(SENT_FILE, sent[-1000:])
            self._send(200, json.dumps(result, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"error": "not found"}))


if __name__ == "__main__":
    missing = [n for n, v in [("WX_APPID", APPID), ("WX_SECRET", SECRET),
                              ("WX_TOKEN", WX_TOKEN), ("RELAY_TOKEN", RELAY_TOKEN)] if not v]
    if missing:
        raise SystemExit(f"missing env: {', '.join(missing)}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
