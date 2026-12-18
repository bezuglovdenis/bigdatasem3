"""Запуск автоматизированного контроля качества данных (АБД, лаб. 3).

Логика проверок находится в СУБД (sql/07_dq_checks.sql: каталог meta.dq_check_def и функция
meta.dq_run_checks). Этот модуль:
  * устанавливает/обновляет SQL-объекты (install);
  * вызывает meta.dq_run_checks(p_sdt, p_edt, label);
  * выполняет проверки, которые нельзя сделать одним SQL, - сопоставление витрины в двух СУБД
    (PostgreSQL <-> DuckDB), и сохраняет их результат в ту же таблицу meta.dq_check_result.
Проверки только читают данные хранилища.

CLI:  python -m modules.dq_checks run [--sdt 2026-04-06 --edt 2026-05-01] [--label "текст"]
      python -m modules.dq_checks last
"""
from __future__ import annotations

import argparse
from datetime import date

import pandas as pd

from modules import mart_transfer as mt
from modules.db import execute, query_df, run_sql_file

SQL_FILE = "07_dq_checks.sql"


def install() -> None:
    """Создаёт (или обновляет каталог) объекты контроля качества. История запусков сохраняется."""
    run_sql_file(SQL_FILE)


def _py(v):
    """numpy/Decimal -> float (psycopg2 не умеет адаптировать numpy-типы)."""
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return float(v)


def _n(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ")


def add_result(run_id: int, code: str, actual, expected, status: str, details: str,
               sdt: date | None, edt: date | None) -> None:
    execute("SELECT meta.dq_add_result(:r, :c, :a, :e, :s, :d, :sd, :ed)",
            {"r": run_id, "c": code, "a": _py(actual), "e": _py(expected), "s": status, "d": details,
             "sd": sdt, "ed": edt})


def _cross_dbms_checks(run_id: int, sdt: date | None, edt: date | None) -> None:
    """Сопоставление витрины в исходной (PostgreSQL) и целевой (DuckDB) СУБД на одном периоде."""
    codes = [("DM_CROSS_COUNT", "m_rows", "строк"), ("DM_CROSS_SUM", "m_listens", "SUM(listens_cnt)")]
    lo, hi = sdt or date(1900, 1, 1), edt or date(2999, 12, 31)

    def fail_all(reason: str) -> None:               # проверка не выполнена - успешной не считается
        for code, _, _ in codes:
            add_result(run_id, code, None, None, "not_executed", reason, sdt, edt)

    ok, msg = mt.target_available()
    if not ok:
        return fail_all(f"Целевая СУБД (DuckDB) недоступна: {msg}")
    try:
        pg, tg = mt.pg_metrics(lo, hi), mt.target_metrics(lo, hi)
    except Exception as exc:  # noqa: BLE001
        return fail_all(f"Не удалось получить показатели витрины: {exc}")
    for code, key, title in codes:
        a, b = _py(pg.get(key)) or 0.0, _py(tg.get(key)) or 0.0
        if a == 0 and b == 0:
            add_result(run_id, code, None, None, "not_executed", "Витрина пуста в обеих СУБД за период", sdt, edt)
            continue
        status = "passed" if a == b else "failed"
        det = f"{title}: PostgreSQL = {_n(a)}, DuckDB = {_n(b)}"
        if status == "failed":
            det += f"; расхождение: {_n(b - a)}"
        add_result(run_id, code, a, b, status, det, sdt, edt)   # actual = PostgreSQL, expected = DuckDB


def run_checks(sdt: date | None = None, edt: date | None = None, label: str | None = None) -> int:
    """Выполняет все проверки. sdt/edt - период для проверок, у которых он применим
    (None/None - весь объём данных). Возвращает run_id."""
    run_id = int(execute("SELECT meta.dq_run_checks(:s, :e, :l)", {"s": sdt, "e": edt, "l": label})[0])
    _cross_dbms_checks(run_id, sdt, edt)
    execute("SELECT meta.dq_finish_run(:r)", {"r": run_id})
    return run_id


def run_report(run_id: int) -> pd.DataFrame:
    return query_df("""SELECT r.layer AS слой, r.check_code AS код, r.status AS статус,
                              r.actual_value AS факт, r.expected_value AS ожидание, r.details AS пояснение
                       FROM meta.dq_check_result r JOIN meta.dq_check_def d USING (check_code)
                       WHERE r.run_id = :r ORDER BY d.sort_order""", {"r": run_id})


def run_summary(run_id: int) -> dict:
    return query_df("SELECT * FROM meta.v_dq_run_summary WHERE run_id = :r", {"r": run_id}).iloc[0].to_dict()


def print_run(run_id: int) -> None:
    s = run_summary(run_id)
    rate = "—" if s["pass_rate"] is None or pd.isna(s["pass_rate"]) else f"{s['pass_rate']}%"
    print(f"\nЗапуск №{run_id}: {s['label'] or ''} | период: "
          f"{s['period_start'] or 'весь объём'}..{s['period_end'] or ''}")
    print(f"  проверок: {s['total']}, пройдено: {s['passed']}, не пройдено: {s['failed']}, "
          f"не выполнено: {s['not_executed']}, доля пройденных (среди определённых): {rate}")
    with pd.option_context("display.max_colwidth", 90, "display.width", 250):
        print(run_report(run_id).to_string(index=False))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "last"])
    ap.add_argument("--sdt", type=date.fromisoformat)
    ap.add_argument("--edt", type=date.fromisoformat)
    ap.add_argument("--label")
    a = ap.parse_args()
    install()
    if a.cmd == "run":
        print_run(run_checks(a.sdt, a.edt, a.label))
    else:
        r = query_df("SELECT max(run_id) AS r FROM meta.dq_run").iloc[0]["r"]
        if pd.isna(r):
            print("Запусков ещё не было.")
        else:
            print_run(int(r))


if __name__ == "__main__":
    main()
