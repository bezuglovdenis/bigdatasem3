import pandas as pd

from modules.compare_utils import compare_frames, compare_metrics, js_distance, tvd


def test_tvd_js_bounds():
    a = pd.Series({"x": 50, "y": 50})
    assert tvd(a, a) == 0 and js_distance(a, a) == 0
    b = pd.Series({"z": 10})
    assert tvd(a, b) == 1 and abs(js_distance(a, b) - 1) < 1e-9


def _mart():
    return pd.DataFrame({
        "dt": ["2026-04-06", "2026-04-06"], "city_name": ["Moscow", "Moscow"], "genre_name": ["pop", "rock"],
        "listens_cnt": [10, 30], "unique_users": [5, 9], "unique_tracks": [4, 7], "evening_listens": [3, 10],
        "avg_listen_hour": [14.123, 13.5], "listen_share": [0.25, 0.75]})


def test_compare_frames_equal_and_float_noise():
    a, b = _mart(), _mart()
    b["avg_listen_hour"] += 1e-9
    summary, diffs = compare_frames(a, b)
    assert diffs.empty and summary.iloc[4, 1] == 0


def test_compare_frames_detects_problems():
    a, b = _mart(), _mart().iloc[:1].copy()
    summary, diffs = compare_frames(a, b)
    assert len(diffs) == 1 and diffs.iloc[0]["проблема"] == "нет в целевой СУБД"
    b = _mart(); b.loc[0, "listens_cnt"] = 11
    _, diffs = compare_frames(a, b)
    assert diffs.iloc[0]["проблема"] == "значения различаются"


def test_compare_metrics():
    spec = [("n", "Строк", "count(*)", "int"), ("h", "Час", "avg(h)", "float")]
    r = compare_metrics(spec, {"n": 5, "h": 1.0}, {"n": 5, "h": 1.0000000001})
    assert all("✅" in x for x in r["Результат проверки"])
    r = compare_metrics(spec, {"n": 5, "h": 1.0}, {"n": 6, "h": 1.0})
    assert "❌" in r.iloc[0]["Результат проверки"]
