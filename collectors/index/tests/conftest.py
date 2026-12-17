import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def idx(tmp_path, monkeypatch):
    """临时库 + 临时 data 目录 + 临时导出路径；不碰 sentinel/data，不读本机私密配置。"""
    import idx_common as C
    from index_store import IndexStore
    monkeypatch.setattr(C, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(C, "EXPORT_CSV", str(tmp_path / "index_daily.csv"))
    monkeypatch.setenv("CRUISE_INDEX_CONFIG", str(tmp_path / "none.json"))
    monkeypatch.setenv("CRUISE_API_CONFIG", str(tmp_path / "none_api.json"))
    monkeypatch.delenv("TIKHUB_API_TOKEN", raising=False)
    monkeypatch.delenv("BAIDU_INDEX_USERNAME", raising=False)
    monkeypatch.delenv("BAIDU_INDEX_ACCESS_TOKEN", raising=False)
    s = IndexStore(str(tmp_path / "collect.db"))
    yield s
    s.close()
