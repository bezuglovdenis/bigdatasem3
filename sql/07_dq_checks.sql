-- =====================================================================
-- 07. Автоматизированный контроль качества данных (АБД, лаб. 3)
--
-- Схема работы:
--   meta.dq_check_def      - каталог проверок: слой, условие успеха, SQL проверки (данные, а не код);
--   meta.dq_run            - запуск проверок (идентификатор, время, период, метка);
--   meta.dq_check_result   - результат КАЖДОЙ проверки каждого запуска (история хранится, ничего не удаляется);
--   meta.dq_run_checks()   - выполняет все SQL-проверки каталога и сохраняет результаты;
--   meta.dq_add_result()   - сохраняет результат проверки, выполненной вне SQL (сравнение двух СУБД - Python);
--   meta.v_dq_run_summary  - сводка по запускам (для дашборда).
--
-- Проверки ТОЛЬКО ЧИТАЮТ проверяемые данные; пишут они лишь в таблицы meta.dq_*.
-- Статус: passed (условие выполнено) | failed (нарушение) | not_executed (нет данных / проверка не выполнилась).
-- Если данных для проверки нет или запрос завершился ошибкой, успешный статус НЕ присваивается.
-- Скрипт идемпотентен (IF NOT EXISTS / upsert), его можно запускать повторно без потери истории.
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS meta;

CREATE TABLE IF NOT EXISTS meta.dq_check_def (
    check_code        TEXT PRIMARY KEY,
    layer             TEXT    NOT NULL CHECK (layer IN ('SOURCE', 'STAGING', 'ODS', 'DDS', 'DM')),
    check_name        TEXT    NOT NULL,
    description       TEXT    NOT NULL,
    success_condition TEXT    NOT NULL,                       -- условие успеха словами
    condition_type    TEXT    NOT NULL CHECK (condition_type IN ('eq_zero', 'eq_expected')),
    period_applicable BOOLEAN NOT NULL,                       -- принимает ли проверка p_sdt / p_edt
    executor          TEXT    NOT NULL DEFAULT 'sql' CHECK (executor IN ('sql', 'python')),
    check_sql         TEXT,                                   -- запрос: (actual, expected, details, skip_reason); $1,$2 - границы периода
    possible_cause    TEXT,                                   -- типичная причина нарушения (для анализа на дашборде)
    enabled           BOOLEAN NOT NULL DEFAULT true,
    sort_order        INT     NOT NULL
);

CREATE TABLE IF NOT EXISTS meta.dq_run (
    run_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    finished_at  TIMESTAMPTZ,
    period_start DATE,                                        -- NULL = проверка по всему объему данных
    period_end   DATE,
    label        TEXT,
    initiator    TEXT NOT NULL DEFAULT current_user
);

CREATE TABLE IF NOT EXISTS meta.dq_check_result (
    result_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id         BIGINT NOT NULL REFERENCES meta.dq_run (run_id),
    check_code     TEXT   NOT NULL REFERENCES meta.dq_check_def (check_code),
    checked_at     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    layer          TEXT   NOT NULL,
    check_name     TEXT   NOT NULL,
    period_start   DATE,
    period_end     DATE,
    actual_value   NUMERIC,                                   -- фактическое значение (число нарушений или сравниваемая величина)
    expected_value NUMERIC,                                   -- ожидаемое значение (для сравнений; NULL у проверок «нарушений = 0»)
    status         TEXT   NOT NULL CHECK (status IN ('passed', 'failed', 'not_executed')),
    details        TEXT
);
CREATE INDEX IF NOT EXISTS ix_dq_result_run   ON meta.dq_check_result (run_id);
CREATE INDEX IF NOT EXISTS ix_dq_result_check ON meta.dq_check_result (check_code, run_id);

-- ---------------------------------------------------------------------
-- Каталог проверок
-- ---------------------------------------------------------------------
INSERT INTO meta.dq_check_def
    (check_code, layer, check_name, description, success_condition, condition_type,
     period_applicable, executor, check_sql, possible_cause, sort_order)
VALUES
('SRC_ROWID_UNIQUE', 'SOURCE', 'Уникальность row_id в SOURCE',
 'В таблице-источнике идентификатор строки row_id не должен повторяться (по всем партиям).',
 'Число повторов row_id = 0', 'eq_zero', false, 'sql',
 $q$
 SELECT (count(*) - count(DISTINCT row_id))::numeric, NULL::numeric,
        'строк в SOURCE: ' || count(*) || ', уникальных row_id: ' || count(DISTINCT row_id),
        CASE WHEN count(*) = 0 THEN 'SOURCE пуст: проверять нечего' END
 FROM src.music_tracks
 $q$,
 'Партия загружена повторно без замены либо у разных партий совпали row_id.', 10),

('STG_SRC_COUNT', 'STAGING', 'Число записей SOURCE = STAGING',
 'После полной загрузки источника STAGING (перенос as is) должен содержать столько же строк, сколько SOURCE.',
 'COUNT(SOURCE) = COUNT(STAGING)', 'eq_expected', false, 'sql',
 $q$
 SELECT g.n, s.n, 'SOURCE = ' || s.n || ', STAGING = ' || g.n,
        CASE WHEN s.n = 0 THEN 'SOURCE пуст: проверять нечего' END
 FROM (SELECT count(*)::numeric AS n FROM src.music_tracks) s,
      (SELECT count(*)::numeric AS n FROM stg.music_tracks) g
 $q$,
 'После добавления данных в SOURCE не выполнен stg.load_staging() либо загрузка STAGING прервалась.', 20),

('ODS_NOT_NULL', 'ODS', 'Нет пропусков в обязательных атрибутах ODS',
 'В ODS не должно быть NULL и пустых строк в dt, user_id, track, artist, genre, city, listen_time, day_name.',
 'Число строк с пропусками = 0', 'eq_zero', true, 'sql',
 $q$
 SELECT (count(*) FILTER (WHERE dt IS NULL
              OR user_id IS NULL OR btrim(user_id) = '' OR track IS NULL OR btrim(track) = ''
              OR artist IS NULL OR btrim(artist) = '' OR genre IS NULL OR btrim(genre) = ''
              OR city IS NULL OR btrim(city) = '' OR listen_time IS NULL
              OR day_name IS NULL OR btrim(day_name) = ''))::numeric,
        NULL::numeric,
        'строк в выборке: ' || count(*),
        CASE WHEN count(*) = 0 THEN 'В ODS нет строк за указанный период' END
 FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2
 $q$,
 'Изменены правила R3-R7 в ods.load_ods либо данные добавлены в ODS в обход функции загрузки.', 30),

('ODS_DUP_KEY', 'ODS', 'Нет дубликатов в ODS по ключу записи',
 'Ключ записи (гранулярность ODS): dt, user_id, track, artist, genre, city, listen_time. Повторов быть не должно.',
 'Число лишних строк-дубликатов = 0', 'eq_zero', true, 'sql',
 $q$
 SELECT COALESCE(sum(c - 1), 0)::numeric, NULL::numeric,
        'групп-дубликатов: ' || count(*) || ', лишних строк: ' || COALESCE(sum(c - 1), 0),
        CASE WHEN (SELECT count(*) FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2) = 0
             THEN 'В ODS нет строк за указанный период' END
 FROM (SELECT count(*) AS c FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2
       GROUP BY dt, user_id, md5(track), md5(artist), genre, city, listen_time
       HAVING count(*) > 1) x
 $q$,
 'Удалён уникальный индекс ux_ods_music_tracks_nk либо данные добавлены в обход ods.load_ods (правило R1).', 40),

('ODS_DUP_EVENT', 'ODS', 'Одно событие = одна версия записи в ODS',
 'Событие (dt, user_id, track, artist, listen_time) должно присутствовать в ODS в одной версии (правило R9).',
 'Число лишних версий событий = 0', 'eq_zero', true, 'sql',
 $q$
 SELECT COALESCE(sum(c - 1), 0)::numeric, NULL::numeric,
        'событий с несколькими версиями: ' || count(*) || ', лишних строк: ' || COALESCE(sum(c - 1), 0),
        CASE WHEN (SELECT count(*) FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2) = 0
             THEN 'В ODS нет строк за указанный период' END
 FROM (SELECT count(*) AS c FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2
       GROUP BY dt, user_id, md5(track), md5(artist), listen_time
       HAVING count(*) > 1) x
 $q$,
 'Нарушено правило R9: события загружены в ODS в нескольких версиях (поправки не заменили прежнюю запись) либо вставка минуя load_ods.', 50),

('ODS_FORMAT_RANGE', 'ODS', 'Форматы и допустимые диапазоны значений в ODS',
 'user_id - 8 символов HEX верхнего регистра; время 08:00-23:00; жанр в нижнем регистре и нормализован (не hip/электроника/ïîï); без лишних пробелов; день недели из словаря.',
 'Число нарушений форматов и диапазонов = 0', 'eq_zero', true, 'sql',
 $q$
 SELECT (u + t + g + w + d)::numeric, NULL::numeric,
        'строк в выборке: ' || n || '; userID не 8 HEX: ' || u || '; время вне 08:00-23:00: ' || t
        || '; жанр не нормализован: ' || g || '; лишние пробелы: ' || w || '; день недели вне словаря: ' || d,
        CASE WHEN n = 0 THEN 'В ODS нет строк за указанный период' END
 FROM (SELECT count(*) AS n,
              count(*) FILTER (WHERE user_id !~ '^[0-9A-F]{8}$') AS u,
              count(*) FILTER (WHERE listen_time < TIME '08:00:00' OR listen_time >= TIME '23:00:00') AS t,
              count(*) FILTER (WHERE genre <> lower(btrim(genre)) OR genre IN ('hip', 'электроника', 'ïîï')) AS g,
              count(*) FILTER (WHERE track <> btrim(track) OR artist <> btrim(artist)) AS w,
              count(*) FILTER (WHERE day_name NOT IN ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')) AS d
       FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2) q
 $q$,
 'Нарушены правила R2, R3, R6, R8: данные вставлены в ODS минуя очистку либо правила load_ods были изменены.', 60),

('ODS_BALANCE', 'ODS', 'Баланс STAGING -> ODS по журналу очистки',
 'Число строк ODS за период должно равняться: получено из STAGING - отклонено - удалено как дубли и старые версии (по meta.dq_log).',
 'COUNT(ODS) = вход - отклонено - дубли', 'eq_expected', true, 'sql',
 $q$
 SELECT o.n, b.stg_in - b.rej_cnt - b.rem_cnt,
        'ODS = ' || o.n || '; по журналу: вход ' || b.stg_in || ' - отклонено ' || b.rej_cnt || ' - дубли/версии ' || b.rem_cnt,
        CASE WHEN o.n = 0 AND b.stg_in = 0 THEN 'Нет ни строк ODS, ни записей журнала за период' END
 FROM (SELECT count(*)::numeric AS n FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2) o,
      (SELECT COALESCE(sum(rows_affected) FILTER (WHERE rule_code = 'STG_IN'), 0)::numeric AS stg_in,
              COALESCE(sum(rows_affected) FILTER (WHERE action = 'rejected'), 0)::numeric AS rej_cnt,
              COALESCE(sum(rows_affected) FILTER (WHERE action = 'removed'), 0)::numeric AS rem_cnt
       FROM meta.v_dq_latest WHERE dt BETWEEN $1 AND $2) b
 $q$,
 'В ODS есть строки, не прошедшие ods.load_ods (ручная вставка или правка), либо журнал очистки не соответствует таблице.', 70),

('DDS_FK_ORPHANS', 'DDS', 'Ссылочная целостность фактов и измерений DDS',
 'Нет фактов без трека/пользователя/дня; нет треков без жанра, пользователей без города, связей исполнитель-трек без исполнителя или трека.',
 'Число «висячих» ссылок = 0', 'eq_zero', true, 'sql',
 $q$
 SELECT (o_trk + o_usr + o_day + o_gen + o_cty + o_art + o_ptr)::numeric, NULL::numeric,
        'факты без трека: ' || o_trk || ', без пользователя: ' || o_usr || ', без дня: ' || o_day
        || '; треки без жанра: ' || o_gen || '; пользователи без города: ' || o_cty
        || '; связи без исполнителя: ' || o_art || ', без трека: ' || o_ptr,
        CASE WHEN n_fact = 0 AND n_trk = 0 THEN 'В DDS нет данных' END
 FROM (SELECT
        (SELECT count(*) FROM dds.listenings l LEFT JOIN dds.tracks t ON t.track_id = l.track_id
          WHERE l.dt BETWEEN $1 AND $2 AND t.track_id IS NULL) AS o_trk,
        (SELECT count(*) FROM dds.listenings l LEFT JOIN dds.users u ON u.user_id = l.user_id
          WHERE l.dt BETWEEN $1 AND $2 AND u.user_id IS NULL) AS o_usr,
        (SELECT count(*) FROM dds.listenings l LEFT JOIN dds.days d ON d.day_id = l.day_id
          WHERE l.dt BETWEEN $1 AND $2 AND d.day_id IS NULL) AS o_day,
        (SELECT count(*) FROM dds.tracks t LEFT JOIN dds.genres g ON g.genre_id = t.genre_id
          WHERE g.genre_id IS NULL) AS o_gen,
        (SELECT count(*) FROM dds.users u LEFT JOIN dds.cities c ON c.city_id = u.city_id
          WHERE c.city_id IS NULL) AS o_cty,
        (SELECT count(*) FROM dds.performances p LEFT JOIN dds.artists a ON a.artist_id = p.artist_id
          WHERE a.artist_id IS NULL) AS o_art,
        (SELECT count(*) FROM dds.performances p LEFT JOIN dds.tracks t ON t.track_id = p.track_id
          WHERE t.track_id IS NULL) AS o_ptr,
        (SELECT count(*) FROM dds.listenings WHERE dt BETWEEN $1 AND $2) AS n_fact,
        (SELECT count(*) FROM dds.tracks) AS n_trk) q
 $q$,
 'Внешние ключи отключены, записи измерений удалены вручную либо загрузка DDS была прервана.', 80),

('DDS_ODS_COUNT', 'DDS', 'Факты DDS = записи ODS за период',
 'Грануляция факта listenings - одно прослушивание, поэтому число фактов должно равняться числу строк ODS за тот же период.',
 'COUNT(DDS.listenings) = COUNT(ODS)', 'eq_expected', true, 'sql',
 $q$
 SELECT d.n, o.n, 'ODS = ' || o.n || ', DDS (listenings) = ' || d.n,
        CASE WHEN d.n = 0 AND o.n = 0 THEN 'Нет данных за период ни в ODS, ни в DDS' END
 FROM (SELECT count(*)::numeric AS n FROM dds.listenings WHERE dt BETWEEN $1 AND $2) d,
      (SELECT count(*)::numeric AS n FROM ods.music_tracks WHERE dt BETWEEN $1 AND $2) o
 $q$,
 'DDS не перезагружен после обновления ODS за период (не выполнена dds.load_dds).', 90),

('DM_DDS_SUM', 'DM', 'Витрина DM согласована с DDS',
 'Сумма прослушиваний витрины (SUM(listens_cnt)) должна равняться числу фактов DDS за период.',
 'SUM(mart.listens_cnt) = COUNT(DDS.listenings)', 'eq_expected', true, 'sql',
 $q$
 SELECT COALESCE(m.s, 0), d.n,
        'витрина: сумма listens_cnt = ' || COALESCE(m.s, 0) || ', факты DDS = ' || d.n,
        CASE WHEN COALESCE(m.s, 0) = 0 AND d.n = 0 THEN 'Нет данных за период ни в витрине, ни в DDS' END
 FROM (SELECT sum(listens_cnt)::numeric AS s FROM mart.genre_city_daily WHERE dt BETWEEN $1 AND $2) m,
      (SELECT count(*)::numeric AS n FROM dds.listenings WHERE dt BETWEEN $1 AND $2) d
 $q$,
 'Витрина не пересчитана после обновления DDS (не выполнена mart.load_genre_city_daily).', 100),

-- проверки сопоставления двух СУБД выполняет Python-модуль modules/dq_checks.py (SQL: check_sql = NULL)
('DM_CROSS_COUNT', 'DM', 'Количество записей витрины: PostgreSQL = DuckDB',
 'Число строк витрины mart.genre_city_daily в исходной СУБД (PostgreSQL) и в целевой (DuckDB) за один и тот же период.',
 'COUNT(PostgreSQL) = COUNT(DuckDB)', 'eq_expected', true, 'python', NULL,
 'Перенос витрины в DuckDB не выполнен после её обновления либо выполнен за другой период (python -m modules.pipeline transfer).', 110),

('DM_CROSS_SUM', 'DM', 'Агрегат витрины SUM(listens_cnt): PostgreSQL = DuckDB',
 'Суммарное число прослушиваний витрины в исходной и целевой СУБД за один и тот же период.',
 'SUM(PostgreSQL) = SUM(DuckDB)', 'eq_expected', true, 'python', NULL,
 'Перенос витрины в DuckDB не выполнен после её обновления либо в целевой СУБД остались строки старой версии.', 120)
ON CONFLICT (check_code) DO UPDATE SET
    layer = EXCLUDED.layer, check_name = EXCLUDED.check_name, description = EXCLUDED.description,
    success_condition = EXCLUDED.success_condition, condition_type = EXCLUDED.condition_type,
    period_applicable = EXCLUDED.period_applicable, executor = EXCLUDED.executor, check_sql = EXCLUDED.check_sql,
    possible_cause = EXCLUDED.possible_cause, sort_order = EXCLUDED.sort_order;

-- ---------------------------------------------------------------------
-- Сохранение результата одной проверки (используется и SQL-раннером, и Python-модулем)
-- Период записывается только у проверок, к которым он применим.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION meta.dq_add_result(
    p_run BIGINT, p_code TEXT, p_actual NUMERIC, p_expected NUMERIC,
    p_status TEXT, p_details TEXT, p_sdt DATE, p_edt DATE)
RETURNS VOID
LANGUAGE plpgsql
AS $$
BEGIN
    INSERT INTO meta.dq_check_result
        (run_id, check_code, layer, check_name, period_start, period_end,
         actual_value, expected_value, status, details)
    SELECT p_run, d.check_code, d.layer, d.check_name,
           CASE WHEN d.period_applicable THEN p_sdt END,
           CASE WHEN d.period_applicable THEN p_edt END,
           p_actual, p_expected, p_status, p_details
    FROM meta.dq_check_def d
    WHERE d.check_code = p_code;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Неизвестная проверка: %', p_code;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION meta.dq_finish_run(p_run BIGINT)
RETURNS VOID
LANGUAGE sql
AS $$
    UPDATE meta.dq_run SET finished_at = clock_timestamp() WHERE run_id = p_run;
$$;

-- ---------------------------------------------------------------------
-- Запуск всех SQL-проверок каталога.
--   p_sdt, p_edt - период для проверок, у которых он применим (оба NULL = весь объем данных);
--   p_label      - произвольная метка запуска (для истории).
-- Возвращает run_id. Данные хранилища не изменяются.
-- Ошибка в одной проверке не прерывает остальные: она фиксируется как not_executed.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION meta.dq_run_checks(
    p_sdt DATE DEFAULT NULL, p_edt DATE DEFAULT NULL, p_label TEXT DEFAULT NULL)
RETURNS BIGINT
LANGUAGE plpgsql
AS $$
DECLARE
    v_run      BIGINT;
    rec        RECORD;
    v_from     DATE;
    v_to       DATE;
    v_actual   NUMERIC;
    v_expected NUMERIC;
    v_details  TEXT;
    v_skip     TEXT;
    v_status   TEXT;
BEGIN
    IF (p_sdt IS NULL) <> (p_edt IS NULL) OR p_sdt > p_edt THEN
        RAISE EXCEPTION 'Некорректный период: p_sdt=%, p_edt=% (задайте оба значения или ни одного)', p_sdt, p_edt;
    END IF;
    v_from := COALESCE(p_sdt, DATE '-infinity');
    v_to   := COALESCE(p_edt, DATE 'infinity');

    INSERT INTO meta.dq_run (period_start, period_end, label)
    VALUES (p_sdt, p_edt, p_label) RETURNING run_id INTO v_run;

    FOR rec IN SELECT * FROM meta.dq_check_def
               WHERE enabled AND check_sql IS NOT NULL ORDER BY sort_order
    LOOP
        v_actual := NULL; v_expected := NULL; v_details := NULL; v_skip := NULL;
        BEGIN
            EXECUTE rec.check_sql INTO v_actual, v_expected, v_details, v_skip USING v_from, v_to;

            IF v_skip IS NOT NULL THEN
                v_status := 'not_executed'; v_details := v_skip;
            ELSIF v_actual IS NULL THEN
                v_status := 'not_executed'; v_details := COALESCE(v_details, '') || ' (значение не определено)';
            ELSIF rec.condition_type = 'eq_zero' THEN
                v_status := CASE WHEN v_actual = 0 THEN 'passed' ELSE 'failed' END;
            ELSIF rec.condition_type = 'eq_expected' THEN
                IF v_expected IS NULL THEN
                    v_status := 'not_executed'; v_details := COALESCE(v_details, '') || ' (нет ожидаемого значения)';
                ELSE
                    v_status := CASE WHEN v_actual = v_expected THEN 'passed' ELSE 'failed' END;
                    IF v_status = 'failed' THEN
                        v_details := v_details || '; расхождение: ' || (v_actual - v_expected);
                    END IF;
                END IF;
            ELSE
                v_status := 'not_executed'; v_details := 'Неизвестный тип условия: ' || rec.condition_type;
            END IF;
        EXCEPTION WHEN OTHERS THEN
            v_status := 'not_executed'; v_actual := NULL; v_expected := NULL;
            v_details := 'Ошибка выполнения проверки: ' || SQLERRM;
        END;

        PERFORM meta.dq_add_result(v_run, rec.check_code, v_actual, v_expected, v_status, v_details, p_sdt, p_edt);
    END LOOP;

    PERFORM meta.dq_finish_run(v_run);
    RETURN v_run;
END;
$$;

-- ---------------------------------------------------------------------
-- Сводка по запускам. pass_rate = passed / (passed + failed) * 100;
-- если ни одна проверка не получила определённый результат, значение NULL (а не 100%).
-- Это доля пройденных ПРОВЕРОК, а не доля корректных записей в хранилище.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW meta.v_dq_run_summary AS
SELECT r.run_id, r.started_at, r.finished_at, r.label, r.period_start, r.period_end, r.initiator,
       count(c.result_id)                                          AS total,
       count(*) FILTER (WHERE c.status = 'passed')                 AS passed,
       count(*) FILTER (WHERE c.status = 'failed')                 AS failed,
       count(*) FILTER (WHERE c.status = 'not_executed')           AS not_executed,
       CASE WHEN count(*) FILTER (WHERE c.status IN ('passed', 'failed')) = 0 THEN NULL
            ELSE round(100.0 * count(*) FILTER (WHERE c.status = 'passed')
                       / count(*) FILTER (WHERE c.status IN ('passed', 'failed')), 1)
       END                                                         AS pass_rate
FROM meta.dq_run r
LEFT JOIN meta.dq_check_result c ON c.run_id = r.run_id
GROUP BY r.run_id, r.started_at, r.finished_at, r.label, r.period_start, r.period_end, r.initiator;
