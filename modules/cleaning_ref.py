"""Эталонная (pandas) реализация правил очистки R1-R9.

Нужна для САМОПРОВЕРКИ SQL-функции ods.load_ods: pipeline.verify() прогоняет
через неё содержимое STAGING и сравнивает результат с фактическим содержимым ODS.
Логика намеренно повторяет sql/02_ods.sql правило в правило.
"""
import re

import numpy as np
import pandas as pd

TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")
DAYS = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
GENRE_MAP = {"hip": "hiphop", "электроника": "electronic", "ïîï": "unknown"}
T_MIN, T_MAX = "08:00:00", "23:00:00"


def _norm(s: pd.Series) -> pd.Series:
    """btrim + схлопывание пробелов + '' -> NULL."""
    out = s.str.strip().str.replace(r"\s+", " ", regex=True)
    return out.where(out != "", None)


def _initcap(s: pd.Series) -> pd.Series:
    # PostgreSQL initcap: первая буква каждого слова (слова разделены не-буквенно-цифровыми символами) - заглавная
    return s.map(lambda v: None if v is None or v is np.nan else re.sub(
        r"[A-Za-zА-Яа-я0-9]+", lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), v))


def clean(stg: pd.DataFrame):
    """stg: колонки row_id,user_id,track,artist,genre,city,listen_time,day_name,dt[,batch_id].
    Возвращает (ods_df, rejected_df, stats: dict[(dt, rule)] -> rows)."""
    d = stg.reset_index(drop=True).copy()
    d["src_row_id"] = d["row_id"].astype(int)
    d["user_raw"] = d["user_id"].str.strip().str.upper().where(d["user_id"].str.strip() != "", None)
    d["track_c"] = _norm(d["track"])
    d["artist_raw"] = _norm(d["artist"])
    g = d["genre"].str.strip().str.lower()
    d["genre_raw"] = g.where(g != "", None)
    c = d["city"].str.strip()
    d["city_c"] = _initcap(c.where(c != "", None))
    t = d["listen_time"].str.strip()
    d["time_raw"] = t.where(t != "", None)
    dn = d["day_name"].str.strip()
    d["day_c"] = _initcap(dn.where(dn != "", None))

    ok_user = d["user_raw"].fillna("").str.match(r"^[0-9A-F]{1,8}$")
    ok_time = d["time_raw"].fillna("").map(lambda v: bool(TIME_RE.match(v)))
    in_range = (d["time_raw"].fillna("") >= T_MIN) & (d["time_raw"].fillna("") < T_MAX)

    reason = pd.Series(None, index=d.index, dtype=object)
    reason = reason.mask(d["track_c"].isna(), "R4")
    reason = reason.mask(reason.isna() & ~ok_user, "R3X")
    bad_fmt = ~ok_time | d["city_c"].isna() | ~d["day_c"].isin(DAYS)
    reason = reason.mask(reason.isna() & bad_fmt, "R7")
    reason = reason.mask(reason.isna() & ~in_range, "R8")
    d["reason"] = reason

    flags = pd.DataFrame({
        "R2": (d["track"] != d["track_c"]) & ~(d["track"].isna() & d["track_c"].isna())
              | (d["artist"] != d["artist_raw"]) & ~(d["artist"].isna() & d["artist_raw"].isna())
              | (d["user_id"] != d["user_raw"]) | (d["genre"] != d["genre_raw"]) & ~(d["genre"].isna() & d["genre_raw"].isna())
              | (d["city"] != d["city_c"]) | (d["day_name"] != d["day_c"]) | (d["listen_time"] != d["time_raw"]),
        "R3": d["user_raw"].fillna("").str.match(r"^[0-9A-F]{1,7}$"),
        "R5": d["artist_raw"].isna() | d["genre_raw"].isna(),
        "R6": d["genre_raw"].isin(GENRE_MAP.keys()),
    })
    stats: dict = {}

    def add(rule, mask):
        for dt, n in d.loc[mask].groupby("dt").size().items():
            stats[(dt, rule)] = int(n)

    add("STG_IN", d.index == d.index)
    for code in ["R4", "R3X", "R7", "R8"]:
        add(code, d["reason"] == code)
    acc = d["reason"].isna()
    for code in ["R2", "R3", "R5", "R6"]:
        add(code, acc & flags[code])

    ok = d[acc].copy()
    ok["user_id"] = ok["user_raw"].str.rjust(8, "0")
    ok["artist"] = ok["artist_raw"].fillna("unknown")
    ok["genre"] = ok["genre_raw"].map(lambda v: "unknown" if v is None or v is np.nan else GENRE_MAP.get(v, v))
    ok["track"] = ok["track_c"]
    ok["city"] = ok["city_c"]
    ok["day_name"] = ok["day_c"]
    ok["listen_time"] = ok["time_raw"]
    full = ["dt", "user_id", "track", "artist", "genre", "city", "listen_time"]
    ok = ok.sort_values("src_row_id")
    dup1 = ok.duplicated(full, keep="first")
    add_mask = pd.Series(False, index=d.index)
    add_mask.loc[ok.index[dup1]] = True
    add("R1", add_mask)
    ok = ok[~dup1]
    evt = ["dt", "user_id", "track", "artist", "listen_time"]
    dup2 = ok.duplicated(evt, keep="last")          # остаётся версия с БОЛЬШИМ row_id
    add_mask = pd.Series(False, index=d.index)
    add_mask.loc[ok.index[dup2]] = True
    add("R9", add_mask)
    ok = ok[~dup2]
    for dt, n in ok.groupby("dt").size().items():
        stats[(dt, "ODS_OUT")] = int(n)

    cols = ["dt", "src_row_id", "user_id", "track", "artist", "genre", "city", "listen_time", "day_name"]
    rejected = d.loc[d["reason"].notna(), ["dt", "src_row_id", "reason"]]
    return ok[cols].reset_index(drop=True), rejected.reset_index(drop=True), stats
