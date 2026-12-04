-- =====================================================================
-- 06. Проверочные и аналитические запросы (лаб. 2 АБД)
-- =====================================================================

-- 1. Партии в слоях: SRC -> STAGING -> ODS
SELECT 'src' AS layer, batch_id, count(*) FROM src.v_music_tracks GROUP BY batch_id
UNION ALL SELECT 'stg', batch_id, count(*) FROM stg.music_tracks GROUP BY batch_id
UNION ALL SELECT 'ods', batch_id, count(*) FROM ods.music_tracks GROUP BY batch_id
ORDER BY 2, 1;

-- 2. Баланс очистки по последнему запуску: вход - отклонено - дубли = выход
SELECT sum(rows_affected) FILTER (WHERE rule_code = 'STG_IN')                        AS stg_in,
       sum(rows_affected) FILTER (WHERE action = 'rejected')                         AS rejected,
       sum(rows_affected) FILTER (WHERE action = 'removed')                          AS removed_dups,
       sum(rows_affected) FILTER (WHERE rule_code = 'ODS_OUT')                       AS ods_out
FROM meta.v_dq_latest;

-- 3. Идемпотентность: повторная загрузка периода не меняет число строк (ожидаем равенство)
SELECT count(*) AS before_cnt FROM ods.music_tracks WHERE dt BETWEEN '2026-04-06' AND '2026-05-01';
SELECT * FROM ods.load_ods(DATE '2026-04-06', DATE '2026-05-01');
SELECT * FROM ods.load_ods(DATE '2026-04-06', DATE '2026-05-01');
SELECT count(*) AS after_cnt  FROM ods.music_tracks WHERE dt BETWEEN '2026-04-06' AND '2026-05-01';

-- 4. Исправления (batch_03_fix): события, у которых остаётся последняя версия
SELECT count(*) AS stale_versions
FROM (SELECT 1 FROM ods.music_tracks GROUP BY dt, user_id, md5(track), md5(artist), listen_time HAVING count(*) > 1) x;  -- ожидаем 0

-- 5. Факт DDS == ODS по периоду
SELECT (SELECT count(*) FROM ods.music_tracks) AS ods_rows, (SELECT count(*) FROM dds.listenings) AS dds_facts;

-- 6. Витрина: сумма прослушиваний == число фактов DDS
SELECT (SELECT sum(listens_cnt) FROM mart.genre_city_daily) AS mart_listens,
       (SELECT count(*) FROM dds.listenings)                 AS dds_facts;

-- 7. Аналитические запросы к витрине
-- 7.1 Топ-5 жанров по городам за весь период
SELECT city_name, genre_name, sum(listens_cnt) AS listens,
       rank() OVER (PARTITION BY city_name ORDER BY sum(listens_cnt) DESC) AS rnk
FROM mart.genre_city_daily GROUP BY city_name, genre_name
ORDER BY city_name, rnk LIMIT 10;

-- 7.2 Динамика доли жанра pop в Москве по датам
SELECT dt, listen_share FROM mart.genre_city_daily
WHERE city_name = 'Moscow' AND genre_name = 'pop' ORDER BY dt;

-- 7.3 Жанры с наибольшей долей вечерних прослушиваний
SELECT genre_name, round(sum(evening_listens)::numeric / sum(listens_cnt), 3) AS evening_share
FROM mart.genre_city_daily GROUP BY genre_name HAVING sum(listens_cnt) > 500
ORDER BY evening_share DESC LIMIT 5;

-- 8. Журнал загрузок
SELECT run_id, layer, p_sdt, p_edt, rows_deleted, rows_in, rows_out, status, started_at
FROM meta.load_log ORDER BY run_id DESC LIMIT 20;
