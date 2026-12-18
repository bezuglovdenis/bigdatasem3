"""Оркестратор процессов загрузки (консольный запуск, без Streamlit).

    python -m modules.pipeline init            # схемы, таблицы, функции (DDS пересоздаётся!)
    python -m modules.pipeline base            # CSV -> SRC -> STG -> ODS -> DDS -> витрина (исходный набор)
    python -m modules.pipeline generate        # 3 синтетические партии -> data/synthetic/*.csv
    python -m modules.pipeline batches         # последовательная загрузка партий в существующее хранилище
    python -m modules.pipeline transfer        # витрина PostgreSQL -> DuckDB + проверка соответствия
    python -m modules.pipeline check           # проверка идемпотентности повторной загрузки периода
    python -m modules.pipeline verify          # самопроверка: pandas-очистка vs фактический ODS
    python -m modules.pipeline dq-init         # создать/обновить объекты контроля качества (без пересоздания DDS)
    python -m modules.pipeline dq              # запуск автоматизированных проверок качества (весь объём данных)
    python -m modules.pipeline dq-demo         # сценарий: проверки до/после внесения нарушений (4 запуска)
    python -m modules.pipeline all             # всё по порядку
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd

from modules import etl
from modules.cleaning_ref import clean
from modules.db import execute, query_df
from modules.generator import SYN_DIR, default_batches, read_batch
from modules.loader import load_batch_to_source, load_csv_to_source

ROOT = Path(__file__).resolve().parent.parent
BASE_CSV = ROOT / "data" / "music_project.csv"
BASE_PERIOD = (date(2026, 1, 5), date(2026, 4, 3))
BATCH_ORDER = ["batch_01", "batch_02", "batch_03_fix"]


def load_base() -> dict:
    n = load_csv_to_source(BASE_CSV)
    stg = etl.load_staging()
    return {"src": n, "stg": stg, **etl.process_period(*BASE_PERIOD)}


def load_batches() -> list[dict]:
    """Партии поступают последовательно, хранилище не пересоздаётся.
    Для каждой партии: SRC (добавление) -> STAGING (as is) -> ODS/DDS/витрина за период партии."""
    out = []
    for b in BATCH_ORDER:
        path = SYN_DIR / f"{b}.csv"
        if not path.exists():
            raise FileNotFoundError(f"{path} не найден - сначала выполните: python -m modules.pipeline generate")
        df = read_batch(path)
        sdt, edt = pd.to_datetime(df["dt"]).min().date(), pd.to_datetime(df["dt"]).max().date()
        n = load_batch_to_source(df, b)
        stg = etl.load_staging()
        out.append({"batch": b, "period": f"{sdt}..{edt}", "src_loaded": n, "stg_total": stg,
                    **etl.process_period(sdt, edt)})
    return out


def _fingerprint(sdt: date, edt: date) -> dict:
    """Контрольные суммы по натуральным значениям (суррогатные ключи DDS при перезагрузке меняются)."""
    p = {"s": sdt, "e": edt}
    q = {
        "ods": """SELECT count(*) AS n, coalesce(md5(string_agg(h, '' ORDER BY h)), '') AS h FROM (
                    SELECT md5(concat_ws('|', dt, user_id, track, artist, genre, city, listen_time, day_name)) AS h
                    FROM ods.music_tracks WHERE dt BETWEEN :s AND :e) x""",
        "dds": """SELECT count(*) AS n, coalesce(md5(string_agg(h, '' ORDER BY h)), '') AS h FROM (
                    SELECT md5(concat_ws('|', l.dt, l.listen_time, t.track_name, g.genre_name, u.user_name, c.city_name, d.day_name)) AS h
                    FROM dds.listenings l JOIN dds.tracks t USING (track_id) JOIN dds.genres g USING (genre_id)
                    JOIN dds.users u USING (user_id) JOIN dds.cities c USING (city_id) JOIN dds.days d USING (day_id)
                    WHERE l.dt BETWEEN :s AND :e) x""",
        "mart": """SELECT count(*) AS n, coalesce(md5(string_agg(h, '' ORDER BY h)), '') AS h FROM (
                    SELECT md5(concat_ws('|', dt, city_name, genre_name, listens_cnt, unique_users, unique_tracks,
                                         evening_listens, avg_listen_hour, listen_share)) AS h
                    FROM mart.genre_city_daily WHERE dt BETWEEN :s AND :e) x""",
    }
    return {k: tuple(query_df(v, p).iloc[0]) for k, v in q.items()}


def check_idempotency(sdt: date, edt: date) -> dict:
    """Повторная загрузка того же периода не должна менять данные (число строк и контрольная сумма)."""
    before = _fingerprint(sdt, edt)
    etl.process_period(sdt, edt)
    after = _fingerprint(sdt, edt)
    ok = before == after
    execute("INSERT INTO meta.load_log (layer, p_sdt, p_edt, rows_in, rows_out, status, comment, finished_at) "
            "VALUES ('check', :s, :e, :a, :b, :st, :c, clock_timestamp())",
            {"s": sdt, "e": edt, "a": int(before["ods"][0]), "b": int(after["ods"][0]), "st": "ok" if ok else "fail",
             "c": "идемпотентность ODS/DDS/витрины: " + ("контрольные суммы совпали" if ok else f"{before} != {after}")})
    return {"ok": ok, "before": before, "after": after}


def verify() -> pd.DataFrame:
    """Эталонная pandas-очистка STAGING сравнивается с фактическим содержимым ODS и таблицей отклонённых."""
    stg = query_df("SELECT row_id, user_id, track, artist, genre, city, listen_time, day_name, dt FROM stg.music_tracks")
    ods_ref, rej_ref, _ = clean(stg)
    ods_db = query_df("SELECT dt, count(*) AS n FROM ods.music_tracks GROUP BY dt").set_index("dt")["n"]
    rej_db = query_df("SELECT dt, count(*) AS n FROM ods.music_tracks_rejected GROUP BY dt").set_index("dt")["n"]
    a = ods_ref.groupby("dt").size().rename("ODS (эталон)")
    b = rej_ref.groupby("dt").size().rename("отклонено (эталон)")
    res = pd.concat([a, ods_db.rename("ODS (БД)"), b, rej_db.rename("отклонено (БД)")], axis=1).fillna(0).astype(int)
    res["совпадает"] = (res["ODS (эталон)"] == res["ODS (БД)"]) & (res["отклонено (эталон)"] == res["отклонено (БД)"])
    return res


def transfer_and_compare(sdt: date | None = None, edt: date | None = None) -> dict:
    from modules import mart_transfer as mt
    r = query_df("SELECT min(dt) AS lo, max(dt) AS hi FROM mart.genre_city_daily").iloc[0]
    sdt, edt = sdt or r["lo"], edt or r["hi"]
    return mt.transfer_mart(sdt, edt)


def main(cmd: str) -> None:
    if cmd == "init":
        etl.init_db(); print("схемы, таблицы и функции созданы (DDS пересоздан - выполните base/batches)")
    elif cmd == "base":
        print(load_base())
    elif cmd == "generate":
        for p in default_batches(BASE_CSV):
            print("сохранено:", p)
    elif cmd == "batches":
        for r in load_batches():
            print(r)
    elif cmd == "transfer":
        from modules import mart_transfer as mt
        print(transfer_and_compare())
    elif cmd == "check":
        r = query_df("SELECT min(dt) AS lo, max(dt) AS hi FROM ods.music_tracks").iloc[0]
        print(check_idempotency(r["lo"], r["hi"]))
    elif cmd == "verify":
        res = verify(); print(res.to_string()); print("ВСЁ СОВПАДАЕТ" if res["совпадает"].all() else "ЕСТЬ РАСХОЖДЕНИЯ")
    elif cmd == "dq-init":
        from modules import dq_checks
        dq_checks.install(); print("объекты контроля качества созданы/обновлены")
    elif cmd == "dq":
        from modules import dq_checks
        dq_checks.install(); dq_checks.print_run(dq_checks.run_checks(label="Плановый запуск (весь объём данных)"))
    elif cmd == "dq-demo":
        from modules import dq_demo
        dq_demo.demo()
    elif cmd == "all":
        etl.init_db(); main("generate"); main("base"); main("batches"); main("transfer"); main("check"); main("verify"); main("dq")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
