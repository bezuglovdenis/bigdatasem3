"""Запросы к хранилищу для страницы «Анализ и сопоставление данных».
Все показатели считаются по ФАКТИЧЕСКИМ таблицам и журналам (src/stg/ods/dds/mart/meta), без статических значений.
Общие параметры: sdt/edt - границы dt, batches - список партий (batch_id)."""
from __future__ import annotations

from datetime import date

import pandas as pd

from modules.db import query_df

LAYERS = {"SOURCE": "src.v_music_tracks", "STAGING": "stg.music_tracks", "ODS": "ods.music_tracks"}
_FLT = "dt BETWEEN :sdt AND :edt AND batch_id = ANY(:batches)"

# признак -> SQL-выражение (одинаково работает для TEXT-слоёв и типизированного ODS)
FEATURES = {
    "genre": ("Жанр", "genre", "cat"),
    "city": ("Город", "btrim(city)", "cat"),
    "day_name": ("День недели", "day_name", "cat"),
    "hour": ("Час прослушивания", "substr(listen_time::text, 1, 2)", "cat"),
    "artist": ("Исполнитель", "artist", "cat"),
    "track_len": ("Длина названия трека", "length(track)", "num"),
    "user_len": ("Длина userID", "length(user_id)", "num"),
}


def _p(sdt: date, edt: date, batches) -> dict:
    return {"sdt": sdt, "edt": edt, "batches": list(batches)}


def bounds() -> dict:
    d = query_df("SELECT min(dt) AS lo, max(dt) AS hi FROM stg.music_tracks").iloc[0]
    b = query_df("SELECT batch_id, count(*) AS rows FROM stg.music_tracks GROUP BY 1 ORDER BY min(dt), 1")
    return {"lo": d["lo"], "hi": d["hi"], "batches": b["batch_id"].tolist()}


# ------------------------------------------------------------------ слои
def layer_counts(sdt, edt, batches) -> pd.DataFrame:
    """Строки по слоям в выбранном периоде/партиях. DDS не хранит партию - фильтр только по dt."""
    p = _p(sdt, edt, batches)
    rows = []
    for name, tbl in LAYERS.items():
        rows.append((name, int(query_df(f"SELECT count(*) AS n FROM {tbl} WHERE {_FLT}", p)["n"].iat[0])))
    rej = int(query_df(f"SELECT count(*) AS n FROM ods.music_tracks_rejected WHERE {_FLT}", p)["n"].iat[0])
    dds = int(query_df("SELECT count(*) AS n FROM dds.listenings WHERE dt BETWEEN :sdt AND :edt", p)["n"].iat[0])
    rows += [("ODS rejected (отклонено)", rej), ("DDS listenings (факты)", dds)]
    return pd.DataFrame(rows, columns=["слой", "строк"])


def layer_by_dt(sdt, edt, batches) -> pd.DataFrame:
    p = _p(sdt, edt, batches)
    sql = f"""
    SELECT dt, 'SOURCE' AS слой, count(*) AS строк FROM src.v_music_tracks WHERE {_FLT} GROUP BY dt
    UNION ALL SELECT dt, 'STAGING', count(*) FROM stg.music_tracks WHERE {_FLT} GROUP BY dt
    UNION ALL SELECT dt, 'ODS', count(*) FROM ods.music_tracks WHERE {_FLT} GROUP BY dt
    UNION ALL SELECT dt, 'ODS rejected', count(*) FROM ods.music_tracks_rejected WHERE {_FLT} GROUP BY dt
    UNION ALL SELECT dt, 'DDS listenings', count(*) FROM dds.listenings WHERE dt BETWEEN :sdt AND :edt GROUP BY dt
    ORDER BY dt"""
    return query_df(sql, p)


def layer_by_batch(sdt, edt, batches) -> pd.DataFrame:
    p = _p(sdt, edt, batches)
    sql = f"""
    SELECT b.batch_id AS партия, b.dt_min, b.dt_max,
           COALESCE(s.n, 0) AS source, COALESCE(g.n, 0) AS staging, COALESCE(o.n, 0) AS ods, COALESCE(r.n, 0) AS rejected
    FROM (SELECT batch_id, min(dt) AS dt_min, max(dt) AS dt_max FROM stg.music_tracks WHERE {_FLT} GROUP BY 1) b
    LEFT JOIN (SELECT batch_id, count(*) n FROM src.v_music_tracks WHERE {_FLT} GROUP BY 1) s USING (batch_id)
    LEFT JOIN (SELECT batch_id, count(*) n FROM stg.music_tracks   WHERE {_FLT} GROUP BY 1) g USING (batch_id)
    LEFT JOIN (SELECT batch_id, count(*) n FROM ods.music_tracks   WHERE {_FLT} GROUP BY 1) o USING (batch_id)
    LEFT JOIN (SELECT batch_id, count(*) n FROM ods.music_tracks_rejected WHERE {_FLT} GROUP BY 1) r USING (batch_id)
    ORDER BY b.dt_min"""
    return query_df(sql, p)


def dds_tables() -> pd.DataFrame:
    sql = """
    SELECT 'listenings (факт)' AS таблица, count(*) AS строк FROM dds.listenings
    UNION ALL SELECT 'tracks', count(*) FROM dds.tracks
    UNION ALL SELECT 'performances', count(*) FROM dds.performances
    UNION ALL SELECT 'artists', count(*) FROM dds.artists
    UNION ALL SELECT 'genres', count(*) FROM dds.genres
    UNION ALL SELECT 'users', count(*) FROM dds.users
    UNION ALL SELECT 'cities', count(*) FROM dds.cities
    UNION ALL SELECT 'days', count(*) FROM dds.days"""
    return query_df(sql)


# ------------------------------------------------------------------ журнал качества
def dq_by_rule(sdt, edt) -> pd.DataFrame:
    sql = """SELECT rule_code AS код, rule_name AS правило, action AS действие, sum(rows_affected) AS строк
             FROM meta.v_dq_latest WHERE dt BETWEEN :sdt AND :edt
             GROUP BY rule_code, rule_name, action, sort_order ORDER BY sort_order"""
    return query_df(sql, {"sdt": sdt, "edt": edt})


def dq_by_dt(sdt, edt) -> pd.DataFrame:
    sql = """SELECT dt, rule_code AS код, action AS действие, rows_affected AS строк
             FROM meta.v_dq_latest WHERE dt BETWEEN :sdt AND :edt ORDER BY dt"""
    return query_df(sql, {"sdt": sdt, "edt": edt})


def rejected_sample(sdt, edt, batches, reason: str | None = None, limit: int = 30) -> pd.DataFrame:
    p = _p(sdt, edt, batches) | {"lim": limit, "reason": reason}
    sql = f"""SELECT dt, batch_id, src_row_id, reason_code, user_id, track, artist, genre, city, listen_time, day_name
              FROM ods.music_tracks_rejected WHERE {_FLT} AND (CAST(:reason AS TEXT) IS NULL OR reason_code = :reason)
              ORDER BY rej_id LIMIT :lim"""
    return query_df(sql, p)


def load_log(limit: int = 40) -> pd.DataFrame:
    return query_df("""SELECT run_id, layer, p_sdt, p_edt, batch_id, rows_deleted, rows_in, rows_out, status, comment,
                              started_at, round(extract(epoch FROM (finished_at - started_at))::numeric, 2) AS сек
                       FROM meta.load_log ORDER BY run_id DESC LIMIT :n""", {"n": limit})


# ------------------------------------------------------------------ качество «до / после»
def quality_metrics(layer: str, sdt, edt, batches) -> pd.DataFrame:
    """Одинаковый набор проверок для STAGING (до очистки) и ODS (после) по фактическим таблицам."""
    tbl = LAYERS[layer]
    sql = f"""
    SELECT
      count(*)                                                                                   AS total,
      count(*) FILTER (WHERE track IS NULL OR btrim(track) = '')                                 AS null_track,
      count(*) FILTER (WHERE artist IS NULL OR btrim(artist) = '')                               AS null_artist,
      count(*) FILTER (WHERE genre IS NULL OR btrim(genre) = '')                                 AS null_genre,
      count(*) FILTER (WHERE length(btrim(user_id::text)) <> 8)                                  AS short_user,
      count(*) FILTER (WHERE upper(btrim(user_id::text)) !~ '^[0-9A-F]+$')                       AS bad_user,
      count(*) FILTER (WHERE track <> btrim(track) OR artist <> btrim(artist) OR track ~ '\\s{{2,}}') AS ws,
      count(*) FILTER (WHERE genre IN ('hip', 'электроника', 'ïîï') OR genre <> lower(btrim(genre))) AS bad_genre,
      count(*) FILTER (WHERE listen_time::text !~ '^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$')  AS bad_time,
      count(*) FILTER (WHERE listen_time::text ~ '^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$'
                         AND (listen_time::text < '08:00:00' OR listen_time::text >= '23:00:00')) AS out_range,
      count(*) FILTER (WHERE day_name NOT IN ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')
                          OR day_name IS NULL)                                                   AS bad_day,
      count(*) FILTER (WHERE genre = 'unknown')                                                  AS unknown_genre,
      count(*) FILTER (WHERE artist = 'unknown')                                                 AS unknown_artist
    FROM {tbl} WHERE {_FLT}"""
    r = query_df(sql, _p(sdt, edt, batches)).iloc[0]
    dup = query_df(f"""SELECT count(*) - count(DISTINCT (dt, user_id, track, artist, genre, city, listen_time, day_name)) AS n
                       FROM {tbl} WHERE {_FLT}""", _p(sdt, edt, batches))["n"].iat[0]
    rows = [
        ("Полные дубликаты (R1)", dup), ("Пропуск названия трека (R4)", r.null_track),
        ("Пропуск исполнителя (R5)", r.null_artist), ("Пропуск жанра (R5)", r.null_genre),
        ("userID не 8 символов (R3)", r.short_user), ("userID не HEX (R3)", r.bad_user),
        ("Лишние пробелы (R2)", r.ws), ("Несогласованный жанр (R6)", r.bad_genre),
        ("Неверный формат времени (R7)", r.bad_time), ("Время вне 08:00–23:00 (R8)", r.out_range),
        ("День недели вне словаря (R7)", r.bad_day),
    ]
    out = pd.DataFrame(rows, columns=["проблема", "строк"])
    out["тип"] = "проблема"
    info = pd.DataFrame([("Значение 'unknown' в genre (результат R5/R6)", r.unknown_genre),
                         ("Значение 'unknown' в artist (результат R5)", r.unknown_artist)],
                        columns=["проблема", "строк"]).assign(тип="информация")
    out = pd.concat([out, info], ignore_index=True)
    out["строк"] = out["строк"].astype(int)
    out["всего строк в слое"] = int(r.total)
    out["доля, %"] = (out["строк"] / max(int(r.total), 1) * 100).round(2)
    return out


def profile(layer: str, sdt, edt, batches) -> dict:
    """Объём, уникальность и заполненность набора."""
    tbl = LAYERS[layer]
    r = query_df(f"""SELECT count(*) AS rows, count(DISTINCT user_id) AS users, count(DISTINCT track) AS tracks,
                            count(DISTINCT artist) AS artists, count(DISTINCT genre) AS genres, count(DISTINCT city) AS cities,
                            avg(length(track)) AS avg_track_len,
                            100.0 * count(*) FILTER (WHERE track IS NULL OR btrim(track) = '') / greatest(count(*), 1) AS null_track,
                            100.0 * count(*) FILTER (WHERE artist IS NULL OR btrim(artist) = '' OR artist = 'unknown') / greatest(count(*), 1) AS no_artist,
                            100.0 * count(*) FILTER (WHERE genre IS NULL OR btrim(genre) = '' OR genre = 'unknown') / greatest(count(*), 1) AS no_genre
                     FROM {tbl} WHERE {_FLT}""", _p(sdt, edt, batches)).iloc[0]
    return {k: (float(v) if v is not None else 0.0) for k, v in r.items()}


def feature_counts(layer: str, feature: str, sdt, edt, batches) -> pd.Series:
    expr = FEATURES[feature][1]
    df = query_df(f"SELECT {expr}::text AS v, count(*) AS n FROM {LAYERS[layer]} WHERE {_FLT} GROUP BY 1",
                  _p(sdt, edt, batches))
    return df.set_index("v")["n"].astype(int)


# ------------------------------------------------------------------ витрина
def mart_frame(sdt, edt) -> pd.DataFrame:
    return query_df("""SELECT dt, city_name, genre_name, listens_cnt, unique_users, unique_tracks, evening_listens,
                              avg_listen_hour, listen_share
                       FROM mart.genre_city_daily WHERE dt BETWEEN :sdt AND :edt ORDER BY dt, city_name, genre_name""",
                    {"sdt": sdt, "edt": edt})


def mart_vs_dds(sdt, edt) -> dict:
    r = query_df("""SELECT (SELECT coalesce(sum(listens_cnt), 0) FROM mart.genre_city_daily WHERE dt BETWEEN :sdt AND :edt) AS mart_listens,
                           (SELECT count(*) FROM dds.listenings WHERE dt BETWEEN :sdt AND :edt) AS dds_facts,
                           (SELECT count(*) FROM ods.music_tracks WHERE dt BETWEEN :sdt AND :edt) AS ods_rows""",
                 {"sdt": sdt, "edt": edt}).iloc[0]
    return {k: int(v) for k, v in r.items()}
