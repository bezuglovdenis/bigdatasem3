"""Чистые функции для страницы «Контроль качества данных» (без БД и Streamlit): показатели запуска,
доля пройденных проверок, сравнение запусков, матрица истории, формирование выводов. Покрыты тестами."""
from __future__ import annotations

import pandas as pd

LAYERS = ["SOURCE", "STAGING", "ODS", "DDS", "DM"]
STATUS_ORDER = ["passed", "failed", "not_executed"]
STATUS_LABELS = {"passed": "✅ пройдена", "failed": "❌ не пройдена", "not_executed": "⚠️ не выполнена"}
STATUS_COLORS = {"passed": "#2e7d32", "failed": "#c62828", "not_executed": "#f9a825"}
_RANK = {"failed": 0, "not_executed": 1, "passed": 2}   # чем больше, тем лучше


def pass_rate(passed: int, failed: int) -> float | None:
    """Доля пройденных проверок среди проверок с определённым результатом, %.
    Если определённых результатов нет - None (показатель НЕ должен выводиться как 100%)."""
    determined = passed + failed
    return None if determined == 0 else round(100.0 * passed / determined, 1)


def kpis(df: pd.DataFrame) -> dict:
    vc = df["status"].value_counts() if len(df) else pd.Series(dtype=int)
    p, f, n = int(vc.get("passed", 0)), int(vc.get("failed", 0)), int(vc.get("not_executed", 0))
    return {"total": p + f + n, "passed": p, "failed": f, "not_executed": n, "determined": p + f,
            "pass_rate": pass_rate(p, f)}


def fmt_value(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)) or v is pd.NA:
        return "—"
    f = float(v)
    return f"{int(f):,}".replace(",", " ") if f == int(f) else f"{f:,.3f}".replace(",", " ")


def layer_status_table(df: pd.DataFrame) -> pd.DataFrame:
    """Слой x статус -> число проверок (все слои и статусы присутствуют, даже если нулевые)."""
    t = pd.crosstab(df["layer"], df["status"]) if len(df) else pd.DataFrame()
    t = t.reindex(index=[l for l in LAYERS if l in set(df["layer"])] if len(df) else [],
                  columns=STATUS_ORDER, fill_value=0)
    return t


def diff_runs(a: pd.DataFrame, b: pd.DataFrame) -> pd.DataFrame:
    """Сравнение результатов двух запусков (a - «до», b - «после») по коду проверки."""
    m = a[["check_code", "layer", "check_name", "status", "actual_value"]].merge(
        b[["check_code", "status", "actual_value"]], on="check_code", how="outer", suffixes=("_до", "_после"))
    m["layer"] = m["layer"].fillna("")

    def change(r):
        sa, sb = r["status_до"], r["status_после"]
        if pd.isna(sa) or pd.isna(sb):
            return "нет в одном из запусков"
        if sa == sb:
            return "без изменений"
        return "улучшилось" if _RANK[sb] > _RANK[sa] else "ухудшилось"

    m["изменение"] = m.apply(change, axis=1)
    return m


def history_matrix(hist: pd.DataFrame) -> pd.DataFrame:
    """Строки - проверки, столбцы - запуски; значение: 1 пройдена, 0.5 не выполнена, 0 не пройдена."""
    val = {"passed": 1.0, "not_executed": 0.5, "failed": 0.0}
    h = hist.assign(v=hist["status"].map(val))
    return h.pivot_table(index="check_name", columns="run_id", values="v", aggfunc="first")


def conclusions(cur: pd.DataFrame, run_meta: dict, prev: pd.DataFrame | None = None, prev_meta: dict | None = None) -> list[str]:
    """Краткие выводы по выбранному запуску (и по изменению относительно предыдущего)."""
    k = kpis(cur)
    out: list[str] = []
    if k["total"] == 0:
        return ["В выбранном запуске нет результатов проверок."]
    if k["determined"] == 0:
        out.append("Ни одна проверка не получила определённого результата, поэтому долю пройденных проверок оценить нельзя.")
    else:
        out.append(f"Выполнено проверок: **{k['total']}**; пройдено **{k['passed']}**, не пройдено **{k['failed']}**, "
                   f"не выполнено **{k['not_executed']}**. Доля пройденных среди определённых: **{k['pass_rate']}%** "
                   "(характеризует результаты контроля, а не долю корректных записей).")
    bad = cur[cur["status"] == "failed"]
    if bad.empty and k["failed"] == 0 and k["determined"] > 0:
        out.append("Нарушений качества не обнаружено ни на одном из проверенных слоёв.")
    for layer in LAYERS:
        sub = bad[bad["layer"] == layer]
        if len(sub):
            names = "; ".join(sub["check_name"])
            out.append(f"Слой **{layer}**: нарушены проверки — {names}.")
    ne = cur[cur["status"] == "not_executed"]
    if len(ne):
        out.append(f"Не выполнены ({len(ne)}): " + "; ".join(ne["check_name"]) + " — для них результат неизвестен, "
                   "успешными они не считаются.")
    if prev is not None and len(prev):
        d = diff_runs(prev, cur)
        better, worse = int((d["изменение"] == "улучшилось").sum()), int((d["изменение"] == "ухудшилось").sum())
        pl = f"№{prev_meta['run_id']}" if prev_meta else "предыдущим"
        if better or worse:
            out.append(f"По сравнению с запуском {pl}: улучшилось проверок — {better}, ухудшилось — {worse}.")
        else:
            out.append(f"По сравнению с запуском {pl} статусы проверок не изменились.")
    return out
