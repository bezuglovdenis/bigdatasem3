# Music tracks: хранилище данных + аналитическое приложение

Одно Streamlit-приложение для двух лабораторных работ:

* **ВОиАД, ЛР 1** — страница «Исследовательский анализ данных» (`pages/1_EDA.py`), проблемы качества, алгоритм очистки.
* **АБД, ЛР 1** — модуль загрузки (`modules/loader.py`, `modules/etl.py`, страница `pages/2_ETL.py`) и SQL-слои (`sql/`).
* **АБД, ЛР 2** — генератор синтетических данных (`modules/generator.py`), партии с разными периодами `dt`, журнал качества (`sql/00_meta.sql`),
  аналитическая витрина (`sql/05_mart.sql`) и её перенос в DuckDB (`modules/mart_transfer.py`), консольный оркестратор (`modules/pipeline.py`).
* **ВОиАД, ЛР 2** — страница «Анализ и сопоставление данных» (`pages/3_Analysis.py`): сравнение слоёв, качество до/после, исходные и синтетические данные,
  проверка согласованности витрин PostgreSQL ↔ DuckDB.

Набор данных: `data/music_project.csv` (65 079 прослушиваний: userID, Track, artist, genre, City, time, Day).

## Архитектура

```mermaid
flowchart LR
    CSV[music_project.csv] -->|Python: modules/loader.py, COPY| SRC[(src.music_tracks<br/>всё TEXT, as is)]
    SRC -->|stg.load_staging<br/>без параметров, as is + dt| STG[(stg.music_tracks)]
    STG -->|ods.load_ods p_sdt, p_edt<br/>очистка R1-R7| ODS[(ods.music_tracks)]
    ODS -->|dds.load_dds p_sdt, p_edt| DDS[(DDS: снежинка)]
    EDA[Streamlit: EDA] -. правила очистки .-> ODS
```

### Схема DDS («снежинка», как на доске)

```mermaid
erDiagram
    days        ||--o{ listenings   : day_id
    users       ||--o{ listenings   : user_id
    cities      ||--o{ users        : city_id
    tracks      ||--o{ listenings   : track_id
    genres      ||--o{ tracks       : genre_id
    tracks      ||--o{ performances : track_id
    artists     ||--o{ performances : artist_id
```

* **listenings** (факт): одно прослушивание — `listening_id`, `listen_time`, `track_id`, `user_id`, `day_id` + `dt` (синтетическая дата, нужна для историчности).
* **tracks → genres**, **performances** — связь «исполнитель — трек», **users → cities**, **days**.
* DDS-таблицы создаются через `DROP TABLE IF EXISTS` + `CREATE TABLE` (без `IF NOT EXISTS`), данные переносятся из ODS функцией `dds.load_dds(p_sdt, p_edt)`: удаляет факты периода, добавляет новые значения в измерения, вставляет факты и удаляет «осиротевшие» записи измерений.

## Запуск

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
createdb music_dwh                                      # PostgreSQL 13+
export DATABASE_URL=postgresql+psycopg2://postgres:postgres@localhost:5432/music_dwh
streamlit run app.py
```

Порядок в странице **ETL**: инициализация БД → загрузка CSV → `load_staging()` → `load_ods` → `load_dds`.
То же из консоли:

```bash
psql -d music_dwh -f sql/01_source_staging.sql -f sql/02_ods.sql -f sql/03_dds.sql
python -m modules.loader data/music_project.csv
psql -d music_dwh -c "SELECT stg.load_staging();" \
  -c "SELECT * FROM ods.load_ods('2026-01-05','2026-04-03');" \
  -c "SELECT * FROM dds.load_dds('2026-01-05','2026-04-03');"
psql -d music_dwh -f sql/04_checks.sql                  # проверочные запросы
```

## Синтетическая дата `dt`

В источнике даты нет. `dt` формируется в `stg.load_staging()` как технический атрибут:
13 недель с 2026-01-05, неделя выбирается по хэшу содержимого строки (дубликаты получают одну дату и схлопываются при очистке),
день недели берётся из поля `Day` (в данных только Mon/Wed/Fri) — дата не противоречит исходным значениям.
Поле переносится в ODS и используется как ключ инкрементальной загрузки.

## Правила очистки (R1–R7)

| Код | Проблема | Обработка |
|---|---|---|
| R1 | Полные дубликаты (3 826) | оставить одну запись |
| R2 | Пробелы в track/artist (32/36) | TRIM, схлопывание пробелов, '' → NULL |
| R3 | userID короче 8 символов (4 078) | LPAD нулями до 8, не-HEX исключить |
| R4 | Нет названия трека (1 231) | исключить запись |
| R5 | Нет artist (7 203) / genre (1 198) | заменить на `unknown` |
| R6 | Жанры `hip`, `электроника`, `ïîï` | `hiphop`, `electronic`, `unknown` |
| R7 | Формат времени / день недели | валидация, `TIME` |

## Структура

```
app.py · pages/1_EDA.py · pages/2_ETL.py
modules/{db,loader,etl,eda_utils}.py
sql/01_source_staging.sql · 02_ods.sql · 03_dds.sql · 04_checks.sql
data/music_project.csv
```


---

# Лабораторная работа №2

## Что добавлено

```mermaid
flowchart LR
    GEN[generator.py<br/>партии + dt + batch_id] -->|CSV data/synthetic| SRC[(src.music_tracks<br/>+ dt, batch_id)]
    CSV[music_project.csv] --> SRC
    SRC -->|stg.load_staging<br/>as is, dt = calc_dt| STG[(stg)]
    STG -->|ods.load_ods p_sdt,p_edt<br/>R1-R9, журнал| ODS[(ods + rejected)]
    ODS -->|dds.load_dds| DDS[(DDS)]
    DDS -->|mart.load_genre_city_daily| MART[(mart.genre_city_daily<br/>PostgreSQL)]
    MART -->|mart_transfer.py| CH[(DuckDB<br/>data/mart.duckdb: genre_city_daily)]
    ODS -. журнал .-> META[(meta.load_log / dq_log)]
    META --> DASH[Streamlit: Анализ и сопоставление]
    CH --> DASH
```

### Генератор (`modules/generator.py`)
* Профиль строится по исходному CSV: частоты жанров/городов/часов, каталог «трек–исполнитель–жанр», пул пользователей (город пользователя стабилен).
* Параметры: число записей, период `dt`, дни недели (по умолчанию Пн/Ср/Пт, как в источнике), seed, доли новых треков/пользователей, доли проблем качества (`QualityRates`).
* Намеренно вносятся проблемы: дубли, пропуски, потерянные нули в userID, не-HEX userID, пробелы, шум в жанрах, неверный формат времени, время вне 08:00–23:00, неверный день недели.
* `make_corrections` моделирует **изменение существующих записей**: то же событие (dt, пользователь, трек, исполнитель, время) приходит повторно с другим жанром/городом.
* Результат сохраняется в `data/synthetic/<batch_id>.csv`. Демонстрационные партии: `batch_01` (2026-04-06..05-01), `batch_02` (2026-05-04..05-29, в 2 раза больше проблем), `batch_03_fix` (исправления для периода batch_01).

### Поступление данных без пересоздания хранилища
`load_batch_to_source` добавляет партию в `src.music_tracks` (повторная загрузка той же партии заменяет её), затем `stg.load_staging()` (as is) и
`ods.load_ods` → `dds.load_dds` → `mart.load_genre_city_daily` за период партии. SRC/STG получили колонки `dt`, `batch_id` (через `ALTER ... IF NOT EXISTS`).
Для исходного файла `dt` вычисляется функцией `stg.calc_dt` (как в ЛР1), для синтетики берётся из партии.

### Новые правила очистки
| Код | Проблема | Обработка |
|---|---|---|
| R8 | Время вне 08:00–23:00 (допустимый диапазон ODS) | отклонить запись |
| R9 | Событие прислано повторно с другими атрибутами (изменение) | оставить версию с наибольшим `row_id` |

Остальные правила (R1–R7) — как в ЛР1; R3 разделено на исправление (`R3`, LPAD) и отклонение (`R3X`, не HEX).

### Журнал качества (`sql/00_meta.sql`)
* `meta.load_log` — запуск каждого процесса (SRC, STG, ODS, DDS, MART, перенос витрины, проверки идемпотентности);
* `meta.dq_log` — сколько строк затронуло каждое правило в разрезе `dt`; `meta.v_dq_latest` — последний запуск для каждого `dt`;
* `ods.music_tracks_rejected` — сами отклонённые строки с причиной.
Все цифры «исправлено/отклонено» на дашборде берутся из этих таблиц.

### Витрина `mart.genre_city_daily`
Назначение: популярность жанров по городам и дням. Гранулярность: **dt × город × жанр**. Показатели: `listens_cnt`, `unique_users`, `unique_tracks`,
`evening_listens` (с 18:00), `avg_listen_hour`, `listen_share`. Загрузка/перезагрузка: `mart.load_genre_city_daily(p_sdt, p_edt)` (delete + insert периода).
Примеры аналитических запросов — `sql/06_checks_lab2.sql`.

### Перенос в DuckDB
`modules/mart_transfer.py`: `init_ch()` создаёт БД/таблицу (`MergeTree`), `transfer_mart(p_sdt, p_edt)` удаляет период в целевой СУБД и вставляет строки
(повторный перенос безопасен). Типы: `DATE→Date`, `VARCHAR→LowCardinality(String)`, `BIGINT/INT→UInt64/UInt32`, `NUMERIC→Float64` (сравнение с допуском).

## Запуск лабораторной 2 (Windows / Linux / macOS)

Нужны: Python 3.10+ и PostgreSQL 13+. Вторая СУБД — **DuckDB** — ставится через pip (сервер не нужен).

1. В PostgreSQL создайте **одну пустую базу** `music_dwh` (всё остальное — схемы, таблицы, функции — создаст `init`):
   `psql -U postgres -c "CREATE DATABASE music_dwh;"`
2. Установка и запуск:
```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
set DATABASE_URL=postgresql+psycopg2://postgres:ПАРОЛЬ@localhost:5432/music_dwh   # PowerShell: $env:DATABASE_URL="..."; Linux: export
python -m modules.pipeline all      # init -> generate -> base -> batches -> transfer -> check -> verify
streamlit run app.py                # страница «3 Analysis»
python -m pytest -q tests
```
По шагам: `init`, `generate`, `base`, `batches`, `transfer`, `check` (идемпотентность), `verify`.
**Внимание:** `init` пересоздаёт DDS (требование ЛР1); SRC/ODS/витрина сохраняются.
Файл витрины DuckDB (`data/mart.duckdb`) открывается на время операции; не держите его открытым в другой программе во время `transfer`.

## Страница «Анализ и сопоставление данных»
Фильтры: период по `dt`, партии загрузки. Разделы: общие показатели; сравнение слоёв (водопад STAGING→ODS по журналу, баланс, динамика по `dt`);
качество до/после очистки (STAGING vs ODS по фактическим таблицам + журнал правил + отклонённые строки); исходные vs синтетические данные
(профиль, TVD/JS-расстояние, распределения, аномалии); DDS и витрина; **«Проверка согласованности аналитических витрин»**
(одинаковые SQL-расчёты в PostgreSQL и DuckDB, допуск для дробных, построчное сопоставление); итоговые выводы, формируемые из рассчитанных значений.
Запуск загрузок из интерфейса не реализован (по заданию — в ЛР 4).
