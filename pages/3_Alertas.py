"""
pages/3_Alertas.py — Alertas que mandó el bot por Telegram, con su estado actual,
el porqué (motivos agrupados por timeframe) y el track record real de ese
activo+lado, para que la explicación venga acompañada de cuánto rindió
históricamente ese tipo de alerta.

Lee alerts_state.db desde el repo remoto (la copia que commitea GitHub Actions
cada 4h), con fallback a la copia local. Solo lectura: no manda Telegram ni
escribe en la DB.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent.parent))

import pandas as pd
import requests
import streamlit as st

import alert
from alert import (
    MAX_ENTRY_SLIP_PCT,
    SIDE_LONG,
    build_alert_inline_keyboard,
    build_order_string,
    send_telegram,
)
from data_source import fetch_latest_price
from sentinel_shared import fmt_price, inject_css, pair_label, render_page_header

REMOTE_DB_URL = "https://raw.githubusercontent.com/ronaldfj/crypto-price-alerts/main/alerts_state.db"
LOCAL_DB_PATH = Path(__file__).parent.parent / "alerts_state.db"
MIN_TRACK_N = 20  # mismo umbral que BACKTEST_MIN_VERDICT_N

st.set_page_config(
    page_title="Crypto Sentinel — Alertas",
    page_icon="🪙",
    layout="wide",
    initial_sidebar_state="expanded",
)
inject_css()


# ── Datos ────────────────────────────────────────────────────────────────────

@st.cache_data(ttl=300, show_spinner=False)
def load_alerts(prefer_remote: bool) -> Tuple[pd.DataFrame, str]:
    """Devuelve (alerts_df, descripción de la fuente)."""
    db_path, source = None, ""
    if prefer_remote:
        try:
            resp = requests.get(REMOTE_DB_URL, timeout=15)
            resp.raise_for_status()
            tmp = Path(tempfile.gettempdir()) / "sentinel_alerts_remote.db"
            tmp.write_bytes(resp.content)
            db_path, source = tmp, "GitHub (main)"
        except Exception as exc:  # noqa: BLE001 — cualquier falla cae a la copia local
            source = f"local (GitHub falló: {type(exc).__name__})"
    if db_path is None:
        db_path = LOCAL_DB_PATH
        source = source or "local"

    # La copia remota es una foto fija → immutable (no necesita -wal/-shm).
    # La local se abre normal: solo hacemos SELECT.
    if db_path == LOCAL_DB_PATH:
        conn = sqlite3.connect(str(db_path))
    else:
        conn = sqlite3.connect(f"file:{db_path}?immutable=1", uri=True)
    try:
        df = pd.read_sql_query("SELECT * FROM alerts ORDER BY sent_at DESC", conn)
    finally:
        conn.close()
    return df, source


@st.cache_data(ttl=60, show_spinner=False)
def get_price(symbol: str) -> Optional[float]:
    try:
        return fetch_latest_price(symbol)
    except Exception:  # noqa: BLE001
        return None


def fmt_ts(ts: Any) -> str:
    if ts is None or pd.isna(ts):
        return "—"
    return datetime.fromtimestamp(int(ts)).strftime("%d %b %H:%M")


def fmt_age(ts: Any) -> str:
    if ts is None or pd.isna(ts):
        return "—"
    hours = (time.time() - int(ts)) / 3600
    return f"hace {hours:.0f}h" if hours < 48 else f"hace {hours / 24:.0f}d"


def group_reasons(reasons_json: Optional[str]) -> Dict[str, List[str]]:
    groups: Dict[str, List[str]] = {"1D · macro": [], "4H · setup": [], "15m · timing": [], "Ejecución / policy": []}
    try:
        reasons = json.loads(reasons_json or "[]")
    except (TypeError, ValueError):
        reasons = []
    for r in reasons:
        if r.startswith("1D:"):
            groups["1D · macro"].append(r[3:].strip())
        elif r.startswith("15m:"):
            groups["15m · timing"].append(r[4:].strip())
        elif r.startswith(("Execution gate:", "Policy:", "Modo táctico")):
            groups["Ejecución / policy"].append(r)
        else:
            groups["4H · setup"].append(r)
    return groups


OUTCOME_LABELS = {
    "TP2_HIT": "🎯 TP2",
    "TP1_HIT": "✅ TP1",
    "SL_HIT": "❌ SL",
    "INVALIDATED_EARLY": "↩️ Invalidada",
}


def outcome_label(row: pd.Series) -> str:
    vr = row.get("validation_result")
    if isinstance(vr, str) and vr:
        return OUTCOME_LABELS.get(vr, vr)
    if row.get("status") == "ACTIVE":
        return "🟢 Activa"
    return "⏳ Pendiente"


def track_record(df: pd.DataFrame) -> pd.DataFrame:
    """E[R] y tasas por símbolo+lado, solo sobre alertas resueltas con R medido."""
    res = df[(df["validation_status"] == "RESOLVED") & df["outcome_rr"].notna()].copy()
    if res.empty:
        return pd.DataFrame()
    res["tp1"] = res["validation_result"].isin(["TP1_HIT", "TP2_HIT"])
    res["sl"] = res["validation_result"] == "SL_HIT"
    res["inv"] = res["validation_result"] == "INVALIDATED_EARLY"
    out = res.groupby(["symbol", "side"]).agg(
        N=("outcome_rr", "size"),
        ER=("outcome_rr", "mean"),
        R_total=("outcome_rr", "sum"),
        pct_tp1=("tp1", "mean"),
        pct_sl=("sl", "mean"),
        pct_inv=("inv", "mean"),
    )
    return out.reset_index()


def track_line(tr: pd.DataFrame, symbol: str, side: str) -> Tuple[str, str]:
    """(texto, color) con el track record de symbol+side."""
    if tr.empty:
        return "Sin alertas resueltas todavía.", "#6c757d"
    row = tr[(tr["symbol"] == symbol) & (tr["side"] == side)]
    if row.empty:
        return f"Sin historial resuelto de {symbol} {side}: primera vez, sin evidencia.", "#6c757d"
    r = row.iloc[0]
    color = "#28a745" if r["ER"] > 0.05 else "#dc3545" if r["ER"] < -0.05 else "#fd7e14"
    txt = (
        f"{symbol} {side} históricamente: <b>N={int(r['N'])}</b>, "
        f"<b>E[R]={r['ER']:+.2f}R</b> · TP1 {r['pct_tp1']:.0%} · SL {r['pct_sl']:.0%} · "
        f"invalidadas {r['pct_inv']:.0%}"
    )
    if r["N"] < MIN_TRACK_N:
        txt += f" — <i>muestra chica (&lt;{MIN_TRACK_N}), no concluyente</i>"
    return txt, color


def live_status(row: pd.Series, price: Optional[float]) -> Tuple[str, str]:
    """Dónde está el precio hoy respecto al plan de la alerta."""
    if price is None:
        return "Precio actual no disponible", "#6c757d"
    entry, sl, tp1 = float(row["entry_price"]), float(row["stop_loss"]), row.get("tp1")
    tp1 = float(tp1) if tp1 is not None and not pd.isna(tp1) else None
    is_long = row["side"] == SIDE_LONG
    slip = (price - entry) / entry * 100
    if (is_long and price <= sl) or (not is_long and price >= sl):
        return f"Precio ya cruzó el SL ({slip:+.2f}% vs entry) — no entrar", "#dc3545"
    if tp1 is not None and ((is_long and price >= tp1) or (not is_long and price <= tp1)):
        return f"Precio ya pasó TP1 ({slip:+.2f}% vs entry) — se perdió el trade", "#dc3545"
    if abs(slip) > MAX_ENTRY_SLIP_PCT:
        return (f"Fuera de ventana: {slip:+.2f}% vs entry (máx ±{MAX_ENTRY_SLIP_PCT}%) — "
                "el R:R ya no es el de la alerta"), "#fd7e14"
    return f"Dentro de ventana: {slip:+.2f}% vs entry (máx ±{MAX_ENTRY_SLIP_PCT}%)", "#28a745"


# ── Entrar en posición (mismo mecanismo que Telegram) ────────────────────────
#
# El listener (tradingbnc-bot, en el VPS) usa el mismo bot que manda las alertas,
# y un bot no recibe sus propios mensajes: si esta página escribiera la orden como
# texto, el listener nunca la vería. Por eso se reenvía la alerta a Telegram con
# el mismo inline keyboard que arma alert.py (ENTER:/ENTER_RAW:/REJECT:), y la
# ejecución la dispara el tap en ✅ — mismo callback, mismo parse_signal, y el
# listener borra los botones tras el primer tap (sin doble ejecución).

def ensure_telegram_env() -> bool:
    """alert.py lee TELEGRAM_* del entorno al importarse (en Actions vienen de los
    secrets). Localmente Streamlit no los tiene: se toman del .env si faltan."""
    if alert.TELEGRAM_BOT_TOKEN and alert.TELEGRAM_CHAT_ID:
        return True
    env_path = Path(__file__).parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if not sep or key.startswith("#"):
                continue
            value = value.strip().strip('"').strip("'")
            if key.strip() == "TELEGRAM_BOT_TOKEN" and not alert.TELEGRAM_BOT_TOKEN:
                alert.TELEGRAM_BOT_TOKEN = value
            elif key.strip() == "TELEGRAM_CHAT_ID" and not alert.TELEGRAM_CHAT_ID:
                alert.TELEGRAM_CHAT_ID = value
    return bool(alert.TELEGRAM_BOT_TOKEN and alert.TELEGRAM_CHAT_ID)


def row_to_candidate(row: pd.Series) -> Dict[str, Any]:
    tp1 = row["tp1"] if pd.notna(row["tp1"]) else row["take_profit"]
    rm = row["risk_multiplier"] if pd.notna(row["risk_multiplier"]) else 1.0
    return {
        "symbol": row["symbol"],
        "side": row["side"],
        "entry_price": float(row["entry_price"]),
        "stop_loss": float(row["stop_loss"]),
        "tp1": float(tp1),
        "take_profit": float(row["take_profit"]),
        "risk_multiplier": float(rm),
    }


def entry_message(row: pd.Series, price: Optional[float], status_txt: str, order_str: str) -> str:
    side_icon = "🟢 LONG" if row["side"] == SIDE_LONG else "🔴 SHORT"
    now = f"{fmt_price(price)}" if price else "N/D"
    return (
        f"📲 <b>Entrada desde Inspector</b> — alerta #{int(row['id'])}\n"
        f"<b>{pair_label(row['symbol'])} · {side_icon}</b>\n\n"
        f"Entry alerta: {fmt_price(row['entry_price'])} · precio ahora: {now}\n"
        f"SL {fmt_price(row['stop_loss'])} · TP1 {fmt_price(row_to_candidate(row)['tp1'])}\n"
        f"<i>{status_txt}</i>\n\n"
        f"Orden: <code>{order_str}</code>\n"
        f"TP/SL % se aplican sobre el precio de llenado real.\n"
        f"Tocá ✅ para ejecutar o ❌ para descartar."
    )


def render_entry_button(row: pd.Series, price: Optional[float], status_txt: str, status_color: str) -> None:
    alert_id = int(row["id"])
    sent_key = f"entry_sent_{alert_id}"
    candidate = row_to_candidate(row)
    order_str = build_order_string(candidate)

    if st.session_state.get(sent_key):
        st.success("Enviada a Telegram. Confirmá con ✅ en el chat para ejecutar.")
        return

    blocked = status_color == "#dc3545"  # cruzó SL o pasó TP1: setup muerto
    if blocked:
        st.button("✅ Entrar en posición", key=f"btn_{alert_id}", disabled=True,
                  help="Bloqueado: el precio ya cruzó el SL o pasó TP1.")
        return

    needs_ack = status_color != "#28a745"  # fuera de ventana o sin precio
    ack = True
    if needs_ack:
        ack = st.checkbox("Entiendo que el precio está fuera de la ventana de entrada "
                          "(o no hay precio) y el R:R no es el de la alerta",
                          key=f"ack_{alert_id}")

    with st.popover("✅ Entrar en posición", disabled=not ack):
        st.markdown(f"Se reenvía la alerta a Telegram con los botones de siempre. "
                    f"La orden se ejecuta recién cuando tocás ✅ en el chat.\n\n`{order_str}`")
        if st.button("Enviar a Telegram", key=f"send_{alert_id}", type="primary"):
            if not ensure_telegram_env():
                st.error("Faltan TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID (entorno o .env).")
                return
            ok = send_telegram(entry_message(row, price, status_txt, order_str),
                               reply_markup=build_alert_inline_keyboard(candidate))
            if ok:
                st.session_state[sent_key] = True
                st.rerun()
            else:
                st.error("Telegram rechazó el envío — revisá la consola de Streamlit.")


# ── UI ───────────────────────────────────────────────────────────────────────

with st.sidebar:
    st.markdown("### Fuente")
    prefer_remote = st.toggle("Leer DB desde GitHub", value=True,
                              help="La DB local solo se actualiza con git pull; la de GitHub la commitea el bot cada 4h.")
    if st.button("Refrescar", width="stretch"):
        st.cache_data.clear()
        st.rerun()

with st.spinner("Cargando alertas…"):
    df, source = load_alerts(prefer_remote)

with st.sidebar:
    last = df["sent_at"].max() if not df.empty else None
    st.caption(f"Fuente: **{source}**\n\n{len(df)} alertas · última enviada {fmt_age(last)}")

render_page_header(
    "Alertas enviadas",
    "Lo que mandó el bot por Telegram: dónde entrar, por qué, si todavía vale, "
    "y cuánto rindió históricamente ese mismo activo+lado.",
)

if df.empty:
    st.info("La base no tiene alertas todavía.")
    st.stop()

tr = track_record(df)
resolved = df[(df["validation_status"] == "RESOLVED") & df["outcome_rr"].notna()]

# KPIs globales — contexto honesto antes de cualquier explicación
k1, k2, k3, k4 = st.columns(4)
k1.metric("Alertas resueltas", len(resolved))
k2.metric("E[R] global", f"{resolved['outcome_rr'].mean():+.3f}R" if len(resolved) else "—")
k3.metric("Llegaron a TP1", f"{resolved['validation_result'].isin(['TP1_HIT', 'TP2_HIT']).mean():.0%}" if len(resolved) else "—")
k4.metric("Invalidadas antes de SL/TP", f"{(resolved['validation_result'] == 'INVALIDATED_EARLY').mean():.0%}" if len(resolved) else "—")
st.caption("Los motivos de cada alerta son los chequeos que pasó el setup, no una garantía. "
           "El E[R] es lo que importa para saber si vale la pena operarla.")

# 1. Activas
st.markdown("### 🟢 Activas")
active = df[df["status"] == "ACTIVE"]
if active.empty:
    st.info("No hay alertas activas ahora. Abajo está el historial.")

for _, row in active.iterrows():
    symbol, side = row["symbol"], row["side"]
    price = get_price(symbol)
    status_txt, status_color = live_status(row, price)
    track_txt, track_color = track_line(tr, symbol, side)
    side_icon = "🟢 LONG" if side == SIDE_LONG else "🔴 SHORT"

    with st.container(border=True):
        st.markdown(f"#### {pair_label(symbol)} · {side_icon} · score {row['score']:.2f} · "
                    f"enviada {fmt_ts(row['sent_at'])} ({fmt_age(row['sent_at'])})")

        c = st.columns(6)
        c[0].metric("Entry", fmt_price(row["entry_price"]))
        c[1].metric("Stop loss", fmt_price(row["stop_loss"]))
        c[2].metric("TP1", fmt_price(row["tp1"]) if pd.notna(row["tp1"]) else "—",
                    f"{row['tp1_rr']:.2f}R" if pd.notna(row["tp1_rr"]) else None, delta_color="off")
        c[3].metric("TP2", fmt_price(row["tp2"]) if pd.notna(row["tp2"]) else "—",
                    f"{row['tp2_rr']:.2f}R" if pd.notna(row["tp2_rr"]) else None, delta_color="off")
        c[4].metric("Precio actual", fmt_price(price) if price else "N/D")
        c[5].metric("Vence", fmt_ts(row["expiry_ts"]))

        st.markdown(
            f'<div class="card" style="border-left:4px solid {status_color};padding:0.6rem 1rem;margin:0.3rem 0;">'
            f'<b>Ahora:</b> {status_txt}</div>'
            f'<div class="card" style="border-left:4px solid {track_color};padding:0.6rem 1rem;margin:0.3rem 0;">'
            f'<b>Track record:</b> {track_txt}</div>',
            unsafe_allow_html=True,
        )

        render_entry_button(row, price, status_txt, status_color)

        st.markdown("**Por qué se disparó**")
        groups = group_reasons(row["reasons_json"])
        cols = st.columns(4)
        for col, (title, items) in zip(cols, groups.items()):
            with col:
                st.markdown(f"*{title}*")
                for it in items or ["—"]:
                    st.markdown(f"- {it}")

        rm = row.get("risk_multiplier")
        risk = f" · riesgo ×{rm:.2f}" if rm is not None and pd.notna(rm) and rm != 1 else ""
        st.caption(f"ADX {row['adx']:.1f} · RSI {row['rsi']:.1f} · R:R {row['rr_ratio']:.2f}{risk} · "
                   f"régimen {row['regime']} · fib {row['fib_zone']}")

# 2. Track record por activo+lado
st.markdown("### 📊 Track record por activo y lado")
if tr.empty:
    st.info("Sin alertas resueltas todavía.")
else:
    view = tr.sort_values("ER", ascending=False).rename(columns={
        "symbol": "Activo", "side": "Lado", "ER": "E[R]", "R_total": "R total",
        "pct_tp1": "% TP1", "pct_sl": "% SL", "pct_inv": "% invalidada",
    })
    view["Muestra"] = view["N"].apply(lambda n: "OK" if n >= MIN_TRACK_N else "chica")
    st.dataframe(
        view, hide_index=True, width="stretch",
        column_config={
            "E[R]": st.column_config.NumberColumn(format="%+.3f"),
            "R total": st.column_config.NumberColumn(format="%+.2f"),
            "% TP1": st.column_config.NumberColumn(format="percent"),
            "% SL": st.column_config.NumberColumn(format="percent"),
            "% invalidada": st.column_config.NumberColumn(format="percent"),
        },
    )
    st.caption(f"R real medido por el validador del bot (incluye cierres discrecionales). "
               f"Con N<{MIN_TRACK_N} no hay evidencia suficiente para fiarse del signo.")

# 3. Historial
st.markdown("### 🗂️ Historial")
f1, f2, f3 = st.columns(3)
sym_f = f1.multiselect("Activo", sorted(df["symbol"].unique()))
side_f = f2.multiselect("Lado", sorted(df["side"].unique()))
out_f = f3.multiselect("Resultado", list(OUTCOME_LABELS.values()) + ["🟢 Activa", "⏳ Pendiente"])

hist = df.copy()
hist["Resultado"] = hist.apply(outcome_label, axis=1)
if sym_f:
    hist = hist[hist["symbol"].isin(sym_f)]
if side_f:
    hist = hist[hist["side"].isin(side_f)]
if out_f:
    hist = hist[hist["Resultado"].isin(out_f)]

table = pd.DataFrame({
    "Enviada": hist["sent_at"].apply(fmt_ts),
    "Activo": hist["symbol"],
    "Lado": hist["side"],
    "Score": hist["score"],
    "Entry": hist["entry_price"].apply(fmt_price),
    "SL": hist["stop_loss"].apply(fmt_price),
    "TP1": hist["tp1"].apply(lambda v: fmt_price(v) if pd.notna(v) else "—"),
    "Resultado": hist["Resultado"],
    "R": hist["outcome_rr"],
    "Por qué terminó": hist.apply(
        lambda r: r["invalidation_reason"] if isinstance(r["invalidation_reason"], str) and r["invalidation_reason"]
        else (r["outcome_note"] or ""), axis=1),
})
st.dataframe(
    table, hide_index=True, width="stretch", height=420,
    column_config={
        "Score": st.column_config.NumberColumn(format="%.2f"),
        "R": st.column_config.NumberColumn(format="%+.2f"),
    },
)

with st.expander("Ver el porqué de una alerta del historial"):
    options = hist.head(200)
    if options.empty:
        st.caption("Sin alertas con esos filtros.")
    else:
        labels = {int(r["id"]): f"#{int(r['id'])} · {fmt_ts(r['sent_at'])} · {r['symbol']} {r['side']} · {r['Resultado']}"
                  for _, r in options.iterrows()}
        pick = st.selectbox("Alerta", list(labels), format_func=labels.get)
        row = options[options["id"] == pick].iloc[0]
        for title, items in group_reasons(row["reasons_json"]).items():
            if items:
                st.markdown(f"**{title}**")
                for it in items:
                    st.markdown(f"- {it}")
        track_txt, _ = track_line(tr, row["symbol"], row["side"])
        st.markdown(f"**Track record:** {track_txt}", unsafe_allow_html=True)
