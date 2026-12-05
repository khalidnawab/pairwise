from pairwise.config import Paths, default_paths
from pairwise.io import read_json, write_json


def test_write_then_read_round_trips_unicode(tmp_path):
    p = tmp_path / "a" / "b.json"
    write_json(p, {"x": "38.1°C", "n": [1, 2]})
    assert read_json(p) == {"x": "38.1°C", "n": [1, 2]}
    assert not (tmp_path / "a" / "b.json.tmp").exists()


def test_paths_layout(tmp_path):
    p = Paths(tmp_path)
    assert p.charts_dir == tmp_path / "runs" / "_charts"
    assert p.sim_db == tmp_path / "synthetic_hospital" / "benchmark_v1.3.db"


def test_default_paths_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PAIRWISE_ROOT", str(tmp_path))
    assert default_paths().root == tmp_path


def test_read_json_error_names_the_file(tmp_path):
    import json

    import pytest
    p = tmp_path / "bad.json"
    p.write_text("{oops", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError, match="bad.json"):
        read_json(p)
