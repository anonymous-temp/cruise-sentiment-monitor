import os
import sys

import pytest

TESTS = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(TESTS)
sys.path.insert(0, PKG)
sys.path.insert(0, TESTS)



from th_testlib import FakeHTTP, default_routes   # noqa: E402,F401


@pytest.fixture
def env(tmp_path, monkeypatch):
    """隔离：临时 collect.db / ext 目录 / 账号表，不读本机令牌。"""
    monkeypatch.setenv("CRUISE_COLLECT_DB", str(tmp_path / "collect.db"))
    monkeypatch.setenv("CRUISE_EXT_DIR", str(tmp_path / "ext"))
    monkeypatch.setenv("CRUISE_TIKHUB_ACCOUNTS", str(tmp_path / "accounts.yaml"))
    monkeypatch.setenv("CRUISE_API_CONFIG", str(tmp_path / "none.json"))
    monkeypatch.delenv("TIKHUB_API_TOKEN", raising=False)
    return tmp_path


@pytest.fixture
def http():
    return FakeHTTP(default_routes())


@pytest.fixture
def make_runner(env, http):
    import th_client
    import th_collect
    from th_store import SocialStore

    stores = []

    def _make(run_cap=5.0, daily_cap=50.0, routes=None, accounts=None, prices=None):
        h = FakeHTTP(routes) if routes is not None else http
        s = SocialStore(str(env / "collect.db"))
        stores.append(s)
        c = th_client.Client("TEST-TOKEN", store=s, run_cap_usd=run_cap, daily_cap_usd=daily_cap, http=h, sleep=lambda x: None,
                             log=lambda m: None, prices=prices if prices is not None else th_client.load_prices())
        r = th_collect.Runner(c, s, log=lambda m: None, accounts=accounts if accounts is not None else [])
        return r, h, s
    yield _make
    for s in stores:
        s.close()
