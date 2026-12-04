-- =====================================================================
-- 03. Аналитическое хранилище (DDS), схема «снежинка» (как на доске)
--
--   Days ──1:∞── Listenings ──∞:1── Users ──∞:1── Cities
--                    │
--                    ∞
--                    1
--                  Tracks ──∞:1── Genres
--                    │1
--                    ∞
--               Performances ──∞:1── Artists
--
-- Факт: listenings (одно прослушивание = одна очищенная запись ODS).
-- Performances - связующая таблица «исполнитель - трек» (многие ко многим).
--
-- Таблицы НЕ создаются через IF NOT EXISTS: при каждом запуске скрипта
-- старая структура и данные удаляются (DROP) и создаются заново.
-- Данные переносятся из ODS за период функцией dds.load_dds(p_sdt, p_edt).
-- =====================================================================

-- ---------- удаление старой версии (порядок: сначала зависимые) ----------
DROP FUNCTION IF EXISTS dds.load_dds(DATE, DATE);      -- функция прошлой версии
DROP FUNCTION IF EXISTS dds.load_dds();
DROP FUNCTION IF EXISTS dds.genre_to_group(TEXT);
DROP TABLE IF EXISTS dds.listenings, dds.performances, dds.tracks, dds.users,
                     dds.genres, dds.artists, dds.cities, dds.days CASCADE;
-- таблицы прошлой версии (звёздно-снежинковая схема с dim_*)
DROP TABLE IF EXISTS dds.fact_listening, dds.dim_track, dds.dim_artist, dds.dim_genre,
                     dds.dim_genre_group, dds.dim_user, dds.dim_city, dds.dim_date,
                     dds.dim_month, dds.dim_hour, dds.dim_daypart CASCADE;

-- ---------- измерения ----------
CREATE TABLE dds.days (
    day_id   SMALLINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    day_name VARCHAR(10) NOT NULL UNIQUE                -- Monday, Wednesday, Friday ...
);

CREATE TABLE dds.cities (
    city_id   SMALLINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    city_name VARCHAR(50) NOT NULL UNIQUE
);

CREATE TABLE dds.genres (
    genre_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    genre_name VARCHAR(50) NOT NULL UNIQUE
);

CREATE TABLE dds.artists (
    artist_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    artist_name VARCHAR(255) NOT NULL UNIQUE
);

-- user_name - исходный 8-символьный идентификатор пользователя (слово user зарезервировано в PostgreSQL).
-- Пользователь, слушавший из двух городов, хранится двумя строками (по одной на город).
CREATE TABLE dds.users (
    user_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_name VARCHAR(8) NOT NULL,
    city_id   SMALLINT   NOT NULL REFERENCES dds.cities (city_id),
    CONSTRAINT ux_users UNIQUE (user_name, city_id)
);

CREATE TABLE dds.tracks (
    track_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    track_name TEXT NOT NULL,
    genre_id   INT  NOT NULL REFERENCES dds.genres (genre_id),
    track_hash CHAR(32) GENERATED ALWAYS AS (md5(track_name)) STORED,   -- для уникальности длинных названий
    CONSTRAINT ux_tracks UNIQUE (genre_id, track_hash)
);

CREATE TABLE dds.performances (
    performance_id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    artist_id      INT NOT NULL REFERENCES dds.artists (artist_id),
    track_id       INT NOT NULL REFERENCES dds.tracks  (track_id),
    CONSTRAINT ux_performances UNIQUE (artist_id, track_id)
);

-- ---------- факт ----------
CREATE TABLE dds.listenings (
    listening_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dt           DATE     NOT NULL,                      -- синтетическая дата события (историчность)
    listen_time  TIME     NOT NULL,
    track_id     INT      NOT NULL REFERENCES dds.tracks (track_id),
    user_id      INT      NOT NULL REFERENCES dds.users  (user_id),
    day_id       SMALLINT NOT NULL REFERENCES dds.days   (day_id)
);
CREATE INDEX ix_listenings_dt    ON dds.listenings (dt);
CREATE INDEX ix_listenings_track ON dds.listenings (track_id);
CREATE INDEX ix_listenings_user  ON dds.listenings (user_id);
CREATE INDEX ix_listenings_day   ON dds.listenings (day_id);
CREATE INDEX ix_tracks_genre     ON dds.tracks (genre_id);
CREATE INDEX ix_users_city       ON dds.users (city_id);
CREATE INDEX ix_perf_track       ON dds.performances (track_id);

-- ---------------------------------------------------------------------
-- Загрузка ODS -> DDS за период [p_sdt; p_edt] (по принципу ods.load_ods):
--   1) удаляем из факта строки периода;
--   2) добавляем в измерения новые значения из ODS (существующие не трогаем,
--      поэтому ключи стабильны и факты других периодов остаются корректными);
--   3) вставляем факты периода;
--   4) удаляем из измерений записи, на которые больше ничего не ссылается.
-- Повторный запуск с теми же параметрами не создаёт дублей.
-- Возвращает: удалено фактов, вставлено фактов, удалено «осиротевших» записей измерений.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION dds.load_dds(p_sdt DATE, p_edt DATE)
RETURNS TABLE (out_deleted BIGINT, out_inserted BIGINT, out_dims_removed BIGINT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_del BIGINT;
    v_ins BIGINT;
    v_rm  BIGINT := 0;
    v_n   BIGINT;
    v_run BIGINT;
    v_in  BIGINT;
BEGIN
    IF p_sdt IS NULL OR p_edt IS NULL OR p_sdt > p_edt THEN
        RAISE EXCEPTION 'Некорректный период: p_sdt=%, p_edt=%', p_sdt, p_edt;
    END IF;

    INSERT INTO meta.load_log (layer, p_sdt, p_edt, status)
    VALUES ('dds', p_sdt, p_edt, 'running') RETURNING run_id INTO v_run;

    -- 1. Удаляем факты периода
    DELETE FROM dds.listenings WHERE dt BETWEEN p_sdt AND p_edt;
    GET DIAGNOSTICS v_del = ROW_COUNT;

    -- 2. Срез ODS за период (md5 названия считаем один раз) + статистика для планировщика
    DROP TABLE IF EXISTS tmp_o;
    CREATE TEMP TABLE tmp_o ON COMMIT DROP AS
    SELECT o.dt, o.listen_time, o.user_id AS user_name, o.track, md5(o.track) AS th,
           o.artist, o.genre, o.city, o.day_name
    FROM ods.music_tracks o
    WHERE o.dt BETWEEN p_sdt AND p_edt;
    GET DIAGNOSTICS v_in = ROW_COUNT;
    ANALYZE tmp_o;

    -- 3. Новые значения в измерения (родительские раньше зависимых)
    INSERT INTO dds.days (day_name)       SELECT DISTINCT day_name FROM tmp_o ON CONFLICT DO NOTHING;
    INSERT INTO dds.cities (city_name)    SELECT DISTINCT city     FROM tmp_o ON CONFLICT DO NOTHING;
    INSERT INTO dds.genres (genre_name)   SELECT DISTINCT genre    FROM tmp_o ON CONFLICT DO NOTHING;
    INSERT INTO dds.artists (artist_name) SELECT DISTINCT artist   FROM tmp_o ON CONFLICT DO NOTHING;

    INSERT INTO dds.users (user_name, city_id)
    SELECT DISTINCT o.user_name, c.city_id
    FROM tmp_o o JOIN dds.cities c ON c.city_name = o.city
    ON CONFLICT DO NOTHING;

    INSERT INTO dds.tracks (track_name, genre_id)
    SELECT DISTINCT ON (g.genre_id, o.th) o.track, g.genre_id
    FROM tmp_o o JOIN dds.genres g ON g.genre_name = o.genre
    ON CONFLICT DO NOTHING;

    INSERT INTO dds.performances (artist_id, track_id)
    SELECT DISTINCT a.artist_id, t.track_id
    FROM tmp_o o
    JOIN dds.artists a ON a.artist_name = o.artist
    JOIN dds.genres  g ON g.genre_name  = o.genre
    JOIN dds.tracks  t ON t.genre_id = g.genre_id AND t.track_hash = o.th
    ON CONFLICT DO NOTHING;

    ANALYZE dds.tracks;
    ANALYZE dds.users;

    -- 4. Факты периода
    INSERT INTO dds.listenings (dt, listen_time, track_id, user_id, day_id)
    SELECT o.dt, o.listen_time, t.track_id, u.user_id, d.day_id
    FROM tmp_o o
    JOIN dds.days   d ON d.day_name  = o.day_name
    JOIN dds.cities c ON c.city_name = o.city
    JOIN dds.users  u ON u.user_name = o.user_name AND u.city_id = c.city_id
    JOIN dds.genres g ON g.genre_name = o.genre
    JOIN dds.tracks t ON t.genre_id = g.genre_id AND t.track_hash = o.th;
    GET DIAGNOSTICS v_ins = ROW_COUNT;

    ANALYZE dds.listenings;

    -- 5. Удаляем «осиротевшие» записи измерений (снизу вверх по зависимостям).
    --    Пары «исполнитель - трек», которые есть в ODS, лежат во временной таблице С ИНДЕКСОМ.
    DROP TABLE IF EXISTS tmp_pairs;
    CREATE TEMP TABLE tmp_pairs ON COMMIT DROP AS
    SELECT DISTINCT a.artist_id, t.track_id
    FROM ods.music_tracks o
    JOIN dds.artists a ON a.artist_name = o.artist
    JOIN dds.genres  g ON g.genre_name  = o.genre
    JOIN dds.tracks  t ON t.genre_id = g.genre_id AND t.track_hash = md5(o.track);
    CREATE UNIQUE INDEX ON tmp_pairs (artist_id, track_id);
    ANALYZE tmp_pairs;

    -- пары, которых нет в ODS
    DELETE FROM dds.performances p
    WHERE p.performance_id IN (
        SELECT p2.performance_id
        FROM dds.performances p2
        LEFT JOIN tmp_pairs x ON x.artist_id = p2.artist_id AND x.track_id = p2.track_id
        WHERE x.track_id IS NULL);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    -- пары, у которых трек больше никто не слушает
    DELETE FROM dds.performances p
    WHERE NOT EXISTS (SELECT 1 FROM dds.listenings l WHERE l.track_id = p.track_id);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    DELETE FROM dds.tracks t
    WHERE NOT EXISTS (SELECT 1 FROM dds.listenings l WHERE l.track_id = t.track_id);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    DELETE FROM dds.artists a
    WHERE NOT EXISTS (SELECT 1 FROM dds.performances p WHERE p.artist_id = a.artist_id);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    DELETE FROM dds.genres g
    WHERE NOT EXISTS (SELECT 1 FROM dds.tracks t WHERE t.genre_id = g.genre_id);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    DELETE FROM dds.users u
    WHERE NOT EXISTS (SELECT 1 FROM dds.listenings l WHERE l.user_id = u.user_id);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    DELETE FROM dds.cities c
    WHERE NOT EXISTS (SELECT 1 FROM dds.users u WHERE u.city_id = c.city_id);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    DELETE FROM dds.days d
    WHERE NOT EXISTS (SELECT 1 FROM dds.listenings l WHERE l.day_id = d.day_id);
    GET DIAGNOSTICS v_n = ROW_COUNT; v_rm := v_rm + v_n;

    UPDATE meta.load_log
       SET rows_deleted = v_del, rows_out = v_ins, status = 'ok', finished_at = clock_timestamp(),
           rows_in = v_in,
           comment = 'удалено осиротевших записей измерений: ' || v_rm
     WHERE run_id = v_run;

    RETURN QUERY SELECT v_del, v_ins, v_rm;
END;
$$;
