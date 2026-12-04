"""Модуль загрузки (дисциплина «Администрирование больших данных»):
CSV -> таблица-источник src.music_tracks. Значения не меняются (всё как TEXT),
переименовываются только колонки.

Запуск из консоли:  python -m modules.loader data/music_project.csv
"""
import io
import sys

import pandas as pd

# исходное имя колонки (после strip) -> имя колонки в таблице-источнике
COLUMN_MAP = {
    "Unnamed: 0": "row_id",
    "userID": "user_id",
    "Track": "track",
    "artist": "artist",
    "genre": "genre",
    "City": "city",
    "time": "listen_time",
    "Day": "day_name",
}
TARGET_COLS = list(COLUMN_MAP.values())


def read_raw_csv(path) -> pd.DataFrame:
    """Читает файл «как есть»: всё строки, 'NA'/'None' не превращаются в NaN,
    пустые поля -> NULL. Пробелы внутри значений сохраняются."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])
    df.columns = [c.strip() for c in df.columns]
    missing = set(COLUMN_MAP) - set(df.columns)
    if missing:
        raise ValueError(f"В файле нет ожидаемых колонок: {sorted(missing)}")
    return df.rename(columns=COLUMN_MAP)[TARGET_COLS]


SRC_COLS = TARGET_COLS + ["dt", "batch_id"]


def _copy_to_source(df: pd.DataFrame, delete_where: str | None, params: tuple = ()) -> int:
    """Удаляет прежние строки той же партии (если задано) и добавляет df в src.music_tracks через COPY.
    Таблица НЕ пересоздаётся: остальные партии не затрагиваются."""
    from modules.db import get_engine  # импорт здесь: read_raw_csv работает и без БД

    buf = io.StringIO()
    df[SRC_COLS].to_csv(buf, index=False, header=False)  # NaN/None -> пустое поле -> NULL
    buf.seek(0)
    raw = get_engine().raw_connection()
    try:
        with raw.cursor() as cur:
            if delete_where:
                cur.execute(f"DELETE FROM src.music_tracks WHERE {delete_where}", params)
            cur.copy_expert(
                f"COPY src.music_tracks ({', '.join(SRC_COLS)}) FROM STDIN WITH (FORMAT csv, NULL '')", buf)
            cur.execute(
                "INSERT INTO meta.load_log (layer, batch_id, rows_out, status, finished_at) "
                "VALUES ('src', %s, %s, 'ok', clock_timestamp())", (df["batch_id"].iat[0] if len(df) else None, len(df)))
        raw.commit()
    finally:
        raw.close()
    return len(df)


def load_csv_to_source(path, truncate: bool = True, batch_id: str = "base") -> int:
    """Загружает исходный CSV в src.music_tracks (партия 'base', dt = NULL - даты в файле нет).
    truncate=True заменяет только прежнюю партию 'base'; синтетические партии сохраняются."""
    df = read_raw_csv(path)
    df["dt"] = None
    df["batch_id"] = batch_id
    where = "(batch_id = %s OR batch_id IS NULL)" if truncate else None
    return _copy_to_source(df, where, (batch_id,))


def load_batch_to_source(path_or_df, batch_id: str | None = None) -> int:
    """Загружает партию синтетических данных (CSV из генератора или DataFrame).
    Повторная загрузка той же партии заменяет её, а не дублирует."""
    from modules.generator import read_batch

    df = read_batch(path_or_df) if not isinstance(path_or_df, pd.DataFrame) else path_or_df.copy()
    batch_id = batch_id or df["batch_id"].iat[0]
    df["batch_id"] = batch_id
    return _copy_to_source(df, "batch_id = %s", (batch_id,))


if __name__ == "__main__":
    file_path = sys.argv[1] if len(sys.argv) > 1 else "data/music_project.csv"
    print(f"Загружено строк в src.music_tracks: {load_csv_to_source(file_path)}")
