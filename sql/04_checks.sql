-- =====================================================================
-- 04. Проверочные запросы (для отчёта: «примеры запросов, подтверждающих
--     корректность загрузки данных»). Период: 2026-01-05 .. 2026-04-03
-- Выполнять по одному (выделить запрос и F5).
-- =====================================================================

-- 1. Количество строк по слоям
SELECT 'src' AS layer, count(*) FROM src.music_tracks
UNION ALL SELECT 'stg', count(*) FROM stg.music_tracks
UNION ALL SELECT 'ods', count(*) FROM ods.music_tracks
UNION ALL SELECT 'dds.listenings', count(*) FROM dds.listenings;

-- 2. STAGING == SRC as is (ожидаем 0 строк)
SELECT s.row_id FROM src.music_tracks s
EXCEPT
SELECT t.row_id FROM stg.music_tracks t;

-- 3. Синтетическая дата: 13 недель, только пн/ср/пт
SELECT dt, to_char(dt, 'Dy') AS dow, count(*) FROM stg.music_tracks GROUP BY dt ORDER BY dt;

-- 4. В ODS нет дублей и пропусков (ожидаем 0 и 0)
SELECT count(*) - count(DISTINCT (dt, user_id, md5(track), md5(artist), genre, city, listen_time)) AS dup_rows
FROM ods.music_tracks;
SELECT count(*) FILTER (WHERE track IS NULL OR artist IS NULL OR genre IS NULL) AS null_rows FROM ods.music_tracks;

-- 5. Нормализация жанров: 'hip' исчез, 'hiphop' вырос
SELECT genre, count(*) FROM ods.music_tracks WHERE genre IN ('hip','hiphop','unknown','электроника') GROUP BY genre;

-- 6. ИДЕМПОТЕНТНОСТЬ ODS: повторный запуск с теми же параметрами не меняет число строк
SELECT count(*) AS before_cnt FROM ods.music_tracks;
SELECT * FROM ods.load_ods(DATE '2026-01-05', DATE '2026-04-03');
SELECT * FROM ods.load_ods(DATE '2026-01-05', DATE '2026-04-03');
SELECT count(*) AS after_cnt FROM ods.music_tracks;

-- 7. Инкрементальная перезагрузка одной недели не затрагивает остальные
SELECT * FROM ods.load_ods(DATE '2026-01-05', DATE '2026-01-11');
SELECT count(*) FROM ods.music_tracks;

-- 8. DDS за период (после загрузки ODS). Первый вызов: deleted = 0
SELECT * FROM dds.load_dds(DATE '2026-01-05', DATE '2026-04-03');
-- повтор: deleted = inserted, итоговые счётчики те же (идемпотентность)
SELECT * FROM dds.load_dds(DATE '2026-01-05', DATE '2026-04-03');
-- инкрементально: перезагрузка одной недели не трогает остальные
SELECT * FROM dds.load_dds(DATE '2026-01-05', DATE '2026-01-11');
SELECT count(*) FROM dds.listenings;     -- как и раньше

-- 9. Факт == ODS; размеры таблиц DDS
SELECT (SELECT count(*) FROM ods.music_tracks) AS ods_cnt,
       (SELECT count(*) FROM dds.listenings)   AS listenings_cnt;

SELECT 'days' AS tbl, count(*) FROM dds.days
UNION ALL SELECT 'cities', count(*) FROM dds.cities
UNION ALL SELECT 'genres', count(*) FROM dds.genres
UNION ALL SELECT 'artists', count(*) FROM dds.artists
UNION ALL SELECT 'users', count(*) FROM dds.users
UNION ALL SELECT 'tracks', count(*) FROM dds.tracks
UNION ALL SELECT 'performances', count(*) FROM dds.performances
UNION ALL SELECT 'listenings', count(*) FROM dds.listenings;

-- 10. Ссылочная целостность: «осиротевших» записей быть не должно (ожидаем 0)
SELECT count(*) AS orphan_listenings
FROM dds.listenings l
LEFT JOIN dds.tracks t ON t.track_id = l.track_id
LEFT JOIN dds.users  u ON u.user_id  = l.user_id
LEFT JOIN dds.cities c ON c.city_id  = u.city_id
LEFT JOIN dds.days   d ON d.day_id   = l.day_id
LEFT JOIN dds.genres g ON g.genre_id = t.genre_id
WHERE t.track_id IS NULL OR u.user_id IS NULL OR c.city_id IS NULL
   OR d.day_id IS NULL OR g.genre_id IS NULL;

-- 11. Аналитические запросы по снежинке
-- 11.1 Прослушивания по жанрам и городам (Listenings -> Tracks -> Genres; Listenings -> Users -> Cities)
SELECT g.genre_name, c.city_name, count(*) AS listens
FROM dds.listenings l
JOIN dds.tracks t ON t.track_id = l.track_id
JOIN dds.genres g ON g.genre_id = t.genre_id
JOIN dds.users  u ON u.user_id  = l.user_id
JOIN dds.cities c ON c.city_id  = u.city_id
GROUP BY g.genre_name, c.city_name
ORDER BY listens DESC
LIMIT 20;

-- 11.2 Прослушивания по дням недели
SELECT d.day_name, count(*) AS listens
FROM dds.listenings l
JOIN dds.days d ON d.day_id = l.day_id
GROUP BY d.day_name
ORDER BY listens DESC;

-- 11.3 Топ-10 треков
SELECT t.track_name, g.genre_name, count(*) AS listens
FROM dds.listenings l
JOIN dds.tracks t ON t.track_id = l.track_id
JOIN dds.genres g ON g.genre_id = t.genre_id
GROUP BY t.track_id, t.track_name, g.genre_name
ORDER BY listens DESC
LIMIT 10;

-- 11.4 Топ-10 исполнителей через Performances.
-- ВНИМАНИЕ: если один трек (название + жанр) у нескольких исполнителей, прослушивание
-- засчитывается каждому из них (в схеме с доски у прослушивания нет ссылки на исполнителя).
SELECT a.artist_name, count(*) AS listens
FROM dds.listenings l
JOIN dds.performances p ON p.track_id = l.track_id
JOIN dds.artists a      ON a.artist_id = p.artist_id
WHERE a.artist_name <> 'unknown'
GROUP BY a.artist_name
ORDER BY listens DESC
LIMIT 10;

-- 12. Просмотр каждой таблицы DDS
SELECT * FROM dds.days ORDER BY 1;
SELECT * FROM dds.cities ORDER BY 1;
SELECT * FROM dds.genres ORDER BY 1 LIMIT 100;
SELECT * FROM dds.artists ORDER BY 1 LIMIT 100;
SELECT * FROM dds.users ORDER BY 1 LIMIT 100;
SELECT * FROM dds.tracks ORDER BY 1 LIMIT 100;
SELECT * FROM dds.performances ORDER BY 1 LIMIT 100;
SELECT * FROM dds.listenings ORDER BY 1 LIMIT 100;
