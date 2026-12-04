"""Страница «Анализ и сопоставление данных» (ВОиАД, лаб. 2).
Все показатели считаются по фактическим таблицам и журналам хранилища (PostgreSQL) и витрине в DuckDB."""
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from modules import dwh_queries as dq
from modules import mart_transfer as mt
from modules.compare_utils import compare_frames, compare_metrics, js_distance, tvd

st.set_page_config(page_title="Анализ и сопоставление · music_tracks", page_icon="🧮", layout="wide")
st.title("🧮 Анализ и сопоставление данных")
st.caption("SOURCE → STAGING → ODS → DDS → витрина (PostgreSQL) → витрина (DuckDB). "
           "Показатели рассчитываются по фактическому содержимому БД и журналам `meta.*`.")


def n(x) -> str:
    return f"{int(x):,}".replace(",", " ")


@st.cache_data(ttl=300, show_spinner="Запрос к хранилищу…")
def cq(fn: str, *args):
    return getattr(dq, fn)(*args)


# ------------------------------------------------------------------ подключение и фильтры
with st.sidebar:
    st.header("Фильтры")
    if st.button("🔄 Обновить данные"):
        st.cache_data.clear()
try:
    bnd = dq.bounds()
except Exception as exc:  # noqa: BLE001
    st.error(f"Нет данных или нет подключения к PostgreSQL: {exc}")
    st.info("Запустите конвейер: `python -m modules.pipeline all` (или страница ETL), затем обновите страницу.")
    st.stop()
if bnd["lo"] is None:
    st.warning("STAGING пуст. Загрузите данные: `python -m modules.pipeline base` и `batches`.")
    st.stop()

with st.sidebar:
    rng = st.date_input("Период по атрибуту dt", value=(bnd["lo"], bnd["hi"]), min_value=bnd["lo"], max_value=bnd["hi"])
    sdt, edt = (rng[0], rng[1]) if isinstance(rng, (tuple, list)) and len(rng) == 2 else (bnd["lo"], bnd["hi"])
    sel_batches = st.multiselect("Партии загрузки (batch_id)", bnd["batches"], default=bnd["batches"])
    st.caption("`base` — исходный набор, остальные — синтетические партии. "
               "DDS и журнал качества не хранят партию — для них действует только фильтр по dt.")
if not sel_batches:
    st.warning("Выберите хотя бы одну партию.")
    st.stop()
B = tuple(sel_batches)
facts: dict = {}

# ------------------------------------------------------------------ 1. Общие показатели
st.header("1. Общие показатели состояния хранилища")
lc = cq("layer_counts", sdt, edt, B)
cols = st.columns(len(lc))
for c, (_, r) in zip(cols, lc.iterrows()):
    c.metric(r["слой"], n(r["строк"]))
src_n, stg_n, ods_n = (int(lc.set_index("слой").loc[k, "строк"]) for k in ["SOURCE", "STAGING", "ODS"])
rej_n = int(lc.set_index("слой").loc["ODS rejected (отклонено)", "строк"])
facts.update(src=src_n, stg=stg_n, ods=ods_n, rej=rej_n)

with st.expander("Последние запуски процессов загрузки (meta.load_log)", expanded=False):
    st.dataframe(cq("load_log", 40), use_container_width=True, hide_index=True)

# ------------------------------------------------------------------ 2. Слои
st.header("2. Сравнение слоёв SOURCE · STAGING · ODS")
byb = cq("layer_by_batch", sdt, edt, B)
st.dataframe(byb, use_container_width=True, hide_index=True)
same = bool((byb["source"] == byb["staging"]).all())
facts["src_eq_stg"] = same
(st.success if same else st.error)(
    "SOURCE = STAGING по каждой партии: перенос выполнен as is, строки не терялись." if same
    else "Количество строк SOURCE и STAGING различается — перенос выполнен некорректно.")

dq_rule = cq("dq_by_rule", sdt, edt)
if dq_rule.empty:
    st.warning("Журнал качества пуст: выполните `ods.load_ods` для выбранного периода.")
else:
    d = dq_rule.set_index("код")["строк"]
    g = lambda k: int(d.get(k, 0))  # noqa: E731
    steps = [("STAGING (вход)", g("STG_IN"), "absolute")] + [
        (f"− {c}", -g(c), "relative") for c in ["R4", "R3X", "R7", "R8", "R1", "R9"]] + [("ODS (выход)", g("ODS_OUT"), "total")]
    fig = go.Figure(go.Waterfall(x=[s[0] for s in steps], y=[s[1] for s in steps], measure=[s[2] for s in steps],
                                 text=[n(abs(s[1])) for s in steps], textposition="outside"))
    fig.update_layout(title="Почему число записей уменьшается: STAGING → ODS (по журналу meta.dq_log)", showlegend=False)
    st.plotly_chart(fig, use_container_width=True)
    mv = cq("mart_vs_dds", sdt, edt)
    expected = g("STG_IN") - sum(g(c) for c in ["R4", "R3X", "R7", "R8", "R1", "R9"])
    bal = pd.DataFrame([
        ("Строк получено из STAGING (журнал)", g("STG_IN")),
        ("Отклонено (R4, R3, R7, R8)", sum(g(c) for c in ["R4", "R3X", "R7", "R8"])),
        ("Удалено как дубли/старые версии (R1, R9)", g("R1") + g("R9")),
        ("Ожидаемо в ODS = вход − отклонено − дубли", expected),
        ("Фактически в ODS (таблица, весь выбранный период)", mv["ods_rows"]),
    ], columns=["Показатель баланса", "Строк"])
    st.dataframe(bal, use_container_width=True, hide_index=True)
    facts.update(balance_ok=expected == mv["ods_rows"], expected=expected, removed=g("R1") + g("R9"),
                 rejected_log=sum(g(c) for c in ["R4", "R3X", "R7", "R8"]))
    (st.success if facts["balance_ok"] else st.error)(
        "Баланс сходится: каждая «потерянная» строка объяснена правилом очистки." if facts["balance_ok"]
        else "Баланс не сходится: журнал качества не соответствует содержимому ODS (возможно, ODS загружен не за весь период).")
    st.caption("Строки R2, R3, R5, R6 не удаляются, а **исправляются** — они учитываются в разделе «Качество данных».")

st.subheader("Объёмы по атрибуту dt")
bydt = cq("layer_by_dt", sdt, edt, B)
c1, c2 = st.columns([3, 1])
layers_sel = c1.multiselect("Слои на графике", sorted(bydt["слой"].unique()),
                            default=[x for x in ["STAGING", "ODS", "ODS rejected"] if x in set(bydt["слой"])])
log_y = c2.checkbox("Логарифмическая шкала", value=False)
fig = px.line(bydt[bydt["слой"].isin(layers_sel)], x="dt", y="строк", color="слой", markers=True, log_y=log_y,
              title="Число записей по dt")
st.plotly_chart(fig, use_container_width=True)
piv = bydt.pivot_table(index="dt", columns="слой", values="строк", aggfunc="sum").fillna(0)
if {"STAGING", "ODS"} <= set(piv.columns):
    loss = ((1 - piv["ODS"] / piv["STAGING"]) * 100).rename("потери при очистке, %").reset_index()
    st.plotly_chart(px.bar(loss, x="dt", y="потери при очистке, %", title="Доля записей, не попавших в ODS (по dt)"),
                    use_container_width=True)

# ------------------------------------------------------------------ 3. Качество до / после
st.header("3. Качество данных до и после очистки")
qb = cq("quality_metrics", "STAGING", sdt, edt, B)
qa = cq("quality_metrics", "ODS", sdt, edt, B)
qq = pd.concat([qb.assign(слой="STAGING (до)"), qa.assign(слой="ODS (после)")])
qq_p = qq[qq["тип"] == "проблема"]
view = st.radio("Показать", ["строк", "доля, %"], horizontal=True)
st.plotly_chart(px.bar(qq_p, y="проблема", x=view, color="слой", barmode="group", orientation="h",
                       title="Проблемы качества: до и после очистки (по фактическим таблицам)", height=520),
                use_container_width=True)
tab = (qb[qb["тип"] == "проблема"][["проблема", "строк"]].rename(columns={"строк": "STAGING (до)"})
       .merge(qa[qa["тип"] == "проблема"][["проблема", "строк"]].rename(columns={"строк": "ODS (после)"}), on="проблема"))
tab["устранено"] = tab["STAGING (до)"] - tab["ODS (после)"]
st.dataframe(tab, use_container_width=True, hide_index=True)
facts.update(prob_before=int(tab["STAGING (до)"].sum()), prob_after=int(tab["ODS (после)"].sum()))

st.subheader("Что именно сделал алгоритм очистки (журнал meta.dq_log)")
if not dq_rule.empty:
    st.dataframe(dq_rule, use_container_width=True, hide_index=True)
    act = dq_rule[dq_rule["действие"].isin(["rejected", "removed", "fixed"])]
    st.plotly_chart(px.bar(act, x="код", y="строк", color="действие", text="строк",
                           title="Затронуто строк по правилам (rejected — отклонено, removed — дубли, fixed — исправлено)"),
                    use_container_width=True)
    dd = cq("dq_by_dt", sdt, edt)
    rules_sel = st.multiselect("Правила на графике по dt", sorted(dd["код"].unique()), default=["R1", "R4", "R9"])
    st.plotly_chart(px.bar(dd[dd["код"].isin(rules_sel)], x="dt", y="строк", color="код", title="Срабатывания правил по dt"),
                    use_container_width=True)
    st.caption("Одна строка может попасть под несколько правил исправления (например, R2 и R5), поэтому "
               "сумма «fixed» не равна числу изменённых строк.")
st.subheader("Отклонённые записи (ods.music_tracks_rejected)")
reasons = ["все"] + ["R4", "R3X", "R7", "R8"]
rs = st.selectbox("Причина отклонения", reasons)
st.dataframe(cq("rejected_sample", sdt, edt, B, None if rs == "все" else rs, 30), use_container_width=True, hide_index=True)

# ------------------------------------------------------------------ 4. Исходные и синтетические данные
st.header("4. Исходный набор и синтетические данные")
base_b = tuple(b for b in B if b == "base")
syn_b = tuple(b for b in B if b != "base")
if not base_b or not syn_b:
    st.info("Для сравнения выберите в фильтре партию `base` и хотя бы одну синтетическую партию.")
else:
    lay = st.radio("Слой для сравнения", ["STAGING", "ODS"], horizontal=True,
                   help="STAGING — данные как пришли (видны внесённые проблемы), ODS — после очистки")
    prof_a, prof_b = cq("profile", lay, sdt, edt, base_b), cq("profile", lay, sdt, edt, syn_b)
    labels = {"rows": "Записей", "users": "Уникальных пользователей", "tracks": "Уникальных названий треков",
              "artists": "Уникальных исполнителей", "genres": "Уникальных жанров", "cities": "Городов",
              "avg_track_len": "Средняя длина названия трека", "null_track": "Пропуск трека, %",
              "no_artist": "Нет исполнителя (NULL/unknown), %", "no_genre": "Нет жанра (NULL/unknown), %"}
    pt = pd.DataFrame({"показатель": list(labels.values()),
                       "исходные (base)": [round(prof_a[k], 2) for k in labels],
                       "синтетические": [round(prof_b[k], 2) for k in labels]})
    st.dataframe(pt, use_container_width=True, hide_index=True)

    fk = st.selectbox("Признак для сравнения распределений", list(dq.FEATURES), format_func=lambda k: dq.FEATURES[k][0])
    topn = st.slider("Top-N значений", 5, 40, 12)
    fa, fb = cq("feature_counts", lay, fk, sdt, edt, base_b), cq("feature_counts", lay, fk, sdt, edt, syn_b)
    t, j = tvd(fa, fb), js_distance(fa, fb)
    facts[f"tvd_{fk}"] = t
    m1, m2 = st.columns(2)
    m1.metric("TVD (полное отклонение распределений)", f"{t:.3f}", help="0 — совпадают, 1 — не пересекаются")
    m2.metric("Расстояние Йенсена–Шеннона", f"{j:.3f}")
    al = pd.DataFrame({"исходные": fa / fa.sum(), "синтетические": fb / fb.sum()}).fillna(0)
    if dq.FEATURES[fk][2] == "num" or fk == "hour":
        al.index = pd.to_numeric(al.index, errors="coerce")
        al = al.sort_index()
        figd = px.line(al.reset_index(names="значение").melt("значение", var_name="набор", value_name="доля"),
                       x="значение", y="доля", color="набор", title=f"Распределение: {dq.FEATURES[fk][0]}")
    else:
        top = (al.max(axis=1)).sort_values(ascending=False).head(topn).index
        figd = px.bar(al.loc[top].reset_index(names="значение").melt("значение", var_name="набор", value_name="доля"),
                      x="значение", y="доля", color="набор", barmode="group", title=f"Top-{topn}: {dq.FEATURES[fk][0]} (доли)")
    st.plotly_chart(figd, use_container_width=True)

    st.subheader("Аномальные значения в сравниваемых наборах")
    qa1, qa2 = cq("quality_metrics", lay, sdt, edt, base_b), cq("quality_metrics", lay, sdt, edt, syn_b)
    an = qa1[qa1["тип"] == "проблема"][["проблема", "доля, %"]].rename(columns={"доля, %": "base, %"}).merge(
        qa2[qa2["тип"] == "проблема"][["проблема", "доля, %"]].rename(columns={"доля, %": "синтетика, %"}), on="проблема")
    st.dataframe(an, use_container_width=True, hide_index=True)
    st.caption("Синтетика намеренно содержит проблемы качества (уровень задаётся генератором); "
               "после очистки (слой ODS) доли должны стремиться к нулю у обоих наборов.")

# ------------------------------------------------------------------ 5. DDS и витрина
st.header("5. Слой DDS и аналитическая витрина")
cA, cB = st.columns([1, 2])
with cA:
    dt_tbl = cq("dds_tables")
    st.dataframe(dt_tbl, use_container_width=True, hide_index=True)
with cB:
    mv = cq("mart_vs_dds", sdt, edt)
    x1, x2, x3 = st.columns(3)
    x1.metric("ODS (строк)", n(mv["ods_rows"]))
    x2.metric("DDS listenings (фактов)", n(mv["dds_facts"]))
    x3.metric("Витрина: Σ listens_cnt", n(mv["mart_listens"]))
    st.caption("Размеры измерений (tracks, artists, users…) не обязаны совпадать с числом записей ODS: это справочники "
               "уникальных сущностей. Совпадать должны только факты DDS с ODS (одно прослушивание = одна строка) "
               "и сумма прослушиваний витрины с числом фактов.")
facts.update(dds_ok=mv["dds_facts"] == mv["ods_rows"], mart_ok=mv["mart_listens"] == mv["dds_facts"], dds=mv["dds_facts"])
(st.success if facts["dds_ok"] else st.warning)(
    f"Факты DDS ({n(mv['dds_facts'])}) {'=' if facts['dds_ok'] else '≠'} строки ODS ({n(mv['ods_rows'])}) за выбранный период.")
(st.success if facts["mart_ok"] else st.warning)(
    f"Сумма прослушиваний витрины ({n(mv['mart_listens'])}) {'=' if facts['mart_ok'] else '≠'} числу фактов DDS ({n(mv['dds_facts'])}).")

mf = cq("mart_frame", sdt, edt)
if mf.empty:
    st.info("Витрина за выбранный период пуста. Выполните `mart.load_genre_city_daily`.")
else:
    k1, k2, k3 = st.columns(3)
    mcity = k1.selectbox("Город", sorted(mf["city_name"].unique()))
    mmeas = k2.selectbox("Показатель", ["listens_cnt", "unique_users", "unique_tracks", "evening_listens", "listen_share", "avg_listen_hour"])
    mtop = k3.slider("Сколько жанров показать", 3, 12, 6)
    sub = mf[mf["city_name"] == mcity]
    topg = sub.groupby("genre_name")["listens_cnt"].sum().nlargest(mtop).index
    st.plotly_chart(px.line(sub[sub["genre_name"].isin(topg)], x="dt", y=mmeas, color="genre_name", markers=True,
                            title=f"Витрина mart.genre_city_daily: {mmeas}, {mcity}"), use_container_width=True)
    with st.expander("Фрагмент витрины"):
        st.dataframe(mf.head(200), use_container_width=True, hide_index=True)

# ------------------------------------------------------------------ 6. Согласованность витрин
st.header("Проверка согласованности аналитических витрин")
st.markdown("Один и тот же SQL-расчёт выполняется в **PostgreSQL** (источник витрины) и **DuckDB** (целевая СУБД). "
            "Целочисленные показатели должны совпадать точно; дробные (`NUMERIC` ↔ `DOUBLE`) сравниваются с допуском.")
tol = st.select_slider("Допуск для дробных показателей (относительный)", [1e-9, 1e-7, 1e-6, 1e-4, 1e-3], value=1e-6,
                       format_func=lambda v: f"{v:g}")
ok_t, msg_t = mt.target_available()
if not ok_t:
    st.error(f"DuckDB-витрина недоступна: {msg_t}")
    st.info("Выполните `python -m modules.pipeline transfer`. "
            "Сопоставление не подменяется «ожидаемыми» значениями.")
    facts["ch"] = None
else:
    st.caption(f"Подключение: {msg_t}; таблица `{mt.TARGET_TABLE}`")
    try:
        pg_m, t_m = mt.pg_metrics(sdt, edt), mt.target_metrics(sdt, edt)
        cmp = compare_metrics(mt.METRIC_SPEC, pg_m, t_m, tol)
        st.dataframe(cmp, use_container_width=True, hide_index=True)
        pg_f, t_f = dq.mart_frame(sdt, edt), mt.target_frame(sdt, edt)
        summ, diffs = compare_frames(pg_f, t_f, tol)
        st.subheader("Построчное сопоставление (ключ: dt, город, жанр)")
        st.dataframe(summ, use_container_width=True, hide_index=True)
        if not diffs.empty:
            st.error(f"Найдено расхождений: {len(diffs)}")
            st.dataframe(diffs.head(200), use_container_width=True, hide_index=True)
        pgd = pg_f.groupby("dt")["listens_cnt"].sum().rename("PostgreSQL")
        tgd = t_f.assign(dt=pd.to_datetime(t_f["dt"]).dt.date).groupby("dt")["listens_cnt"].sum().rename("DuckDB")
        per = pd.concat([pgd, tgd], axis=1).fillna(0).astype(int)
        per["разница"] = per["DuckDB"] - per["PostgreSQL"]
        with st.expander("Сопоставление по датам (Σ listens_cnt)"):
            st.dataframe(per.reset_index(), use_container_width=True, hide_index=True)
        all_ok = cmp["Результат проверки"].str.startswith("✅").all() and diffs.empty
        facts["ch"] = {"all_ok": bool(all_ok), "metrics": len(cmp), "bad": int((~cmp["Результат проверки"].str.startswith("✅")).sum()),
                       "rows": int(len(t_f))}
        (st.success if all_ok else st.error)(
            "Витрины согласованы: все показатели и все строки совпадают." if all_ok
            else "Витрины НЕ согласованы — см. таблицу расхождений. Повторите перенос: `python -m modules.pipeline transfer`.")
    except Exception as exc:  # noqa: BLE001
        st.error(f"Не удалось сопоставить витрины: {exc}")
        facts["ch"] = None
with st.expander("Типы данных и точность в двух СУБД"):
    st.table(pd.DataFrame([
        ("dt", "DATE", "DATE"), ("city_name, genre_name", "VARCHAR(50)", "VARCHAR"),
        ("listens_cnt, evening_listens", "BIGINT", "BIGINT"), ("unique_users, unique_tracks", "INT", "INTEGER"),
        ("avg_listen_hour", "NUMERIC(6,3)", "DOUBLE (допуск при сравнении)"),
        ("listen_share", "NUMERIC(8,6)", "DOUBLE (допуск при сравнении)")],
        columns=["поле", "PostgreSQL", "DuckDB"]))
chk = cq("load_log", 100)
chk = chk[chk["layer"].isin(["check", "mart_dst"])]
if not chk.empty:
    st.subheader("Журнал переносов и проверок повторной загрузки")
    st.dataframe(chk, use_container_width=True, hide_index=True)

# ------------------------------------------------------------------ 7. Выводы
st.header("Итоговые выводы")
L = []
L.append(f"- Через слои прошло **{n(facts['src'])}** строк SOURCE → **{n(facts['stg'])}** STAGING → **{n(facts['ods'])}** ODS "
         f"(отклонено {n(facts['rej'])}). Перенос SOURCE → STAGING " + ("выполнен без потерь (as is)." if facts["src_eq_stg"] else "**содержит расхождения**."))
if "balance_ok" in facts:
    L.append(f"- Уменьшение числа записей полностью объяснено журналом очистки: отклонено {n(facts['rejected_log'])}, "
             f"удалено дублей и старых версий {n(facts['removed'])}; баланс " + ("сходится." if facts["balance_ok"] else "**не сходится**."))
L.append(f"- Проблем качества (сумма по контрольным проверкам): было **{n(facts['prob_before'])}** в STAGING, стало **{n(facts['prob_after'])}** в ODS.")
tv = [v for k, v in facts.items() if k.startswith("tvd_")]
if tv:
    L.append(f"- Распределение признака «{dq.FEATURES[fk][0]}» у синтетики отличается от исходного на TVD = {tv[-1]:.3f} "
             "(чем ближе к 0, тем правдоподобнее генератор).")
L.append(f"- DDS: факты " + ("равны" if facts["dds_ok"] else "**не равны**") + " строкам ODS; витрина "
         + ("согласована" if facts["mart_ok"] else "**не согласована**") + " с фактами DDS.")
if facts.get("ch"):
    c = facts["ch"]
    L.append(f"- Перенос витрины в DuckDB ({n(c['rows'])} строк): проверено показателей — {c['metrics']}, расхождений — {c['bad']}; "
             + ("перенос корректен." if c["all_ok"] else "**перенос требует повторения.**"))
else:
    L.append("- Согласованность витрин **не подтверждена**: DuckDB-витрина недоступна или проверка не выполнена.")
st.markdown("\n".join(L))
