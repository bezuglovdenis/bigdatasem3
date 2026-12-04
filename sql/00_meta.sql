-- =====================================================================
-- 00. Служебная схема meta: журнал загрузок и журнал качества данных
-- Все показатели «исправлено / отклонено / удалено как дубль» на дашборде
-- берутся ТОЛЬКО из этих таблиц (их заполняют SQL-функции загрузки).
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS meta;

-- Справочник правил очистки (нумерация совпадает со страницей EDA)
CREATE TABLE IF NOT EXISTS meta.dq_rule (
    rule_code   TEXT PRIMARY KEY,
    action      TEXT NOT NULL,          -- input | output | rejected | fixed | removed
    rule_name   TEXT NOT NULL,
    sort_order  INT  NOT NULL
);
INSERT INTO meta.dq_rule (rule_code, action, rule_name, sort_order) VALUES
    ('STG_IN',  'input',    'Строк получено из STAGING',                                   0),
    ('R4',      'rejected', 'R4: нет названия трека',                                     10),
    ('R3X',     'rejected', 'R3: userID пустой / не HEX / длиннее 8',                     20),
    ('R7',      'rejected', 'R7: формат времени, день недели или город некорректны',      30),
    ('R8',      'rejected', 'R8: время вне допустимого диапазона 08:00-23:00',            40),
    ('R1',      'removed',  'R1: полный дубликат (оставлена одна запись)',                50),
    ('R9',      'removed',  'R9: старая версия события (оставлена последняя)',            60),
    ('R2',      'fixed',    'R2: нормализация строк (пробелы, регистр)',                  70),
    ('R3',      'fixed',    'R3: userID дополнен ведущими нулями до 8',                   80),
    ('R5',      'fixed',    'R5: пропуск artist/genre заменён на unknown',                90),
    ('R6',      'fixed',    'R6: несогласованный жанр приведён к единому виду',         100),
    ('ODS_OUT', 'output',   'Строк записано в ODS',                                      110)
ON CONFLICT (rule_code) DO UPDATE
    SET action = EXCLUDED.action, rule_name = EXCLUDED.rule_name, sort_order = EXCLUDED.sort_order;

-- Журнал запусков процессов загрузки (SRC, STG, ODS, DDS, MART, перенос витрины, проверки)
CREATE TABLE IF NOT EXISTS meta.load_log (
    run_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    layer        TEXT        NOT NULL,       -- src | stg | ods | dds | mart | mart_dst | check
    p_sdt        DATE,
    p_edt        DATE,
    batch_id     TEXT,
    rows_deleted BIGINT,
    rows_in      BIGINT,
    rows_out     BIGINT,
    status       TEXT        NOT NULL DEFAULT 'running',   -- running | ok | error | fail
    comment      TEXT,
    started_at   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    finished_at  TIMESTAMPTZ
);

-- Журнал качества: сколько строк затронуло каждое правило, в разрезе dt
CREATE TABLE IF NOT EXISTS meta.dq_log (
    log_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        BIGINT NOT NULL REFERENCES meta.load_log (run_id) ON DELETE CASCADE,
    dt            DATE   NOT NULL,
    rule_code     TEXT   NOT NULL REFERENCES meta.dq_rule (rule_code),
    rows_affected BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_dq_log_dt  ON meta.dq_log (dt);
CREATE INDEX IF NOT EXISTS ix_dq_log_run ON meta.dq_log (run_id);

-- Актуальные записи журнала: для каждого dt берётся последний запуск load_ods
CREATE OR REPLACE VIEW meta.v_dq_latest AS
SELECT d.dt, d.rule_code, r.action, r.rule_name, r.sort_order, d.rows_affected, d.run_id
FROM meta.dq_log d
JOIN meta.dq_rule r USING (rule_code)
WHERE d.run_id = (SELECT max(x.run_id) FROM meta.dq_log x WHERE x.dt = d.dt);
