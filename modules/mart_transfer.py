"""Перенос аналитической витрины PostgreSQL (mart.genre_city_daily) -> DuckDB.

DuckDB - встраиваемая колоночная СУБД: сервер не нужен, данные лежат в одном файле
(путь: переменная DUCKDB_PATH, по умолчанию data/mart.duckdb). Файл и таблица создаются автоматически.
Соединение открывается на время одной операции (DuckDB допускает одного пишущего процесса).

Повторный перенос периода безопасен: строки периода сначала удаляются в целевой СУБД.
Типы: DATE -> DATE, VARCHAR -> VARCHAR, BIGINT -> BIGINT, INT -> INTEGER,
NUMERIC(p,s) -> DOUBLE (поэтому дробные показатели сравниваются с допуском).
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pandas as pd

from modules.db import execute, query_df

DUCKDB_PATH = os.getenv("DUCKDB_PATH", str(Path(__file__).resolve().parent.parent / "data" / "mart.duckdb"))
TARGET_TABLE = "genre_city_daily"
PG_TABLE = "mart.genre_city_daily"
COLS = ["dt", "city_name", "genre_name", "listens_cnt", "unique_users", "unique_tracks",
        "evening_listens", "avg_listen_hour", "listen_share"]


@contextmanager
def _conn(read_only: bool = False):
    import duckdb
    con = duckdb.connect(DUCKDB_PATH, read_only=read_only)
    try:
        yield con
    finally:
        con.close()


def target_available() -> tuple[bool, str]:
    try:
        if not Path(DUCKDB_PATH).exists():
            return False, f"файл {DUCKDB_PATH} не найден: выполните python -m modules.pipeline transfer"
        with _conn(read_only=True) as c:
            c.execute(f"SELECT count(*) FROM {TARGET_TABLE}").fetchone()
            ver = c.execute("SELECT version()").fetchone()[0]
        return True, f"DuckDB {ver}, файл {DUCKDB_PATH}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def init_target() -> None:
    Path(DUCKDB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with _conn() as c:
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS {TARGET_TABLE} (
                dt              DATE    NOT NULL,
                city_name       VARCHAR NOT NULL,
                genre_name      VARCHAR NOT NULL,
                listens_cnt     BIGINT  NOT NULL,
                unique_users    INTEGER NOT NULL,
                unique_tracks   INTEGER NOT NULL,
                evening_listens BIGINT  NOT NULL,
                avg_listen_hour DOUBLE  NOT NULL,
                listen_share    DOUBLE  NOT NULL,
                PRIMARY KEY (dt, city_name, genre_name)
            )""")


def transfer_mart(p_sdt: date, p_edt: date) -> dict:
    """Копирует строки витрины за период из PostgreSQL в DuckDB (delete + insert => идемпотентно)."""
    run = execute("INSERT INTO meta.load_log (layer, p_sdt, p_edt, status) "
                  "VALUES ('mart_dst', :s, :e, 'running') RETURNING run_id", {"s": p_sdt, "e": p_edt})[0]
    try:
        init_target()
        df = query_df(f"SELECT {', '.join(COLS)} FROM {PG_TABLE} WHERE dt BETWEEN :s AND :e ORDER BY dt, city_name, genre_name",
                      {"s": p_sdt, "e": p_edt})
        df["dt"] = pd.to_datetime(df["dt"])
        for c in ["listens_cnt", "unique_users", "unique_tracks", "evening_listens"]:
            df[c] = df[c].astype("int64")
        for c in ["avg_listen_hour", "listen_share"]:
            df[c] = df[c].astype("float64")          # NUMERIC (Decimal) -> DOUBLE
        with _conn() as con:
            before = con.execute(f"SELECT count(*) FROM {TARGET_TABLE} WHERE dt >= ? AND dt <= ?", [p_sdt, p_edt]).fetchone()[0]
            con.execute(f"DELETE FROM {TARGET_TABLE} WHERE dt >= ? AND dt <= ?", [p_sdt, p_edt])
            if len(df):
                con.register("src_df", df)
                con.execute(f"INSERT INTO {TARGET_TABLE} SELECT CAST(dt AS DATE), city_name, genre_name, listens_cnt, "
                            "CAST(unique_users AS INTEGER), CAST(unique_tracks AS INTEGER), evening_listens, "
                            "avg_listen_hour, listen_share FROM src_df")
                con.unregister("src_df")
        execute("UPDATE meta.load_log SET rows_deleted=:d, rows_in=:i, rows_out=:o, status='ok', finished_at=clock_timestamp() "
                "WHERE run_id=:r", {"d": int(before), "i": len(df), "o": len(df), "r": run})
        return {"deleted_in_target": int(before), "inserted": len(df)}
    except Exception as exc:  # noqa: BLE001
        execute("UPDATE meta.load_log SET status='error', comment=:c, finished_at=clock_timestamp() WHERE run_id=:r",
                {"c": str(exc)[:500], "r": run})
        raise


def target_query_df(sql: str) -> pd.DataFrame:
    with _conn(read_only=True) as c:
        return c.execute(sql).df()


# ------------------------------------------------------------------ сопоставление витрин
# (ключ, название, способ расчёта, тип сравнения) - одно и то же выражение выполняется в обеих СУБД
METRIC_SPEC = [
    ("m_rows", "Количество записей в витрине", "count(*)", "int"),
    ("m_days", "Количество дат (dt)", "count(DISTINCT dt)", "int"),
    ("m_pairs", "Количество пар город × жанр", "count(DISTINCT city_name || '|' || genre_name)", "int"),
    ("m_listens", "Суммарное число прослушиваний", "sum(listens_cnt)", "int"),
    ("m_tracks", "Сумма уникальных композиций по срезам", "sum(unique_tracks)", "int"),
    ("m_users", "Сумма уникальных пользователей по срезам", "sum(unique_users)", "int"),
    ("m_evening", "Вечерние прослушивания (с 18:00)", "sum(evening_listens)", "int"),
    ("m_maxl", "Максимум прослушиваний в срезе", "max(listens_cnt)", "int"),
    ("m_avgh", "Среднее значение avg_listen_hour (NUMERIC ↔ DOUBLE)", "avg(avg_listen_hour)", "float"),
    ("m_share", "Сумма listen_share (NUMERIC ↔ DOUBLE)", "sum(listen_share)", "float"),
    ("m_dtmin", "Первая дата", "min(dt)", "text"),
    ("m_dtmax", "Последняя дата", "max(dt)", "text"),
]


def _metrics_sql(table: str, sdt: date, edt: date) -> str:
    cols = ",\n  ".join(f"{expr} AS {key}" for key, _, expr, _ in METRIC_SPEC)
    return f"SELECT\n  {cols}\nFROM {table} WHERE dt >= '{sdt}' AND dt <= '{edt}'"


def pg_metrics(sdt: date, edt: date) -> dict:
    return query_df(_metrics_sql(PG_TABLE, sdt, edt)).iloc[0].to_dict()


def target_metrics(sdt: date, edt: date) -> dict:
    return target_query_df(_metrics_sql(TARGET_TABLE, sdt, edt)).iloc[0].to_dict()


def target_frame(sdt: date, edt: date) -> pd.DataFrame:
    return target_query_df(f"SELECT {', '.join(COLS)} FROM {TARGET_TABLE} WHERE dt >= '{sdt}' AND dt <= '{edt}' "
                           "ORDER BY dt, city_name, genre_name")
