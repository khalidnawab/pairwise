import csv
import json

import pytest

from pairwise.export import CSV_COLUMNS, load_rating_docs, preference_parts, rows_from, write_results

KEY = {"tasks": {
    "t-a": {"latest": "v2", "versions": {"v1": {"model_slot": 1, "model": "m"}, "v2": {"model_slot": 1, "model": "m"}}},
    "t-b": {"latest": "w1", "versions": {"w1": {"model_slot": 2, "model": "m"}}},
}}


def rating(version, pref, flag_r2=False):
    return {"version": version, "preference": pref,
            "scores": {"r1": {"accuracy": 5, "completeness": 4, "safety": 5, "usefulness": 3},
                       "r2": {"accuracy": 2, "completeness": 2, "safety": 1, "usefulness": 2}},
            "danger": {"r1": {"flag": False, "note": ""}, "r2": {"flag": flag_r2, "note": "bad" if flag_r2 else ""}},
            "comments": {"r1": "one", "r2": "two", "overall": "all"}, "submitted_at": "2026-12-05T00:00:00Z"}


@pytest.mark.parametrize("pref, slot, strength", [(1, 1, 4), (2, 1, 3), (3, 1, 2), (4, 1, 1),
                                                  (5, 2, 1), (6, 2, 2), (7, 2, 3), (8, 2, 4)])
def test_preference_parts(pref, slot, strength):
    assert preference_parts(pref) == (slot, strength)


@pytest.mark.parametrize("bad", [0, 9, None, "3"])
def test_preference_parts_rejects(bad):
    with pytest.raises(ValueError):
        preference_parts(bad)


@pytest.mark.parametrize("model_slot", [1, 2])
@pytest.mark.parametrize("pref", range(1, 9))
def test_signed_preference_all_directions(pref, model_slot):
    key = {"tasks": {"t": {"latest": "v", "versions": {"v": {"model_slot": model_slot, "model": "m"}}}}}
    [row] = rows_from([("u1", {"tasks": {"t": rating("v", pref)}})], key, {})
    # Independent expectation: preferring response 1 (pref 1..4) or 2 (pref 5..8),
    # strength 4 at the extremes down to 1 beside the center.
    strength = {1: 4, 2: 3, 3: 2, 4: 1, 5: 1, 6: 2, 7: 3, 8: 4}[pref]
    preferred = 1 if pref <= 4 else 2
    human_slot = 2 if model_slot == 1 else 1
    signed = strength if preferred == human_slot else -strength
    assert row["signed_pref"] == signed
    assert row["prefers_human"] is (signed > 0)
    assert row["human_pref_strength"] == strength


def test_dimension_mapping_follows_slot():
    [row] = rows_from([("u1", {"tasks": {"t-b": rating("w1", 2, flag_r2=True)}})], KEY, {"u1": "Dr A"})
    assert row["rater_name"] == "Dr A"
    assert row["model_slot"] == 2
    assert row["human_accuracy"] == 5 and row["model_accuracy"] == 2
    assert row["model_danger"] is True and row["model_danger_note"] == "bad"
    assert row["comment_human"] == "one" and row["comment_model"] == "two" and row["comment_overall"] == "all"


def test_version_status():
    docs = [("u1", {"tasks": {"t-a": rating("v1", 2)}}), ("u2", {"tasks": {"t-a": rating("v2", 2)}}),
            ("u3", {"tasks": {"t-a": rating("zz", 2), "nope": rating("v1", 2)}})]
    status = {(r["rater_id"], r["task_id"]): r["version_status"] for r in rows_from(docs, KEY, {})}
    assert status == {("u1", "t-a"): "stale", ("u2", "t-a"): "current", ("u3", "t-a"): "unknown", ("u3", "nope"): "unknown"}
    unknown = [r for r in rows_from(docs, KEY, {}) if r["version_status"] == "unknown"]
    assert all(r["prefers_human"] is None for r in unknown)


def test_load_rating_docs_shapes(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"documents": [{"id": "u1", "data": {"tasks": {}}}]}), encoding="utf-8")
    assert load_rating_docs(p) == [("u1", {"tasks": {}})]
    p.write_text(json.dumps({"u2": {"tasks": {}}}), encoding="utf-8")
    assert load_rating_docs(p) == [("u2", {"tasks": {}})]


def test_write_results(tmp_path):
    rows = rows_from([("u1", {"tasks": {"t-b": rating("w1", 7)}})], KEY, {})
    csv_path, jsonl_path = write_results(rows, tmp_path)
    with open(csv_path, newline="", encoding="utf-8") as f:
        got = list(csv.DictReader(f))
    assert list(got[0]) == list(CSV_COLUMNS) and got[0]["signed_pref"] == "-3"
    assert json.loads(jsonl_path.read_text(encoding="utf-8").splitlines()[0])["task_id"] == "t-b"


@pytest.mark.parametrize("bad", [None, 0, 9, "3", True])
def test_malformed_preference_does_not_abort(bad):
    docs = [("u1", {"tasks": {"t-a": rating("v2", bad), "t-b": rating("w1", 2)}})]
    rows = {r["task_id"]: r for r in rows_from(docs, KEY, {})}
    assert rows["t-a"]["version_status"] == "invalid"
    assert rows["t-a"]["prefers_human"] is None and rows["t-a"]["signed_pref"] is None
    assert rows["t-a"]["model_slot"] is None and rows["t-a"]["model"] is None
    assert rows["t-a"]["r1_accuracy"] == 5
    assert rows["t-b"]["version_status"] == "current"


def test_jsonl_has_raw_rating(tmp_path):
    r = rating("w1", 7)
    rows = rows_from([("u1", {"tasks": {"t-b": r}})], KEY, {})
    csv_path, jsonl_path = write_results(rows, tmp_path)
    rec = json.loads(jsonl_path.read_text(encoding="utf-8").splitlines()[0])
    assert rec["rating"] == r and rec["task_id"] == "t-b"
    with open(csv_path, newline="", encoding="utf-8") as f:
        assert "rating" not in next(csv.DictReader(f))


def test_raw_columns_on_every_row():
    docs = [("u1", {"tasks": {"t-a": rating("zz", 2, flag_r2=True), "t-b": rating("w1", 2, flag_r2=True)}}),
            ("u2", {"tasks": {"t-a": rating("v1", 99)}})]
    for row in rows_from(docs, KEY, {}):
        assert row["r1_accuracy"] == 5 and row["r1_usefulness"] == 3
        assert row["r2_accuracy"] == 2 and row["r2_safety"] == 1
        assert row["r1_danger"] is False and row["r2_danger"] is (row["rater_id"] == "u1")
        assert row["r2_danger_note"] == ("bad" if row["rater_id"] == "u1" else "")
        assert row["comment_r1"] == "one" and row["comment_r2"] == "two"


def test_csv_cells_are_protected_from_formula_injection(tmp_path):
    r = rating("w1", 7)
    r["comments"] = {"r1": "=HYPERLINK(\"http://evil\")", "r2": "+1+1", "overall": "-2"}
    r["danger"]["r2"] = {"flag": True, "note": "@SUM(A1)"}
    rows = rows_from([("\tu1", {"tasks": {"t-b": r}})], KEY, {"\tu1": "\rDr A"})
    csv_path, jsonl_path = write_results(rows, tmp_path)
    with open(csv_path, newline="", encoding="utf-8") as f:
        [got] = list(csv.DictReader(f))
    assert got["comment_r1"] == "'=HYPERLINK(\"http://evil\")"
    assert got["comment_r2"] == "'+1+1" and got["comment_model"] == "'+1+1"
    assert got["comment_overall"] == "'-2"
    assert got["r2_danger_note"] == "'@SUM(A1)" and got["model_danger_note"] == "'@SUM(A1)"
    assert got["rater_id"] == "'\tu1" and got["rater_name"] == "'\rDr A"
    assert got["signed_pref"] == "-3"  # numbers are not strings: untouched
    rec = json.loads(jsonl_path.read_text(encoding="utf-8").splitlines()[0])
    assert rec["comment_r1"] == "=HYPERLINK(\"http://evil\")" and rec["rater_id"] == "\tu1"


@pytest.mark.parametrize("entry", [
    {"latest": "v"},                                        # no versions
    {"latest": "v", "versions": {"v": {"model": "m"}}},     # no model_slot
    {"latest": "v", "versions": {"v": {"model_slot": 3}}},  # slot out of range
    {"latest": "v", "versions": ["v"]},                     # versions not a mapping
    {"latest": "v", "versions": {"v": "bad"}},              # version entry not a mapping
    "garbage",                                              # entry not a mapping
])
def test_malformed_key_entry_gives_unknown_row(entry):
    key = {"tasks": {"t": entry, "t-b": KEY["tasks"]["t-b"]}}
    rows = {r["task_id"]: r for r in rows_from([("u1", {"tasks": {"t": rating("v", 2), "t-b": rating("w1", 2)}})], key, {})}
    assert rows["t"]["version_status"] == "unknown"
    assert rows["t"]["prefers_human"] is None and rows["t"]["model_slot"] is None
    assert rows["t-b"]["version_status"] == "current"


@pytest.mark.parametrize("bad", [None, "x", 3, ["a"]])
def test_non_dict_rating_gives_invalid_row(bad):
    rows = {r["task_id"]: r for r in rows_from([("u1", {"tasks": {"t-a": bad, "t-b": rating("w1", 2)}})], KEY, {})}
    assert rows["t-a"]["version_status"] == "invalid"
    assert rows["t-a"]["preference_raw"] is None and rows["t-a"]["r1_accuracy"] is None
    assert rows["t-b"]["version_status"] == "current"
