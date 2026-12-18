"""Сценарий демонстрации контроля качества: запуски ДО и ПОСЛЕ внесения нарушений.

    python -m modules.pipeline dq-demo

Шаги: (1) запуск на актуальных данных; (2) в хранилище временно вносятся помеченные тестовые аномалии
(партия 'dq_demo', даты 2026-12-01..03) - проверки должны найти нарушения; (3) аномалии удаляются;
(4) повторный запуск подтверждает устранение; (5) запуск за период одной партии (p_sdt, p_edt).
Сами проверки данные не меняют: изменения вносит только эта демонстрация и она же их откатывает.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import text

from modules.db import get_engine
from modules.dq_checks import install, print_run, run_checks

MARK = "dq_demo"
D1, D2, D3 = date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)


def cleanup() -> None:
    """Удаляет все тестовые аномалии (идемпотентно)."""
    with get_engine().begin() as c:
        c.execute(text("DELETE FROM src.music_tracks WHERE batch_id = :m"), {"m": MARK})
        c.execute(text("DELETE FROM ods.music_tracks WHERE batch_id = :m"), {"m": MARK})
        c.execute(text("DELETE FROM dds.listenings WHERE dt BETWEEN :a AND :b"), {"a": D1, "b": D3})
        c.execute(text("DELETE FROM mart.genre_city_daily WHERE dt BETWEEN :a AND :b"), {"a": D1, "b": D3})


def inject() -> list[str]:
    """Вносит аномалии на разные слои. Возвращает описание внесённого."""
    notes: list[str] = []
    with get_engine().begin() as c:
        # SOURCE: строка, не перенесённая в STAGING -> нарушение соответствия SOURCE/STAGING
        c.execute(text("""INSERT INTO src.music_tracks (row_id, user_id, track, artist, genre, city, listen_time, day_name, dt, batch_id)
                          VALUES ('9900001', 'A1B2C3D4', 'DQ source only', 'DQ artist', 'pop', 'Moscow', '12:00:00', 'Tuesday', :d, :m)"""),
                  {"d": D1, "m": MARK})
        notes.append("SOURCE: 1 строка без переноса в STAGING")
        # ODS: две версии одного события (нарушение R9) и строка с нарушенным форматом (минуя очистку)
        c.execute(text("""INSERT INTO ods.music_tracks (dt, src_row_id, user_id, track, artist, genre, city, listen_time, day_name, batch_id)
                          VALUES (:d1, 9900002, 'A1B2C3D4', 'DQ dup event', 'DQ artist', 'pop',  'Moscow', '13:00:00', 'Tuesday',   :m),
                                 (:d1, 9900003, 'A1B2C3D4', 'DQ dup event', 'DQ artist', 'rock', 'Moscow', '13:00:00', 'Tuesday',   :m),
                                 (:d2, 9900004, 'ab12',     'DQ format',    'DQ artist', 'hip',  'Moscow', '14:00:00', 'Wednesday', :m)"""),
                  {"d1": D1, "d2": D2, "m": MARK})
        notes.append("ODS: 2 версии одного события + строка с userID 'ab12' и жанром 'hip' (минуя очистку)")
        # DM: строка витрины, которой нет в DuckDB и которая не подтверждена DDS
        c.execute(text("""INSERT INTO mart.genre_city_daily (dt, city_name, genre_name, listens_cnt, unique_users, unique_tracks,
                                                              evening_listens, avg_listen_hour, listen_share)
                          VALUES (:d, 'Moscow', 'dq_test_genre', 5, 1, 1, 0, 12.000, 1.000000)"""), {"d": D1})
        notes.append("DM: лишняя строка витрины в PostgreSQL (нет в DuckDB)")
    try:  # DDS: «висячий» факт; FK обходится отключением триггеров (нужны права суперпользователя)
        with get_engine().begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("""INSERT INTO dds.listenings (dt, listen_time, track_id, user_id, day_id)
                              SELECT :d, TIME '15:00:00', 2147480000, (SELECT min(user_id) FROM dds.users),
                                     (SELECT min(day_id) FROM dds.days)"""), {"d": D3})
        notes.append("DDS: факт со ссылкой на несуществующий трек")
    except Exception as exc:  # noqa: BLE001
        notes.append(f"DDS: сымитировать нарушение ссылочной целостности не удалось ({str(exc)[:80]})")
    return notes


def demo() -> list[int]:
    install()
    cleanup()
    runs = [run_checks(label="Запуск 1: актуальное состояние хранилища (эталон)")]
    print_run(runs[-1])
    print("\n>>> Вносим тестовые аномалии:")
    for n in inject():
        print("   -", n)
    runs.append(run_checks(label="Запуск 2: тест - внесены аномалии"))
    print_run(runs[-1])
    cleanup()
    print("\n>>> Аномалии удалены.")
    runs.append(run_checks(label="Запуск 3: после устранения нарушений"))
    print_run(runs[-1])
    runs.append(run_checks(date(2026, 4, 6), date(2026, 5, 1), "Запуск 4: период партии batch_01 (p_sdt, p_edt)"))
    print_run(runs[-1])
    return runs


if __name__ == "__main__":
    demo()
