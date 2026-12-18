"""Чтение результатов контроля качества из таблиц meta.dq_* (создаются в АБД, лаб. 3).
Страница Streamlit только отображает результаты: логика проверок остаётся в СУБД."""
import pandas as pd

from modules.db import query_df


def tables_ready() -> bool:
    r = query_df("SELECT to_regclass('meta.dq_check_result') IS NOT NULL AS a, "
                 "to_regclass('meta.v_dq_run_summary') IS NOT NULL AS b").iloc[0]
    return bool(r["a"] and r["b"])


def runs() -> pd.DataFrame:
    df = query_df("SELECT * FROM meta.v_dq_run_summary ORDER BY run_id DESC")
    df["pass_rate"] = pd.to_numeric(df["pass_rate"])      # NUMERIC -> float (NULL -> NaN)
    return df


def results(run_id: int) -> pd.DataFrame:
    return query_df("""SELECT r.result_id, r.run_id, r.check_code, r.layer, r.check_name, r.status,
                              r.actual_value, r.expected_value, r.details, r.period_start, r.period_end, r.checked_at,
                              d.success_condition, d.description, d.possible_cause, d.condition_type, d.sort_order
                       FROM meta.dq_check_result r JOIN meta.dq_check_def d USING (check_code)
                       WHERE r.run_id = :r ORDER BY d.sort_order""", {"r": int(run_id)})


def history(limit_runs: int = 30) -> pd.DataFrame:
    return query_df("""SELECT r.run_id, r.check_code, r.layer, r.check_name, r.status, r.actual_value, r.expected_value,
                              u.started_at, u.label
                       FROM meta.dq_check_result r JOIN meta.dq_run u USING (run_id)
                       WHERE r.run_id IN (SELECT run_id FROM meta.dq_run ORDER BY run_id DESC LIMIT :n)
                       ORDER BY r.run_id""", {"n": int(limit_runs)})
