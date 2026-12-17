"""运维通知：登录二维码、登录失效、遇到验证、断采。发到“采集运维群”（与业务预警群分开）。

配置优先级：collectors/ota/config/ota.local.json 的 wecom_ops_webhook
          → sentinel/config/wecom.local.json 的 groups.ops（或旧字段 ops_webhook_url）
          → 都没有时写入 collectors/ota/outbox/（不发送）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os

from common import HERE, ROOT, local_config, now

OUTBOX = os.path.join(HERE, "outbox")


def _webhook() -> str:
    url = local_config().get("wecom_ops_webhook") or ""
    if not url:
        p = os.path.join(ROOT, "sentinel", "config", "wecom.local.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                w = json.load(f)
                url = (w.get("groups") or {}).get("ops") or w.get("ops_webhook_url") or ""
    return url


class Notifier:
    def __init__(self, dry_run: bool = False):
        self.url = "" if dry_run else _webhook()

    def _post(self, payload: dict) -> tuple[bool, str]:
        if not self.url:
            os.makedirs(OUTBOX, exist_ok=True)
            p = os.path.join(OUTBOX, f"{now():%Y%m%d_%H%M%S_%f}_{payload['msgtype']}.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            return False, f"未配置运维群机器人，已写入 {p}"
        import requests
        try:
            r = requests.post(self.url, json=payload, timeout=15)
            ok = r.status_code == 200 and r.json().get("errcode") == 0
            return ok, r.text[:200]
        except Exception as e:  # 网络异常不影响采集主流程
            return False, f"{type(e).__name__}: {e}"[:200]

    def text(self, msg: str, mention: list[str] | None = None) -> tuple[bool, str]:
        return self._post({"msgtype": "text", "text": {"content": msg[:2000], "mentioned_list": mention or []}})

    def markdown(self, md: str) -> tuple[bool, str]:
        return self._post({"msgtype": "markdown", "markdown": {"content": md[:4000]}})

    def image(self, png: bytes) -> tuple[bool, str]:
        """企业微信群机器人图片消息：base64 + md5，图片≤2MB。"""
        if self.url:
            return self._post({"msgtype": "image", "image": {"base64": base64.b64encode(png).decode(), "md5": hashlib.md5(png).hexdigest()}})
        os.makedirs(OUTBOX, exist_ok=True)
        p = os.path.join(OUTBOX, f"{now():%Y%m%d_%H%M%S_%f}_qr.png")
        with open(p, "wb") as f:
            f.write(png)
        return False, f"未配置运维群机器人，二维码已写入 {p}"
