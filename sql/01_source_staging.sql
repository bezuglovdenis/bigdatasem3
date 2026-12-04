-- =====================================================================
-- 01. Схемы, таблица-источник (SRC) и слой STAGING
-- СУБД: PostgreSQL 13+
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS src;
CREATE SCHEMA IF NOT EXISTS stg;
CREATE SCHEMA IF NOT EXISTS ods;
CREATE SCHEMA IF NOT EXISTS dds;

-- ---------------------------------------------------------------------
-- SRC: максимально близко к файлу. Все поля TEXT, значения не меняются.
-- Меняются только имена колонок (в заголовке файла есть пробелы:
-- "  userID", "  City  ", а первая колонка без имени -> Unnamed: 0).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS src.music_tracks (
    row_id      TEXT,   -- "Unnamed: 0" (сквозной индекс файла)
    user_id     TEXT,   -- "  userID"
    track       TEXT,   -- "Track"
    artist      TEXT,   -- "artist"
    genre       TEXT,   -- "genre"
    city        TEXT,   -- "  City  "
    listen_time TEXT,   -- "time"
    day_name    TEXT,   -- "Day"
    src_loaded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Лаб. 2 (АБД): партии синтетических данных приходят уже с датой события dt
-- и идентификатором партии. Для исходного файла dt = NULL (в нём даты нет),
-- batch_id = 'base'. Добавление колонок не требует пересоздания таблицы.
ALTER TABLE src.music_tracks ADD COLUMN IF NOT EXISTS dt       DATE;
ALTER TABLE src.music_tracks ADD COLUMN IF NOT EXISTS batch_id TEXT;
CREATE INDEX IF NOT EXISTS ix_src_music_tracks_batch ON src.music_tracks (batch_id);

-- ---------------------------------------------------------------------
-- STAGING: копия источника as is + два технических поля.
--   dt        - синтетическая дата события (в источнике даты нет).
--               Нужна здесь, чтобы ODS мог выбирать данные за период.
--   loaded_at - время загрузки в STAGING.
-- Содержательные поля не очищаются и не преобразуются.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stg.music_tracks (
    row_id      TEXT,
    user_id     TEXT,
    track       TEXT,
    artist      TEXT,
    genre       TEXT,
    city        TEXT,
    listen_time TEXT,
    day_name    TEXT,
    dt          DATE        NOT NULL,
    loaded_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE stg.music_tracks ADD COLUMN IF NOT EXISTS batch_id TEXT;
CREATE INDEX IF NOT EXISTS ix_stg_music_tracks_dt ON stg.music_tracks (dt);
CREATE INDEX IF NOT EXISTS ix_stg_music_tracks_batch ON stg.music_tracks (batch_id);

-- ---------------------------------------------------------------------
-- Расчёт даты события dt (единая логика для STAGING и для представления над SRC).
--   * если dt пришла из источника (синтетические партии) - используется она;
--   * иначе (исходный файл, даты нет) dt формируется синтетически:
--       - 13 недель, начиная с понедельника 2026-01-05 (2026-01-05..2026-04-03);
--       - неделя выбирается детерминированно по хэшу содержимого строки,
--         поэтому полные дубликаты получают ОДИНАКОВУЮ дату и схлопываются при очистке;
--       - день недели берётся из поля Day (в данных только Mon/Wed/Fri),
--         поэтому dt согласована с исходным полем.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION stg.calc_dt(
    p_dt DATE, p_user TEXT, p_track TEXT, p_artist TEXT, p_genre TEXT,
    p_city TEXT, p_time TEXT, p_day TEXT)
RETURNS DATE
LANGUAGE sql IMMUTABLE
AS $$
    SELECT COALESCE(
        p_dt,
        DATE '2026-01-05'
          + 7 * (abs(hashtext(concat_ws('|', p_user, p_track, p_artist, p_genre,
                                            p_city, p_time, p_day))::bigint) % 13)::int
          + CASE p_day WHEN 'Monday' THEN 0 WHEN 'Wednesday' THEN 2
                       WHEN 'Friday' THEN 4 ELSE 0 END
    );
$$;

-- Представление над SRC: те же поля + вычисленные dt и партия (для сверки слоёв по dt)
CREATE OR REPLACE VIEW src.v_music_tracks AS
SELECT s.row_id, s.user_id, s.track, s.artist, s.genre, s.city, s.listen_time, s.day_name,
       stg.calc_dt(s.dt, s.user_id, s.track, s.artist, s.genre, s.city, s.listen_time, s.day_name) AS dt,
       COALESCE(s.batch_id, 'base') AS batch_id
FROM src.music_tracks s;

-- ---------------------------------------------------------------------
-- Функция без входных параметров: SRC -> STAGING (полная перезагрузка as is).
-- SRC накапливает все партии, поэтому STAGING всегда отражает весь источник.
-- Содержательные поля не очищаются и не преобразуются.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION stg.load_staging()
RETURNS BIGINT
LANGUAGE plpgsql
AS $$
DECLARE
    v_cnt BIGINT;
    v_run BIGINT;
BEGIN
    INSERT INTO meta.load_log (layer, status) VALUES ('stg', 'running') RETURNING run_id INTO v_run;

    TRUNCATE TABLE stg.music_tracks;

    INSERT INTO stg.music_tracks
        (row_id, user_id, track, artist, genre, city, listen_time, day_name, dt, batch_id)
    SELECT
        s.row_id, s.user_id, s.track, s.artist, s.genre, s.city, s.listen_time, s.day_name,
        stg.calc_dt(s.dt, s.user_id, s.track, s.artist, s.genre, s.city, s.listen_time, s.day_name),
        COALESCE(s.batch_id, 'base')
    FROM src.music_tracks s;
    GET DIAGNOSTICS v_cnt = ROW_COUNT;

    UPDATE meta.load_log
       SET rows_in = (SELECT count(*) FROM src.music_tracks), rows_out = v_cnt,
           status = 'ok', finished_at = clock_timestamp()
     WHERE run_id = v_run;
    RETURN v_cnt;
END;
$$;
