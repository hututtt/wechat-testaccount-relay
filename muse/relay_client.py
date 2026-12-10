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
  relay_client.py ack <id> [id...]
"""
import base64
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
    elif cmd == "ack":
        print(json.dumps(call("/api/ack", {"ids": sys.argv[2:]}), ensure_ascii=False))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
