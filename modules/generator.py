"""Генератор синтетических данных (АБД, лаб. 2).

Строит профиль по исходному music_tracks (частоты жанров/городов/часов, каталог
«трек - исполнитель - жанр», пул пользователей) и порождает партии записей в формате
таблицы-источника + dt + batch_id. Проблемы качества вносятся намеренно (доли задаются).

CLI:  python -m modules.generator --batch batch_01 --rows 20000 --start 2026-04-06 --end 2026-05-01
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from modules.cleaning_ref import DAYS, GENRE_MAP, TIME_RE  # noqa: F401  (единые константы правил)

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
OUT_COLS = ["row_id", "user_id", "track", "artist", "genre", "city", "listen_time", "day_name", "dt", "batch_id"]
SYN_DIR = Path(__file__).resolve().parent.parent / "data" / "synthetic"

_W1 = ["Midnight", "Golden", "Silent", "Neon", "Broken", "Electric", "Lost", "Velvet", "Crimson", "Hidden",
       "Winter", "Summer", "Distant", "Burning", "Paper", "Crystal", "Wild", "Slow", "Last", "Blue"]
_W2 = ["Echo", "Road", "Dreams", "City", "Waves", "Fire", "Rain", "Heart", "Light", "Shadows",
       "Garden", "Train", "Night", "Season", "Mirror", "Horizon", "Dance", "Story", "River", "Sky"]
_A1 = ["The", "Black", "Little", "Royal", "Northern", "Young", "Old", "Silver"]
_A2 = ["Foxes", "Hours", "Strangers", "Engines", "Comets", "Wolves", "Sailors", "Poets", "Lights", "Giants"]


@dataclass
class QualityRates:
    """Доли внесённых проблем (по умолчанию ~ уровень исходного набора)."""
    dup: float = 0.055          # R1  полные дубли
    null_track: float = 0.019   # R4  нет названия трека
    null_artist: float = 0.11   # R5  нет исполнителя
    null_genre: float = 0.018   # R5  нет жанра
    short_user: float = 0.06    # R3  userID без ведущих нулей
    bad_user: float = 0.002     # R3X userID не HEX
    ws: float = 0.004           # R2  лишние пробелы / регистр
    genre_noise: float = 0.04   # R6  hip / электроника / ïîï
    bad_time: float = 0.003     # R7  формат времени нарушен
    out_of_range: float = 0.004  # R8  время вне 08:00-23:00
    bad_day: float = 0.002      # R7  день недели вне словаря

    def scaled(self, k: float) -> "QualityRates":
        return QualityRates(**{f: min(getattr(self, f) * k, 0.5) for f in self.__dataclass_fields__})


@dataclass
class GenConfig:
    batch_id: str
    start: date
    end: date
    n_rows: int = 20000
    seed: int = 42
    start_row_id: int = 1_000_000
    weekdays: tuple = (0, 2, 4)          # как в источнике: Пн, Ср, Пт
    new_track_share: float = 0.10
    new_user_share: float = 0.25
    rates: QualityRates = field(default_factory=QualityRates)


class Profile:
    """Статистический профиль исходного набора (строится по очищенным значениям)."""

    def __init__(self, base: pd.DataFrame):
        b = base.copy()
        for c in ["track", "artist", "genre", "city", "user_id"]:
            b[c] = b[c].str.strip().str.replace(r"\s+", " ", regex=True)
        b["genre"] = b["genre"].str.lower().replace(GENRE_MAP)
        b["city"] = b["city"].str.title()
        b["user_id"] = b["user_id"].str.upper().str.zfill(8)
        full = b.dropna(subset=["track", "artist", "genre"])
        full = full[full["genre"] != "unknown"]
        cat = full.groupby(["track", "artist", "genre"]).size().reset_index(name="w")
        self.catalog = cat
        self.cat_p = (cat["w"] / cat["w"].sum()).to_numpy()
        g = b["genre"].replace("unknown", np.nan).dropna().value_counts()
        self.genres, self.genre_p = g.index.to_numpy(), (g / g.sum()).to_numpy()
        c = b["city"].value_counts()
        self.cities, self.city_p = c.index.to_numpy(), (c / c.sum()).to_numpy()
        u = b.groupby("user_id").agg(city=("city", lambda s: s.mode().iat[0]), n=("track", "size"))
        self.users = u.index.to_numpy()
        self.user_city = u["city"].to_numpy()
        self.user_p = (u["n"] / u["n"].sum()).to_numpy()
        h = b["listen_time"].dropna().str[:2].astype(int).value_counts().sort_index()
        self.hours, self.hour_p = h.index.to_numpy(), (h / h.sum()).to_numpy()
        self.n_base = len(base)

    @classmethod
    def from_csv(cls, path) -> "Profile":
        from modules.loader import read_raw_csv
        return cls(read_raw_csv(path))


def _make_tracks(rng, k: int, genres, genre_p) -> pd.DataFrame:
    names = set()
    while len(names) < k:
        names.add(f"{rng.choice(_W1)} {rng.choice(_W2)} {rng.integers(1, 99)}")
    names = sorted(names)
    arts = [f"{rng.choice(_A1)} {rng.choice(_A2)}" for _ in range(max(k // 3, 5))]
    return pd.DataFrame({"track": names,
                         "artist": rng.choice(arts, k),
                         "genre": rng.choice(genres, k, p=genre_p)})


def generate_batch(profile: Profile, cfg: GenConfig) -> pd.DataFrame:
    rng = np.random.default_rng(cfg.seed)
    n = cfg.n_rows
    days = [cfg.start + timedelta(d) for d in range((cfg.end - cfg.start).days + 1)]
    days = [d for d in days if d.weekday() in cfg.weekdays]
    if not days:
        raise ValueError("В периоде нет ни одного дня из заданных дней недели")
    dt = rng.choice(np.array(days, dtype="datetime64[D]"), n)

    # --- трек / исполнитель / жанр
    is_new = rng.random(n) < cfg.new_track_share
    cat = profile.catalog.iloc[rng.choice(len(profile.catalog), n, p=profile.cat_p)].reset_index(drop=True)
    new = _make_tracks(rng, max(int(is_new.sum() // 2), 10), profile.genres, profile.genre_p)
    new = new.iloc[rng.integers(0, len(new), n)].reset_index(drop=True)
    trk = pd.DataFrame(np.where(is_new[:, None], new[["track", "artist", "genre"]].to_numpy(),
                                cat[["track", "artist", "genre"]].to_numpy()),
                       columns=["track", "artist", "genre"])

    # --- пользователь / город (город пользователя стабилен)
    k_new = max(int(n * cfg.new_user_share / 3), 10)
    new_ids = np.array([f"{x:08X}" for x in rng.integers(0, 16 ** 8, k_new)])
    new_city = rng.choice(profile.cities, k_new, p=profile.city_p)
    from_new = rng.random(n) < cfg.new_user_share
    idx_old = rng.choice(len(profile.users), n, p=profile.user_p)
    idx_new = rng.integers(0, k_new, n)
    user = np.where(from_new, new_ids[idx_new], profile.users[idx_old])
    city = np.where(from_new, new_city[idx_new], profile.user_city[idx_old])

    # --- время (часы - по эмпирическому распределению)
    hh = rng.choice(profile.hours, n, p=profile.hour_p)
    tm = [f"{h:02d}:{m:02d}:{s:02d}" for h, m, s in zip(hh, rng.integers(0, 60, n), rng.integers(0, 60, n))]

    df = pd.DataFrame({
        "user_id": user, "track": trk["track"], "artist": trk["artist"], "genre": trk["genre"],
        "city": city, "listen_time": tm,
        "day_name": [DAY_NAMES[pd.Timestamp(x).weekday()] for x in dt], "dt": pd.to_datetime(dt).date,
    }).astype(object)

    df = _inject_problems(df, cfg.rates, rng)
    df = df.sample(frac=1.0, random_state=cfg.seed).reset_index(drop=True)
    df.insert(0, "row_id", range(cfg.start_row_id, cfg.start_row_id + len(df)))
    df["batch_id"] = cfg.batch_id
    return df[OUT_COLS]


def _pick(rng, n, p):
    return rng.random(n) < p


def _inject_problems(df: pd.DataFrame, r: QualityRates, rng) -> pd.DataFrame:
    n = len(df)
    df = df.copy()
    df.loc[_pick(rng, n, r.null_track), "track"] = None
    df.loc[_pick(rng, n, r.null_artist), "artist"] = None
    df.loc[_pick(rng, n, r.null_genre), "genre"] = None

    m = _pick(rng, n, r.short_user)                      # потерянные ведущие нули
    df.loc[m, "user_id"] = df.loc[m, "user_id"].map(lambda u: u.lstrip("0") if u.startswith("0") else u[int(rng.integers(1, 3)):])
    m = _pick(rng, n, r.bad_user)
    df.loc[m, "user_id"] = df.loc[m, "user_id"].map(lambda u: "ZZ" + u[2:])

    m = _pick(rng, n, r.ws)
    df.loc[m, "track"] = df.loc[m, "track"].map(lambda v: None if v is None else f"  {v}  ")
    df.loc[m, "artist"] = df.loc[m, "artist"].map(lambda v: None if v is None else f"{v} ")
    m = _pick(rng, n, r.genre_noise)
    df.loc[m, "genre"] = rng.choice(["hip", "электроника", "ïîï", "POP", "Rock "], int(m.sum()))
    m = _pick(rng, n, r.bad_time)
    df.loc[m, "listen_time"] = rng.choice(["25:61:00", "12-30-00", "9:5:3", "noon"], int(m.sum()))
    m = _pick(rng, n, r.out_of_range)
    df.loc[m, "listen_time"] = rng.choice(["02:15:40", "03:40:10", "23:30:00", "05:05:05"], int(m.sum()))
    m = _pick(rng, n, r.bad_day)
    df.loc[m, "day_name"] = rng.choice(["Mon", "Someday", "friday?"], int(m.sum()))

    dup = df[_pick(rng, n, r.dup)]                       # полные дубликаты (после внесения шума)
    return pd.concat([df, dup], ignore_index=True)


def make_corrections(existing: pd.DataFrame, share: float, cfg: GenConfig) -> pd.DataFrame:
    """Моделирование ИЗМЕНЕНИЯ существующих записей: повторно присылаются события
    (тот же dt, пользователь, трек, исполнитель, время) с исправленным жанром или городом.
    Правило R9 в ODS оставляет последнюю версию (наибольший row_id)."""
    rng = np.random.default_rng(cfg.seed)
    ok = existing.dropna(subset=["track", "artist", "genre", "user_id"])
    ok = ok[(ok["user_id"].str.len() == 8) & ok["listen_time"].fillna("").str.match(TIME_RE)
            & (ok["track"] == ok["track"].str.strip()) & (ok["artist"] == ok["artist"].str.strip())
            & ~ok["genre"].isin(list(GENRE_MAP))]
    ok = ok[(ok["listen_time"] >= "08:00:00") & (ok["listen_time"] < "23:00:00")]
    # исправляются только записи, которые гарантированно доходят до ODS (иначе версию не с чем сравнивать)
    ok = ok[ok["day_name"].isin(DAYS) & ok["user_id"].str.fullmatch(r"[0-9A-F]{8}") & ok["city"].isin(["Moscow", "Saint-Petersburg"])]
    ok = ok.drop_duplicates(["dt", "user_id", "track", "artist", "listen_time"], keep=False)
    c = ok.sample(n=min(int(len(existing) * share), len(ok)), random_state=cfg.seed).copy()
    # только нормализованные жанры: иначе 'POP' после очистки совпадёт с исходным 'pop' и версия станет полным дублем
    genres = sorted({g for g in existing["genre"].dropna() if g == g.strip().lower()} - set(GENRE_MAP) - {"unknown"})
    flip = rng.random(len(c)) < 0.7
    c.loc[flip, "genre"] = [rng.choice([g for g in genres if g != old]) for old in c.loc[flip, "genre"]]
    other = {"Moscow": "Saint-Petersburg", "Saint-Petersburg": "Moscow"}
    c.loc[~flip, "city"] = c.loc[~flip, "city"].map(lambda v: other.get(v, v))
    c["row_id"] = range(cfg.start_row_id, cfg.start_row_id + len(c))
    c["batch_id"] = cfg.batch_id
    return c[OUT_COLS].reset_index(drop=True)


def save_batch(df: pd.DataFrame, batch_id: str, directory: Path = SYN_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{batch_id}.csv"
    df.to_csv(path, index=False)
    return path


def read_batch(path) -> pd.DataFrame:
    """Читает сохранённую партию «как есть» (всё текст, пустое поле -> NULL)."""
    return pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])[OUT_COLS]


def default_batches(base_csv, seed: int = 42) -> list[Path]:
    """Три партии для демонстрации: две с новыми периодами dt и одна с исправлениями."""
    prof = Profile.from_csv(base_csv)
    out = []
    c1 = GenConfig("batch_01", date(2026, 4, 6), date(2026, 5, 1), 20000, seed, 1_000_000)
    b1 = generate_batch(prof, c1)
    out.append(save_batch(b1, c1.batch_id))
    c2 = GenConfig("batch_02", date(2026, 5, 4), date(2026, 5, 29), 20000, seed + 1, 2_000_000,
                   rates=QualityRates().scaled(2.0))          # партия «похуже»
    out.append(save_batch(generate_batch(prof, c2), c2.batch_id))
    c3 = GenConfig("batch_03_fix", date(2026, 4, 6), date(2026, 5, 1), 0, seed + 2, 3_000_000)
    out.append(save_batch(make_corrections(b1.assign(dt=b1["dt"].astype(str)), 0.05, c3), c3.batch_id))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default="data/music_project.csv")
    ap.add_argument("--batch", help="идентификатор партии; без него создаются 3 демонстрационные партии")
    ap.add_argument("--rows", type=int, default=20000)
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--start-row-id", type=int, default=1_000_000)
    ap.add_argument("--quality-factor", type=float, default=1.0, help="множитель долей проблем качества")
    a = ap.parse_args()
    if not a.batch:
        for p in default_batches(a.base, a.seed):
            print("сохранено:", p)
    else:
        cfg = GenConfig(a.batch, a.start, a.end, a.rows, a.seed, a.start_row_id, rates=QualityRates().scaled(a.quality_factor))
        print("сохранено:", save_batch(generate_batch(Profile.from_csv(a.base), cfg), a.batch))
