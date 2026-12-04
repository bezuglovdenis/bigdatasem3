-- =====================================================================
-- 02. Слой ODS и инкрементальная загрузка STAGING -> ODS
-- Правила очистки R1..R9 взяты из страницы «Исследовательский анализ данных»
-- (ВОиАД, лаб. 1; R8, R9 добавлены в лаб. 2 для проверки на синтетических данных).
-- Каждый запуск пишет журнал: meta.load_log, meta.dq_log (счётчики по правилам и dt)
-- и ods.music_tracks_rejected (сами отклонённые строки с причиной).
-- =====================================================================
CREATE TABLE IF NOT EXISTS ods.music_tracks (
    ods_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dt          DATE         NOT NULL,                -- синтетическая дата события
    src_row_id  INT          NOT NULL,                -- ссылка на строку источника
    user_id     VARCHAR(8)   NOT NULL,                -- 8 hex-символов
    track       TEXT         NOT NULL,
    artist      VARCHAR(255) NOT NULL,
    genre       VARCHAR(50)  NOT NULL,
    city        VARCHAR(50)  NOT NULL,
    listen_time TIME         NOT NULL,
    day_name    VARCHAR(10)  NOT NULL,
    loaded_at   TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_ods_day  CHECK (day_name IN ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')),
    CONSTRAINT ck_ods_time CHECK (listen_time >= TIME '08:00:00' AND listen_time < TIME '23:00:00')
);
ALTER TABLE ods.music_tracks ADD COLUMN IF NOT EXISTS batch_id TEXT;
CREATE INDEX IF NOT EXISTS ix_ods_music_tracks_dt ON ods.music_tracks (dt);
-- страховка от дублей (md5, потому что track может быть очень длинным)
CREATE UNIQUE INDEX IF NOT EXISTS ux_ods_music_tracks_nk
    ON ods.music_tracks (dt, user_id, md5(track), md5(artist), genre, city, listen_time);

-- Отклонённые записи (значения хранятся как в STAGING, чтобы причину можно было разобрать)
CREATE TABLE IF NOT EXISTS ods.music_tracks_rejected (
    rej_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      BIGINT NOT NULL,
    dt          DATE   NOT NULL,
    batch_id    TEXT,
    src_row_id  INT,
    reason_code TEXT   NOT NULL,                      -- R4 | R3X | R7 | R8
    user_id TEXT, track TEXT, artist TEXT, genre TEXT, city TEXT, listen_time TEXT, day_name TEXT,
    rejected_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_ods_rejected_dt ON ods.music_tracks_rejected (dt);

-- ---------------------------------------------------------------------
-- Инкрементальная загрузка за период [p_sdt; p_edt].
-- Повторный вызов с теми же параметрами даёт тот же результат (идемпотентно).
-- Возвращает: сколько удалено из ODS, сколько взято из STAGING, сколько вставлено.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION ods.load_ods(p_sdt DATE, p_edt DATE)
RETURNS TABLE (out_deleted BIGINT, out_staged BIGINT, out_inserted BIGINT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_del BIGINT;
    v_stg BIGINT;
    v_ins BIGINT;
    v_run BIGINT;
BEGIN
    IF p_sdt IS NULL OR p_edt IS NULL OR p_sdt > p_edt THEN
        RAISE EXCEPTION 'Некорректный период: p_sdt=%, p_edt=%', p_sdt, p_edt;
    END IF;

    INSERT INTO meta.load_log (layer, p_sdt, p_edt, status)
    VALUES ('ods', p_sdt, p_edt, 'running') RETURNING run_id INTO v_run;

    -- 1. Удаляем ранее загруженные данные периода (и их отклонённые записи)
    DELETE FROM ods.music_tracks          WHERE dt BETWEEN p_sdt AND p_edt;
    GET DIAGNOSTICS v_del = ROW_COUNT;
    DELETE FROM ods.music_tracks_rejected WHERE dt BETWEEN p_sdt AND p_edt;

    -- 2. Выбираем данные периода из STAGING
    DROP TABLE IF EXISTS tmp_stg;
    CREATE TEMP TABLE tmp_stg ON COMMIT DROP AS
    SELECT * FROM stg.music_tracks WHERE dt BETWEEN p_sdt AND p_edt;
    GET DIAGNOSTICS v_stg = ROW_COUNT;

    -- 3. Нормализация строк (R2) и расчёт признаков проблем по каждой записи
    DROP TABLE IF EXISTS tmp_prep;
    CREATE TEMP TABLE tmp_prep ON COMMIT DROP AS
    SELECT
        s.dt, s.batch_id, s.row_id::int AS src_row_id,
        upper(nullif(btrim(s.user_id), ''))                              AS user_id_raw,
        nullif(regexp_replace(btrim(s.track),  '\s+', ' ', 'g'), '')     AS track,
        nullif(regexp_replace(btrim(s.artist), '\s+', ' ', 'g'), '')     AS artist_raw,
        lower(nullif(btrim(s.genre), ''))                                AS genre_raw,
        initcap(nullif(btrim(s.city), ''))                               AS city,
        nullif(btrim(s.listen_time), '')                                 AS time_raw,
        initcap(nullif(btrim(s.day_name), ''))                           AS day_name,
        -- исходные значения (для таблицы отклонённых)
        s.user_id AS r_user_id, s.track AS r_track, s.artist AS r_artist, s.genre AS r_genre,
        s.city AS r_city, s.listen_time AS r_time, s.day_name AS r_day
    FROM tmp_stg s;

    DROP TABLE IF EXISTS tmp_flag;
    CREATE TEMP TABLE tmp_flag ON COMMIT DROP AS
    SELECT p.*,
        CASE                                                              -- причина отклонения (первая сработавшая)
            WHEN p.track IS NULL                                           THEN 'R4'
            WHEN p.user_id_raw IS NULL OR p.user_id_raw !~ '^[0-9A-F]{1,8}$' THEN 'R3X'
            WHEN p.time_raw IS NULL
              OR p.time_raw !~ '^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$'
              OR p.city IS NULL
              OR p.day_name IS NULL
              OR p.day_name NOT IN ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')
                                                                           THEN 'R7'
            WHEN p.time_raw::time < TIME '08:00:00'
              OR p.time_raw::time >= TIME '23:00:00'                       THEN 'R8'
        END AS reject_code,
        -- признаки исправлений (учитываются только для принятых записей)
        ( p.r_user_id IS DISTINCT FROM p.user_id_raw OR p.r_track IS DISTINCT FROM p.track
          OR p.r_artist IS DISTINCT FROM p.artist_raw OR p.r_genre IS DISTINCT FROM p.genre_raw
          OR p.r_city IS DISTINCT FROM p.city OR p.r_day IS DISTINCT FROM p.day_name
          OR p.r_time IS DISTINCT FROM p.time_raw )                        AS fx_r2,
        COALESCE(p.user_id_raw ~ '^[0-9A-F]{1,7}$', false)                 AS fx_r3,
        (p.artist_raw IS NULL OR p.genre_raw IS NULL)                      AS fx_r5,
        COALESCE(p.genre_raw IN ('hip', 'электроника', 'ïîï'), false)      AS fx_r6
    FROM tmp_prep p;

    -- 4. Отклонённые записи
    INSERT INTO ods.music_tracks_rejected
        (run_id, dt, batch_id, src_row_id, reason_code, user_id, track, artist, genre, city, listen_time, day_name)
    SELECT v_run, dt, batch_id, src_row_id, reject_code,
           r_user_id, r_track, r_artist, r_genre, r_city, r_time, r_day
    FROM tmp_flag WHERE reject_code IS NOT NULL;

    -- 5. Принятые записи + преобразование типов и значений
    DROP TABLE IF EXISTS tmp_ok;
    CREATE TEMP TABLE tmp_ok ON COMMIT DROP AS
    SELECT
        dt, batch_id, src_row_id,
        lpad(user_id_raw, 8, '0')                          AS user_id,       -- R3: восстановление ведущих нулей
        track,
        COALESCE(artist_raw, 'unknown')                    AS artist,        -- R5: пропуск исполнителя
        CASE                                                                 -- R5 + R6: жанр
            WHEN genre_raw IS NULL         THEN 'unknown'
            WHEN genre_raw = 'hip'         THEN 'hiphop'                     -- R6: обрезанное значение
            WHEN genre_raw = 'электроника' THEN 'electronic'                 -- R6: другой язык записи
            WHEN genre_raw = 'ïîï'         THEN 'unknown'                    -- R6: битая кодировка
            ELSE genre_raw
        END                                                AS genre,
        city,
        time_raw::time                                     AS listen_time,
        day_name,
        fx_r2, fx_r3, fx_r5, fx_r6
    FROM tmp_flag
    WHERE reject_code IS NULL;

    -- R1: полные дубликаты (остаётся строка с минимальным row_id)
    DROP TABLE IF EXISTS tmp_d1;
    CREATE TEMP TABLE tmp_d1 ON COMMIT DROP AS
    SELECT o.*, row_number() OVER (
               PARTITION BY dt, user_id, md5(track), md5(artist), genre, city, listen_time
               ORDER BY src_row_id) AS rn
    FROM tmp_ok o;

    -- R9: одно и то же событие (dt, пользователь, трек, исполнитель, время), присланное повторно
    --     с изменёнными атрибутами (жанр/город): остаётся последняя версия (наибольший row_id)
    DROP TABLE IF EXISTS tmp_d2;
    CREATE TEMP TABLE tmp_d2 ON COMMIT DROP AS
    SELECT d.*, row_number() OVER (
               PARTITION BY dt, user_id, md5(track), md5(artist), listen_time
               ORDER BY src_row_id DESC) AS rn2
    FROM tmp_d1 d WHERE d.rn = 1;

    -- 6. Загрузка в ODS
    INSERT INTO ods.music_tracks
        (dt, src_row_id, user_id, track, artist, genre, city, listen_time, day_name, batch_id)
    SELECT dt, src_row_id, user_id, track, artist, genre, city, listen_time, day_name, batch_id
    FROM tmp_d2 WHERE rn2 = 1;
    GET DIAGNOSTICS v_ins = ROW_COUNT;

    -- 7. Журнал качества: счётчики по правилам в разрезе dt
    INSERT INTO meta.dq_log (run_id, dt, rule_code, rows_affected)
    SELECT v_run, dt, rule_code, cnt FROM (
        SELECT dt, 'STG_IN' AS rule_code, count(*) AS cnt FROM tmp_flag GROUP BY dt
        UNION ALL SELECT dt, reject_code, count(*) FROM tmp_flag WHERE reject_code IS NOT NULL GROUP BY dt, reject_code
        UNION ALL SELECT dt, 'R1', count(*) FROM tmp_d1 WHERE rn > 1 GROUP BY dt
        UNION ALL SELECT dt, 'R9', count(*) FROM tmp_d2 WHERE rn2 > 1 GROUP BY dt
        UNION ALL SELECT dt, 'R2', count(*) FROM tmp_ok WHERE fx_r2 GROUP BY dt
        UNION ALL SELECT dt, 'R3', count(*) FROM tmp_ok WHERE fx_r3 GROUP BY dt
        UNION ALL SELECT dt, 'R5', count(*) FROM tmp_ok WHERE fx_r5 GROUP BY dt
        UNION ALL SELECT dt, 'R6', count(*) FROM tmp_ok WHERE fx_r6 GROUP BY dt
        UNION ALL SELECT dt, 'ODS_OUT', count(*) FROM tmp_d2 WHERE rn2 = 1 GROUP BY dt
    ) q;

    UPDATE meta.load_log
       SET rows_deleted = v_del, rows_in = v_stg, rows_out = v_ins,
           status = 'ok', finished_at = clock_timestamp()
     WHERE run_id = v_run;

    RETURN QUERY SELECT v_del, v_stg, v_ins;
END;
$$;
