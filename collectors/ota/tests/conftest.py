import contextlib
import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)


@pytest.fixture
def store(tmp_path, monkeypatch):
    import store as S
    monkeypatch.setattr(S, "EXT_DIR", str(tmp_path / "ext"))
    return S.Store(str(tmp_path / "collect.db"))


@pytest.fixture
def no_browser(monkeypatch):
    """BaseCrawler.run 不启动真实浏览器。"""
    import base

    class Ctx:
        pages = []
        def new_page(self): return object()

    @contextlib.contextmanager
    def fake(*a, **k):
        yield Ctx()
    monkeypatch.setattr(base, "open_context", fake)
    return Ctx
