#!/usr/bin/env python3
"""Client for the WeChat test-account relay, for use inside Muse.

Set WX_RELAY_BASE to your relay origin, e.g. https://wx.example.com
The RELAY_TOKEN must be registered as a Muse custom connector named
custom.wx-relay (api_key, bearer_header, host = your relay domain).
See README.md for the setup walkthrough.

Usage:
  relay_client.py pending
  relay_client.py reply <openid> <idempotency_key>   (content on stdin)
  relay_client.py reply-image <openid> <idempotency_key> <image_file>
  relay_client.py userinfo <openid>
  relay_client.py menu   (create default custom menu)
  relay_client.py reply-video <openid> <idempotency_key> <video_file> [title]
  relay_client.py history <openid>        (recent guest conversation)
  relay_client.py log <openid> <role>     (append turn, content on stdin)
  relay_client.py ack <id> [id...]
  relay_client.py download-media <media_id> <outfile>
"""
import base64
import hashlib
import time
import json
import os
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_json_response

BASE = os.environ.get("WX_RELAY_BASE", "https://wx.example.com").rstrip("/")
HOST = urllib.parse.urlparse(BASE).hostname


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")


def call(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"User-Agent": "wx-relay-client/1.0"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers)
    add_surrogate_to_request(req, "custom.wx-relay", allowed_hosts=[HOST])
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
        return read_json_response(resp)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "pending":
        print(json.dumps(call("/api/pending"), ensure_ascii=False))
    elif cmd == "reply":
        openid, key = sys.argv[2], sys.argv[3]
        content = sys.stdin.read()
        print(json.dumps(call("/api/reply", {
            "openid": openid, "content": content, "idempotency_key": key,
        }), ensure_ascii=False))
    elif cmd == "reply-image":
        openid, key, path = sys.argv[2], sys.argv[3], sys.argv[4]
        with open(path, "rb") as f:
            encoded = base64.b64encode(f.read()).decode()
        print(json.dumps(call("/api/reply-image", {
            "openid": openid, "image_base64": encoded,
            "filename": path.rsplit("/", 1)[-1], "idempotency_key": key,
        }), ensure_ascii=False))
    elif cmd == "userinfo":
        print(json.dumps(call(f"/api/userinfo?openid={sys.argv[2]}"), ensure_ascii=False))
    elif cmd == "menu":
        menu = {"button": [
            {"name": "画图", "type": "click", "key": "DRAW"},
            {"name": "查天气", "type": "click", "key": "WEATHER"},
            {"name": "小游戏", "sub_button": [
                {"name": "讲个笑话", "type": "click", "key": "JOKE"},
                {"name": "今日运势", "type": "click", "key": "FORTUNE"},
                {"name": "使用帮助", "type": "click", "key": "HELP"},
            ]},
        ]}
        print(json.dumps(call("/api/menu", menu), ensure_ascii=False))
    elif cmd == "reply-video":
        openid, key, path = sys.argv[2], sys.argv[3], sys.argv[4]
        title = sys.argv[5] if len(sys.argv) > 5 else ""
        with open(path, "rb") as f:
            encoded = base64.b64encode(f.read()).decode()
        print(json.dumps(call("/api/reply-video", {
            "openid": openid, "video_base64": encoded,
            "filename": path.rsplit("/", 1)[-1], "title": title,
            "idempotency_key": key,
        }), ensure_ascii=False))
    elif cmd in ("history", "log"):
        hist_dir = os.path.expanduser(
            "~/workspace/custom-connectors/custom.wx-relay/guest-history")
        os.makedirs(hist_dir, exist_ok=True)
        fname = hashlib.sha256(sys.argv[2].encode()).hexdigest()[:24] + ".jsonl"
        path = os.path.join(hist_dir, fname)
        if cmd == "history":
            turns = []
            if os.path.exists(path):
                with open(path) as f:
                    turns = [json.loads(line) for line in f if line.strip()]
            print(json.dumps({"turns": turns[-20:]}, ensure_ascii=False))
        else:
            turn = {"ts": int(time.time()), "role": sys.argv[3],
                    "content": sys.stdin.read()[:4000]}
            with open(path, "a") as f:
                f.write(json.dumps(turn, ensure_ascii=False) + "\n")
            print(json.dumps({"ok": True}))
    elif cmd == "download-media":
        media_id, out = sys.argv[2], sys.argv[3]
        res = call(f"/api/media?media_id={media_id}")
        with open(out, "wb") as f:
            f.write(base64.b64decode(res["data_base64"]))
        print(json.dumps({"ok": True, "content_type": res.get("content_type"),
                          "bytes": len(res["data_base64"]) * 3 // 4}))
    elif cmd == "templates":
        print(json.dumps(call("/api/templates"), ensure_ascii=False))
    elif cmd == "template":
        # template <openid> <template_id>  (JSON data object on stdin)
        data = json.loads(sys.stdin.read())
        print(json.dumps(call("/api/template", {
            "openid": sys.argv[2], "template_id": sys.argv[3], "data": data,
        }), ensure_ascii=False))
    elif cmd == "ack":
        print(json.dumps(call("/api/ack", {"ids": sys.argv[2:]}), ensure_ascii=False))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
