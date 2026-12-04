-- =====================================================================
-- 05. Аналитическая витрина «Популярность жанров по городам и дням»
--
-- Назначение: отслеживать, какие жанры слушают в каждом городе, как меняется
--             доля жанра и «вечерняя» активность. Источник - слой DDS.
-- Грануляция: 1 строка = дата (dt) x город x жанр.
-- Показатели: listens_cnt (прослушивания), unique_users, unique_tracks,
--             evening_listens (с 18:00), avg_listen_hour (средний час, час.),
--             listen_share (доля жанра среди прослушиваний города за день).
-- Витрина денормализована (хранит названия города и жанра), поэтому
-- не зависит от суррогатных ключей DDS и переносится в другую СУБД как есть.
-- Таблица создаётся с IF NOT EXISTS - данные витрины сохраняются при повторном запуске скрипта.
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS mart;

CREATE TABLE IF NOT EXISTS mart.genre_city_daily (
    dt              DATE          NOT NULL,
    city_name       VARCHAR(50)   NOT NULL,
    genre_name      VARCHAR(50)   NOT NULL,
    listens_cnt     BIGINT        NOT NULL,
    unique_users    INT           NOT NULL,
    unique_tracks   INT           NOT NULL,
    evening_listens BIGINT        NOT NULL,
    avg_listen_hour NUMERIC(6, 3) NOT NULL,
    listen_share    NUMERIC(8, 6) NOT NULL,
    loaded_at       TIMESTAMPTZ   NOT NULL DEFAULT now(),
    PRIMARY KEY (dt, city_name, genre_name)
);

-- ---------------------------------------------------------------------
-- Первоначальная и повторная загрузка витрины за период [p_sdt; p_edt]:
-- удаляем строки периода и пересчитываем их из DDS. Повтор не создаёт дублей.
-- Периоды, пересекающие неполные дни, не допускаются: доля считается внутри (dt, city).
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION mart.load_genre_city_daily(p_sdt DATE, p_edt DATE)
RETURNS TABLE (out_deleted BIGINT, out_inserted BIGINT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_del BIGINT;
    v_ins BIGINT;
    v_run BIGINT;
    v_in  BIGINT;
BEGIN
    IF p_sdt IS NULL OR p_edt IS NULL OR p_sdt > p_edt THEN
        RAISE EXCEPTION 'Некорректный период: p_sdt=%, p_edt=%', p_sdt, p_edt;
    END IF;

    INSERT INTO meta.load_log (layer, p_sdt, p_edt, status)
    VALUES ('mart', p_sdt, p_edt, 'running') RETURNING run_id INTO v_run;

    DELETE FROM mart.genre_city_daily WHERE dt BETWEEN p_sdt AND p_edt;
    GET DIAGNOSTICS v_del = ROW_COUNT;

    INSERT INTO mart.genre_city_daily
        (dt, city_name, genre_name, listens_cnt, unique_users, unique_tracks,
         evening_listens, avg_listen_hour, listen_share)
    SELECT a.dt, a.city_name, a.genre_name, a.listens_cnt, a.unique_users, a.unique_tracks,
           a.evening_listens, a.avg_listen_hour,
           round(a.listens_cnt::numeric / sum(a.listens_cnt) OVER (PARTITION BY a.dt, a.city_name), 6)
    FROM (
        SELECT l.dt, c.city_name, g.genre_name,
               count(*)                                           AS listens_cnt,
               count(DISTINCT l.user_id)::int                     AS unique_users,
               count(DISTINCT l.track_id)::int                    AS unique_tracks,
               count(*) FILTER (WHERE l.listen_time >= TIME '18:00:00') AS evening_listens,
               round((avg(extract(epoch FROM l.listen_time)) / 3600.0)::numeric, 3) AS avg_listen_hour
        FROM dds.listenings l
        JOIN dds.tracks t ON t.track_id = l.track_id
        JOIN dds.genres g ON g.genre_id = t.genre_id
        JOIN dds.users  u ON u.user_id  = l.user_id
        JOIN dds.cities c ON c.city_id  = u.city_id
        WHERE l.dt BETWEEN p_sdt AND p_edt
        GROUP BY l.dt, c.city_name, g.genre_name
    ) a;
    GET DIAGNOSTICS v_ins = ROW_COUNT;

    SELECT count(*) INTO v_in FROM dds.listenings WHERE dt BETWEEN p_sdt AND p_edt;

    UPDATE meta.load_log
       SET rows_deleted = v_del, rows_in = v_in, rows_out = v_ins, status = 'ok', finished_at = clock_timestamp()
     WHERE run_id = v_run;

    RETURN QUERY SELECT v_del, v_ins;
END;
$$;
