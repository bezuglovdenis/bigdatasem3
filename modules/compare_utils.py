"""Чистые функции сравнения (без БД и Streamlit): расстояния между распределениями
и сопоставление витрин из двух СУБД. Покрыты тестами tests/test_compare_utils.py."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

KEYS = ["dt", "city_name", "genre_name"]
INT_COLS = ["listens_cnt", "unique_users", "unique_tracks", "evening_listens"]
FLOAT_COLS = ["avg_listen_hour", "listen_share"]


# ----------------------------------------------------------------- распределения
def align_distributions(a: pd.Series, b: pd.Series) -> pd.DataFrame:
    """a, b - счётчики по значениям признака. Возвращает доли обоих наборов на общем списке значений."""
    idx = a.index.union(b.index)
    out = pd.DataFrame({"a_cnt": a.reindex(idx).fillna(0), "b_cnt": b.reindex(idx).fillna(0)})
    out["a_share"] = out["a_cnt"] / max(out["a_cnt"].sum(), 1)
    out["b_share"] = out["b_cnt"] / max(out["b_cnt"].sum(), 1)
    return out


def tvd(a: pd.Series, b: pd.Series) -> float:
    """Total variation distance: 0 - распределения совпадают, 1 - не пересекаются."""
    d = align_distributions(a, b)
    return float(0.5 * (d["a_share"] - d["b_share"]).abs().sum())


def js_distance(a: pd.Series, b: pd.Series) -> float:
    """Расстояние Йенсена-Шеннона (основание 2): 0..1."""
    d = align_distributions(a, b)
    p, q = d["a_share"].to_numpy(), d["b_share"].to_numpy()
    m = (p + q) / 2

    def kl(x, y):
        mask = x > 0
        return float(np.sum(x[mask] * np.log2(x[mask] / y[mask])))

    return math.sqrt(max((kl(p, m) + kl(q, m)) / 2, 0.0))


# ----------------------------------------------------------------- витрины
def _norm_scalar(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if hasattr(v, "isoformat"):
        return str(pd.Timestamp(v).date())
    try:
        return float(v)
    except (TypeError, ValueError):
        return str(v)


def compare_metrics(spec: list[tuple], src: dict, tgt: dict, tol: float = 1e-6) -> pd.DataFrame:
    """spec: (ключ, название, способ расчёта, тип 'int'|'float'|'text'); src/tgt: {ключ: значение}.
    Для 'float' расхождение считается допустимым, если |diff| <= tol * max(1, |value|)."""
    rows = []
    for key, title, how, kind in spec:
        a, b = _norm_scalar(src.get(key)), _norm_scalar(tgt.get(key))
        if kind == "text" or a is None or b is None:
            diff, ok = (None, a == b)
        else:
            diff = b - a
            ok = (diff == 0) if kind == "int" else abs(diff) <= tol * max(1.0, abs(a))
        rows.append({"Проверяемый показатель": title, "Способ расчёта": how,
                     "Исходная СУБД (PostgreSQL)": a, "Целевая СУБД (DuckDB)": b,
                     "Расхождение": diff, "Результат проверки": "✅ совпадает" if ok else "❌ не совпадает"})
    return pd.DataFrame(rows)


def compare_frames(src: pd.DataFrame, tgt: pd.DataFrame, tol: float = 1e-6) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Построчное сопоставление витрин по ключу (dt, city_name, genre_name).
    Возвращает (сводка, таблица расхождений)."""
    s, t = src.copy(), tgt.copy()
    for d in (s, t):
        d["dt"] = pd.to_datetime(d["dt"]).dt.date.astype(str)
        for c in INT_COLS:
            d[c] = pd.to_numeric(d[c]).astype("int64")
        for c in FLOAT_COLS:
            d[c] = pd.to_numeric(d[c]).astype("float64")
    m = s.merge(t, on=KEYS, how="outer", suffixes=("_src", "_tgt"), indicator=True)
    only_src, only_tgt = m[m["_merge"] == "left_only"], m[m["_merge"] == "right_only"]
    both = m[m["_merge"] == "both"].copy()
    bad = pd.Series(False, index=both.index)
    for c in INT_COLS:
        bad |= both[f"{c}_src"] != both[f"{c}_tgt"]
    for c in FLOAT_COLS:
        bad |= (both[f"{c}_src"] - both[f"{c}_tgt"]).abs() > tol * both[f"{c}_src"].abs().clip(lower=1.0)
    summary = pd.DataFrame([
        ("Ключей в исходной витрине", len(s)),
        ("Ключей в целевой витрине", len(t)),
        ("Есть только в исходной", len(only_src)),
        ("Есть только в целевой", len(only_tgt)),
        ("Совпали по ключу, но значения различаются", int(bad.sum())),
    ], columns=["Показатель", "Значение"])
    diffs = pd.concat([only_src.assign(проблема="нет в целевой СУБД"),
                       only_tgt.assign(проблема="нет в исходной СУБД"),
                       both[bad].assign(проблема="значения различаются")], ignore_index=True)
    return summary, diffs.drop(columns="_merge", errors="ignore")
