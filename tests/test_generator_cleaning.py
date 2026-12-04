import pandas as pd

from modules.cleaning_ref import clean
from modules.generator import GenConfig, Profile, generate_batch, make_corrections, QualityRates
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent / "data" / "music_project.csv"


def _prof():
    return Profile.from_csv(BASE)


def test_generator_period_and_weekdays():
    cfg = GenConfig("t1", date(2026, 4, 6), date(2026, 4, 17), 2000, seed=1)
    df = generate_batch(_prof(), cfg)
    dts = pd.to_datetime(df["dt"])
    assert dts.min() >= pd.Timestamp(cfg.start) and dts.max() <= pd.Timestamp(cfg.end)
    assert set(dts.dt.weekday) <= {0, 2, 4}
    assert df["row_id"].is_unique and len(df) >= 2000


def test_generator_is_deterministic():
    cfg = GenConfig("t1", date(2026, 4, 6), date(2026, 4, 17), 500, seed=7)
    assert generate_batch(_prof(), cfg).equals(generate_batch(_prof(), cfg))


def test_problems_are_detected_by_cleaning_and_balance_holds():
    cfg = GenConfig("t2", date(2026, 4, 6), date(2026, 4, 17), 3000, seed=3, rates=QualityRates().scaled(3))
    df = generate_batch(_prof(), cfg)
    ods, rej, st = clean(df)
    tot = {}
    for (_, r), n in st.items():
        tot[r] = tot.get(r, 0) + n
    assert tot["STG_IN"] == len(df)
    assert tot["STG_IN"] - len(rej) - tot.get("R1", 0) - tot.get("R9", 0) == tot["ODS_OUT"] == len(ods)
    assert {"R4", "R3X", "R7", "R8"} <= set(rej["reason"])
    assert tot["R1"] > 0 and tot["R6"] > 0 and tot["R3"] > 0


def test_corrections_replace_old_version():
    cfg = GenConfig("t3", date(2026, 4, 6), date(2026, 4, 17), 3000, seed=3)
    df = generate_batch(_prof(), cfg)
    fix = make_corrections(df.assign(dt=df["dt"].astype(str)), 0.05, GenConfig("fix", cfg.start, cfg.end, 0, 5, 9_000_000))
    both = pd.concat([df.assign(dt=df["dt"].astype(str)), fix], ignore_index=True)
    ods, _, st = clean(both)
    assert sum(n for (_, r), n in st.items() if r == "R9") == len(fix)
    assert not ods.duplicated(["dt", "user_id", "track", "artist", "listen_time"]).any()
