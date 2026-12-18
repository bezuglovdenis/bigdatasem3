import pandas as pd

from modules.dq_utils import conclusions, diff_runs, fmt_value, history_matrix, kpis, layer_status_table, pass_rate


def _df(rows):
    return pd.DataFrame(rows, columns=["check_code", "layer", "check_name", "status", "actual_value"])


def test_pass_rate_not_100_without_results():
    assert pass_rate(0, 0) is None
    assert pass_rate(3, 1) == 75.0
    assert pass_rate(0, 4) == 0.0


def test_kpis_all_not_executed():
    k = kpis(_df([("A", "ODS", "a", "not_executed", None), ("B", "DM", "b", "not_executed", None)]))
    assert k["total"] == 2 and k["determined"] == 0 and k["pass_rate"] is None


def test_kpis_empty():
    k = kpis(pd.DataFrame(columns=["status"]))
    assert k["total"] == 0 and k["pass_rate"] is None


def test_diff_and_conclusions():
    before = _df([("A", "ODS", "a", "failed", 3), ("B", "DM", "b", "passed", 0), ("C", "DDS", "c", "passed", 0)])
    after = _df([("A", "ODS", "a", "passed", 0), ("B", "DM", "b", "passed", 0), ("C", "DDS", "c", "failed", 2)])
    d = diff_runs(before, after).set_index("check_code")["изменение"]
    assert d["A"] == "улучшилось" and d["B"] == "без изменений" and d["C"] == "ухудшилось"
    text = " ".join(conclusions(after, {"run_id": 2}, before, {"run_id": 1}))
    assert "DDS" in text and "улучшилось проверок — 1" in text


def test_layer_table_and_matrix_and_fmt():
    t = layer_status_table(_df([("A", "ODS", "a", "failed", 1), ("B", "DM", "b", "passed", 0)]))
    assert list(t.index) == ["ODS", "DM"] and t.loc["ODS", "failed"] == 1 and t.loc["DM", "passed"] == 1
    h = pd.DataFrame({"run_id": [1, 2], "check_name": ["a", "a"], "status": ["failed", "passed"]})
    m = history_matrix(h)
    assert m.loc["a", 1] == 0.0 and m.loc["a", 2] == 1.0
    assert fmt_value(None) == "—" and fmt_value(1234567) == "1 234 567" and fmt_value(0.5) == "0.500"
