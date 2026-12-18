"""Страница «Контроль качества данных» (ВОиАД, лаб. 3).
Показывает результаты автоматизированных проверок из таблицы meta.dq_check_result (создана в АБД, лаб. 3).
Логика проверок в Streamlit не дублируется: страница только читает и визуализирует сохранённые результаты."""
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from modules import dq_queries as dqq
from modules.dq_utils import (LAYERS, STATUS_COLORS, STATUS_LABELS, STATUS_ORDER, conclusions, diff_runs, fmt_value,
                              history_matrix, kpis, layer_status_table)

st.set_page_config(page_title="Контроль качества · music_tracks", page_icon="🛡️", layout="wide")
st.title("🛡️ Контроль качества данных")
st.caption("SOURCE → STAGING → ODS → DDS → DM. Результаты берутся из таблицы `meta.dq_check_result`, "
           "которую заполняет механизм автоматизированных проверок (SQL-функция `meta.dq_run_checks` и модуль `dq_checks`).")


@st.cache_data(ttl=60, show_spinner="Загрузка результатов проверок…")
def cq(fn: str, *args):
    return getattr(dqq, fn)(*args)


with st.sidebar:
    st.header("Фильтры")
    if st.button("🔄 Обновить данные"):
        st.cache_data.clear()

# ------------------------------------------------------------------ наличие данных
try:
    ready = dqq.tables_ready()
except Exception as exc:  # noqa: BLE001
    st.error(f"Нет подключения к PostgreSQL: {exc}")
    st.stop()
if not ready:
    st.warning("Таблицы контроля качества ещё не созданы.")
    st.info("Выполните: `python -m modules.pipeline dq-init`, затем `python -m modules.pipeline dq` и обновите страницу.")
    st.stop()
runs = cq("runs")
if runs.empty:
    st.info("Проверки ещё не запускались, поэтому показатели не отображаются. "
            "Запустите: `python -m modules.pipeline dq` (или сценарий `python -m modules.pipeline dq-demo`).")
    st.stop()

# ------------------------------------------------------------------ выбор запуска и фильтры
def run_label(r) -> str:
    per = "весь объём" if pd.isna(r["period_start"]) else f"{r['period_start']}..{r['period_end']}"
    return f"№{r['run_id']} · {pd.Timestamp(r['started_at']).strftime('%d.%m %H:%M')} · {r['label'] or 'без метки'} · {per}"


labels = {int(r["run_id"]): run_label(r) for _, r in runs.iterrows()}
ids = list(labels)
with st.sidebar:
    run_id = st.selectbox("Запуск проверок (история)", ids, format_func=lambda i: labels[i])
    layers_sel = st.multiselect("Слои хранилища", LAYERS, default=LAYERS)
    status_sel = st.multiselect("Статусы", STATUS_ORDER, default=STATUS_ORDER, format_func=lambda s: STATUS_LABELS[s])
    n_hist = st.slider("Запусков в истории (графики)", 3, 50, 15)

meta = runs[runs["run_id"] == run_id].iloc[0].to_dict()
full = cq("results", run_id)
cur = full[full["layer"].isin(layers_sel)]
view = cur[cur["status"].isin(status_sel)]
older = [i for i in ids if i < run_id]
prev_id = older[0] if older else None
prev = cq("results", prev_id) if prev_id else None
prev_meta = runs[runs["run_id"] == prev_id].iloc[0].to_dict() if prev_id else None

st.subheader(f"Запуск №{run_id}")
st.caption(f"{meta['label'] or 'без метки'} · начат {pd.Timestamp(meta['started_at']).strftime('%d.%m.%Y %H:%M:%S')} · "
           f"период: {'весь объём данных' if pd.isna(meta['period_start']) else str(meta['period_start']) + ' … ' + str(meta['period_end'])} · "
           f"инициатор: {meta['initiator']}")

# ------------------------------------------------------------------ 1. показатели
st.header("1. Общие показатели контроля")
k = kpis(cur)
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Выполнено проверок", k["total"])
c2.metric("✅ Пройдено", k["passed"])
c3.metric("❌ Не пройдено", k["failed"], delta=f"{k['failed']}" if k["failed"] else None, delta_color="inverse")
c4.metric("⚠️ Не выполнено", k["not_executed"])
c5.metric("Доля пройденных", f"{k['pass_rate']}%" if k["pass_rate"] is not None else "—",
          help="passed / (passed + failed). Характеризует результаты контроля, а не долю корректных записей в хранилище.")
if k["pass_rate"] is None:
    st.caption("Нет проверок с определённым результатом — доля пройденных не рассчитывается (она не равна 100%).")
else:
    st.caption(f"Доля считается среди проверок с определённым результатом ({k['determined']} из {k['total']}); "
               "проверки «не выполнена» в расчёт не входят, но успешными не считаются.")
if k["failed"]:
    st.error(f"Обнаружены нарушения качества: {k['failed']} проверок(и) не пройдено.")
elif k["not_executed"]:
    st.warning("Нарушений нет, но часть проверок не удалось выполнить — их результат неизвестен.")
elif k["total"]:
    st.success("Все проверки выбранных слоёв пройдены.")

# ------------------------------------------------------------------ 2. результаты
st.header("2. Результаты проверок")
if view.empty:
    st.info("Под выбранные фильтры результатов нет.")
else:
    disp = pd.DataFrame({
        "Слой": view["layer"], "Проверка": view["check_name"], "Статус": view["status"].map(STATUS_LABELS),
        "Факт": view["actual_value"].map(fmt_value), "Ожидание": view["expected_value"].map(fmt_value),
        "Условие успеха": view["success_condition"], "Пояснение": view["details"],
        "Период": view.apply(lambda r: "весь объём" if pd.isna(r["period_start"]) else f"{r['period_start']}…{r['period_end']}", axis=1),
    })

    def hl(row):
        bg = {STATUS_LABELS["failed"]: "#ffd6d6", STATUS_LABELS["not_executed"]: "#fff3cd"}.get(row["Статус"], "")
        return [f"background-color: {bg}; color: #111" if bg else "" for _ in row]

    st.dataframe(disp.style.apply(hl, axis=1), use_container_width=True, hide_index=True)
    st.caption("«Факт» — число нарушений либо сравниваемая величина; «Ожидание» заполняется у проверок-сравнений.")

# ------------------------------------------------------------------ 3. графики
st.header("3. Графическое представление")
g1, g2 = st.columns(2)
lt = layer_status_table(cur)
if len(lt):
    lm = lt.reset_index().melt("layer", var_name="status", value_name="проверок")
    lm["Статус"] = lm["status"].map(STATUS_LABELS)
    fig = px.bar(lm, x="layer", y="проверок", color="Статус", barmode="stack", title="Результаты по слоям хранилища",
                 color_discrete_map={STATUS_LABELS[s]: STATUS_COLORS[s] for s in STATUS_ORDER},
                 category_orders={"layer": LAYERS}, labels={"layer": "слой"})
    g1.plotly_chart(fig, use_container_width=True)
bad = cur[cur["status"] == "failed"].copy()
if len(bad):
    bad["величина нарушения"] = bad.apply(
        lambda r: float(r["actual_value"]) if r["condition_type"] == "eq_zero"
        else abs(float(r["actual_value"]) - float(r["expected_value"])), axis=1)
    fig = px.bar(bad, y="check_name", x="величина нарушения", color="layer", orientation="h", text="величина нарушения",
                 title="Величина нарушения у непройденных проверок (число строк / расхождение)")
    fig.update_layout(yaxis_title=None)
    g2.plotly_chart(fig, use_container_width=True)
else:
    g2.info("В выбранном запуске непройденных проверок нет.")

# ------------------------------------------------------------------ 4. нарушения
st.header("4. Выявленные нарушения")
if bad.empty:
    st.success("Нарушений в выбранном запуске и слоях нет.")
for _, r in bad.iterrows():
    with st.expander(f"❌ {r['layer']} · {r['check_name']}", expanded=True):
        st.markdown(f"**Что проверяется:** {r['description']}  \n**Условие успеха:** {r['success_condition']}")
        a, b = st.columns(2)
        a.metric("Фактическое значение", fmt_value(r["actual_value"]))
        b.metric("Ожидаемое значение" if pd.notna(r["expected_value"]) else "Допустимо нарушений",
                 fmt_value(r["expected_value"]) if pd.notna(r["expected_value"]) else "0")
        st.markdown(f"**Подробности:** {r['details']}  \n**Возможная причина:** {r['possible_cause']}")
ne = cur[cur["status"] == "not_executed"]
if len(ne):
    st.subheader("Проверки, которые не удалось выполнить")
    st.dataframe(ne[["layer", "check_name", "details", "possible_cause"]].rename(
        columns={"layer": "Слой", "check_name": "Проверка", "details": "Причина невыполнения", "possible_cause": "Что проверить"}),
        use_container_width=True, hide_index=True)

# ------------------------------------------------------------------ 5. история
st.header("5. История проверок по запускам")
hr = runs.head(n_hist).sort_values("run_id").copy()
hr["запуск"] = "№" + hr["run_id"].astype(str)
h1, h2 = st.columns(2)
st1 = hr.melt(id_vars=["запуск"], value_vars=STATUS_ORDER, var_name="status", value_name="проверок")
st1["Статус"] = st1["status"].map(STATUS_LABELS)
h1.plotly_chart(px.bar(st1, x="запуск", y="проверок", color="Статус", barmode="stack", title="Статусы проверок по запускам",
                       color_discrete_map={STATUS_LABELS[s]: STATUS_COLORS[s] for s in STATUS_ORDER}),
                use_container_width=True)
fig = px.line(hr, x="запуск", y="pass_rate", markers=True, title="Доля пройденных проверок, %",
              labels={"pass_rate": "доля пройденных, %"})
fig.update_yaxes(range=[0, 105])
h2.plotly_chart(fig, use_container_width=True)

hist = cq("history", n_hist)
mat = history_matrix(hist[hist["layer"].isin(layers_sel)])
if not mat.empty:
    mat = mat.reindex(columns=sorted(mat.columns))
    txt = mat.apply(lambda col: col.map(lambda v: "" if pd.isna(v) else {1.0: "пройдена", 0.5: "не выполнена", 0.0: "не пройдена"}[v]))
    fig = go.Figure(go.Heatmap(z=mat.values, x=[f"№{c}" for c in mat.columns], y=list(mat.index),
                               colorscale=[[0, STATUS_COLORS["failed"]], [0.5, STATUS_COLORS["not_executed"]],
                                           [1, STATUS_COLORS["passed"]]], zmin=0, zmax=1, showscale=False,
                               text=txt.values, texttemplate="%{text}", xgap=2, ygap=2,
                               hovertemplate="%{y}<br>запуск %{x}: %{text}<extra></extra>"))
    fig.update_layout(title="Матрица результатов: проверка × запуск", height=120 + 38 * len(mat))
    st.plotly_chart(fig, use_container_width=True)

with st.expander("Таблица запусков (meta.v_dq_run_summary)"):
    t = runs.head(n_hist).copy()
    t["период"] = t.apply(lambda r: "весь объём" if pd.isna(r["period_start"]) else f"{r['period_start']}…{r['period_end']}", axis=1)
    st.dataframe(t[["run_id", "started_at", "label", "период", "total", "passed", "failed", "not_executed", "pass_rate"]]
                 .rename(columns={"total": "всего", "passed": "пройдено", "failed": "не пройдено",
                                  "not_executed": "не выполнено", "pass_rate": "доля пройденных, %"}),
                 use_container_width=True, hide_index=True)

st.subheader("Сравнение двух запусков (до / после)")
cA, cB = st.columns(2)
a_id = cA.selectbox("Запуск «до»", ids, index=min(1, len(ids) - 1), format_func=lambda i: labels[i], key="cmp_a")
b_id = cB.selectbox("Запуск «после»", ids, index=0, format_func=lambda i: labels[i], key="cmp_b")
if a_id == b_id:
    st.info("Выберите два разных запуска.")
else:
    d = diff_runs(cq("results", a_id), cq("results", b_id))
    d = d[d["layer"].isin(layers_sel + [""])]
    show = pd.DataFrame({"Слой": d["layer"], "Проверка": d["check_name"],
                         f"№{a_id}": d["status_до"].map(STATUS_LABELS), f"№{b_id}": d["status_после"].map(STATUS_LABELS),
                         "Факт до": d["actual_value_до"].map(fmt_value), "Факт после": d["actual_value_после"].map(fmt_value),
                         "Изменение": d["изменение"]})

    def hl2(row):
        bg = {"улучшилось": "#d9f2d9", "ухудшилось": "#ffd6d6"}.get(row["Изменение"], "")
        return [f"background-color: {bg}; color: #111" if bg else "" for _ in row]

    st.dataframe(show.style.apply(hl2, axis=1), use_container_width=True, hide_index=True)

# ------------------------------------------------------------------ 6. выводы
st.header("6. Выводы о состоянии качества данных")
st.markdown("\n".join("- " + s for s in conclusions(cur, meta, prev, prev_meta)))
if len(bad):
    st.markdown("**Возможные причины выявленных нарушений:**")
    st.markdown("\n".join(f"- {r['layer']} · {r['check_name']}: {r['possible_cause']}" for _, r in bad.iterrows()))
