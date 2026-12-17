"""测试辅助：读 fixtures、假 HTTP。"""
import json
import os

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


class Resp:
    def __init__(self, payload=None, status_code=200, content=b""):
        self._p, self.status_code, self.content = payload, status_code, content
        self.text = json.dumps(payload, ensure_ascii=False) if payload is not None else ""

    def json(self):
        return self._p


class FakeHttp:
    """按方法名返回预置响应；记录每个请求（用来断言“没有重复提交付费任务”）。"""

    def __init__(self, routes, files=None):
        self.routes = {k: list(v) if isinstance(v, list) else [v] for k, v in routes.items()}
        self.files = files or {}
        self.calls = []

    def post(self, url, data=None, headers=None, timeout=None, params=None, json=None):
        name = url.rstrip("/").split("/")[-1]
        body = None
        if data is not None:
            import json as _j
            body = _j.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        self.calls.append(dict(method=name, url=url, body=body, headers=headers or {}, params=params or {}))
        q = self.routes.get(name)
        if not q:
            raise AssertionError(f"未预置响应：{name}")
        r = q.pop(0) if len(q) > 1 else q[0]
        return r if isinstance(r, Resp) else Resp(r)

    def get(self, url, timeout=None):
        self.calls.append(dict(method="GET", url=url))
        return Resp(None, 200, self.files[url])

    def count(self, name):
        return sum(1 for c in self.calls if c["method"] == name)
