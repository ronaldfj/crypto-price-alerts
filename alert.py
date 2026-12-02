
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd
import requests

from data_source import fetch_klines, fetch_latest_price, symbol_to_pair
from market_regime import get_regime_context

CRYPTO_IDS = {
    "bitcoin": "BTC",
    "ethereum": "ETH",
    "polkadot": "DOT",
    "the-open-network": "TON",
    "litecoin": "LTC",
    "ripple": "XRP",
    "tron": "TRX",
    "stellar": "XLM",
    "solana": "SOL",
    "chainlink": "LINK",
    "binancecoin": "BNB",
}

ASSET_GROUPS = {
    "BTC": "Majors",
    "ETH": "Majors",
    "TON": "Layer1",
    "SOL": "Layer1",
    "DOT": "Layer1",
    "BNB": "Exchange",
    "LINK": "Infra",
    "TRX": "Payments",
    "XRP": "Payments",
    "XLM": "Payments",
    "LTC": "Legacy",
}

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
CG_API_KEY = os.getenv("COINGECKO_API_KEY", "")

DB_FILE = os.getenv("ALERT_DB_FILE", "alerts_state.db")
LEGACY_STATE_FILE = os.getenv("LEGACY_STATE_FILE", "alert_state.json")
MARKET_CONTEXT_FILE = os.getenv("MARKET_CONTEXT_FILE", "market_context.json")

MACRO_TIMEFRAME = os.getenv("MACRO_TIMEFRAME", "1D")
TRADING_TIMEFRAME = os.getenv("TRADING_TIMEFRAME", "4h")
ENTRY_TIMEFRAME = os.getenv("ENTRY_TIMEFRAME", "15min")

COOLDOWN_HOURS = int(os.getenv("COOLDOWN_HOURS", "24"))
MIN_SCORE = float(os.getenv("MIN_SCORE", "7.0"))  # OPTIMIZED: Was 6.0 → 7.5 → 7.0
MIN_RR = float(os.getenv("MIN_RR", "1.8"))        # OPTIMIZED: Was 2.0 → 1.8 (slightly relaxed)
MIN_ADX = float(os.getenv("MIN_ADX", "25.0"))     # 20→25 nov 2026: validado in/out-of-sample + vivo
# Bandas de RSI del filtro macro 1D. El piso SHORT / techo LONG bloquean tendencias fuertes
# sostenidas (RSI diario <30 durante semanas en la caída de DOT nov 2026). 0 / 100 = sin límite.
MACRO_SHORT_RSI_MIN = float(os.getenv("MACRO_SHORT_RSI_MIN", "30.0"))
MACRO_LONG_RSI_MAX = float(os.getenv("MACRO_LONG_RSI_MAX", "70.0"))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
SLEEP_BETWEEN_ASSETS = float(os.getenv("SLEEP_BETWEEN_ASSETS", "1.0"))
FIB_LOOKBACK = int(os.getenv("FIB_LOOKBACK", "55"))

# Circuit breaker: bloquea symbol+side tras N invalidaciones discrecionales
# recientes (patrón "Protections/StoplossGuard" de freqtrade). Corta el ciclo
# de re-alertar un side que sigue "mejorando" (is_material_improvement) para
# luego invalidarse de nuevo en mercado choppy — ver CLAUDE.md, observaciones
# de producción jun-jul 2026.
ENABLE_CIRCUIT_BREAKER = os.getenv("ENABLE_CIRCUIT_BREAKER", "true").lower() == "true"
CIRCUIT_BREAKER_MAX_INVALIDATIONS = int(os.getenv("CIRCUIT_BREAKER_MAX_INVALIDATIONS", "3"))
CIRCUIT_BREAKER_WINDOW_HOURS = int(os.getenv("CIRCUIT_BREAKER_WINDOW_HOURS", "24"))

# Data-health: avisa por Telegram si un símbolo lleva N corridas seguidas sin
# datos de ningún proveedor (patrón "Pairlist" de freqtrade) — ver caso TON.
DATA_HEALTH_ALERT_THRESHOLD = int(os.getenv("DATA_HEALTH_ALERT_THRESHOLD", "3"))

ENABLE_RANKING = os.getenv("ENABLE_RANKING", "true").lower() == "true"
MAX_ALERTS_PER_RUN = int(os.getenv("MAX_ALERTS_PER_RUN", "2"))
MAX_ALERTS_PER_GROUP = int(os.getenv("MAX_ALERTS_PER_GROUP", "1"))
# Desactivado por default: daily_summary.py + su workflow (21:00 UTC) ya cubren
# el resumen "una vez al día" pedido por el usuario. Con esto en true, el bot
# mandaba un resumen extra en cada corrida (6x/día vía alert_production.yml)
# aunque no hubiera alertas, porque casi siempre hay algún candidato bloqueado.
SEND_RUN_SUMMARY = os.getenv("SEND_RUN_SUMMARY", "false").lower() == "true"

DEFAULT_ALLOWED_SIDES = os.getenv("DEFAULT_ALLOWED_SIDES", "LONG,SHORT")
ENABLE_SHORT_ALERTS = os.getenv("ENABLE_SHORT_ALERTS", "true").lower() == "true"
ALERT_FORWARD_BARS = int(os.getenv("ALERT_FORWARD_BARS", "24"))
VALIDATION_FETCH_MAX_DAYS = int(os.getenv("VALIDATION_FETCH_MAX_DAYS", "90"))
SEND_OUTCOME_UPDATES = os.getenv("SEND_OUTCOME_UPDATES", "false").lower() == "true"

# Desactivado por default: backtest walk-forward (12m, 994 señales) muestra que
# el perfil TACTICAL no generaliza (+0.289R in-sample vs -0.137R out-of-sample),
# mientras que FULL sí sostiene expectancy positiva fuera de muestra.
ENABLE_TACTICAL_ALERTS = os.getenv("ENABLE_TACTICAL_ALERTS", "false").lower() == "true"
TACTICAL_MIN_SCORE = float(os.getenv("TACTICAL_MIN_SCORE", "8.0"))
TACTICAL_MIN_TIMING_POINTS = float(os.getenv("TACTICAL_MIN_TIMING_POINTS", "3.0"))
TACTICAL_RISK_MULTIPLIER_CAP = float(os.getenv("TACTICAL_RISK_MULTIPLIER_CAP", "0.75"))

# Gates de generalización (validados por walk-forward 70/30 sobre 12m de backtest):
# RSI 35-50 y fuera de zona Fibonacci sostienen expectancy positiva out-of-sample
# para SHORT; fuera de ese rango, el out-of-sample se vuelve negativo. Solo aplica
# a SHORT porque es el único lado con muestra suficiente (887 de 994 señales).
REQUIRE_RSI_BAND_SHORT = os.getenv("REQUIRE_RSI_BAND_SHORT", "true").lower() == "true"
RSI_BAND_SHORT_MIN = float(os.getenv("RSI_BAND_SHORT_MIN", "35.0"))
RSI_BAND_SHORT_MAX = float(os.getenv("RSI_BAND_SHORT_MAX", "50.0"))
REQUIRE_FIB_OUTSIDE_SHORT = os.getenv("REQUIRE_FIB_OUTSIDE_SHORT", "true").lower() == "true"

# Gate validado por walk-forward (12m, 569 señales): entradas SHORT con
# |vwap_distance_pct| > 3.5% rinden negativo en AMBAS mitades del split
# (-0.705R in-sample, -0.266R out-sample) — no es overfitting, es consistente.
# Muestra chica (n=21/29) pero coherente con evitar entradas sobreextendidas.
REQUIRE_VWAP_PROXIMITY_SHORT = os.getenv("REQUIRE_VWAP_PROXIMITY_SHORT", "true").lower() == "true"
MAX_VWAP_DISTANCE_SHORT_PCT = float(os.getenv("MAX_VWAP_DISTANCE_SHORT_PCT", "3.5"))

# NEW: RSI Confirmation & Entry Window Gates
ENABLE_RSI_CONFIRMATION = os.getenv("ENABLE_RSI_CONFIRMATION", "true").lower() == "true"
RSI_EXTREME_THRESHOLD = float(os.getenv("RSI_EXTREME_THRESHOLD", "65.0"))  # >65 or <35
MIN_ADX_FOR_RSI_EXTREME = float(os.getenv("MIN_ADX_FOR_RSI_EXTREME", "30.0"))  # Require strong trend for extreme RSI
ALLOW_MIXED_REGIME = os.getenv("ALLOW_MIXED_REGIME", "false").lower() == "true"
ENABLE_ENTRY_WINDOW_GATE = os.getenv("ENABLE_ENTRY_WINDOW_GATE", "true").lower() == "true"
MAX_ENTRY_SLIP_PCT = float(os.getenv("MAX_ENTRY_SLIP_PCT", "2.0"))  # Max 2% slip from entry

# Capa de calidad de ejecución: evita alertas técnicamente válidas pero tardías.
ENABLE_EXECUTION_QUALITY_GATE = os.getenv("ENABLE_EXECUTION_QUALITY_GATE", "true").lower() == "true"
EXECUTION_MIN_CURRENT_RR = float(os.getenv("EXECUTION_MIN_CURRENT_RR", "1.00"))
EXECUTION_CAUTION_CURRENT_RR = float(os.getenv("EXECUTION_CAUTION_CURRENT_RR", "1.30"))

# ── Régimen adaptativo por volatilidad (Markov, bloques sin solapamiento) ────
# Clasificación informativa (state + stickiness, ver market_regime.py): segura de
# activar por default, no cambia comportamiento de alertas por sí sola. El
# AFLOJAMIENTO de filtros de entrada queda apagado por default hasta validarse
# por walk-forward en backtester.py — mismo patrón que ENABLE_TACTICAL_ALERTS,
# que se desactivó tras fallar out-of-sample. No activar en producción sin antes
# correr las 4 variantes descritas en CLAUDE.md y confirmar edge out-of-sample.
ENABLE_REGIME_DETAIL = os.getenv("ENABLE_REGIME_DETAIL", "true").lower() == "true"
REGIME_LOOKBACK = int(os.getenv("REGIME_LOOKBACK", "20"))
REGIME_BLOCK_SIZE = int(os.getenv("REGIME_BLOCK_SIZE", "20"))
REGIME_MIN_BLOCKS = int(os.getenv("REGIME_MIN_BLOCKS", "30"))
REGIME_Z_TREND = float(os.getenv("REGIME_Z_TREND", "0.8"))
REGIME_Z_DEEP = float(os.getenv("REGIME_Z_DEEP", "1.8"))
REGIME_MIN_ADX_FOR_DEEP = float(os.getenv("REGIME_MIN_ADX_FOR_DEEP", "20.0"))

# GATED — apagado por default. Solo activar si un backtest walk-forward fresco
# muestra edge out-of-sample positivo (ver sección "POR REGIME_DETAIL" del
# reporte de backtester.py).
ENABLE_REGIME_ADAPTIVE_THRESHOLDS = os.getenv("ENABLE_REGIME_ADAPTIVE_THRESHOLDS", "false").lower() == "true"
REGIME_STICKY_MIN_SCORE = float(os.getenv("REGIME_STICKY_MIN_SCORE", "0.70"))
REGIME_DEEP_LOOSEN_RSI_EXTENSION = float(os.getenv("REGIME_DEEP_LOOSEN_RSI_EXTENSION", "5.0"))
REGIME_DEEP_LOOSEN_VWAP_PCT = float(os.getenv("REGIME_DEEP_LOOSEN_VWAP_PCT", "1.5"))
REGIME_CHOP_DISABLE_BREAKOUTS = os.getenv("REGIME_CHOP_DISABLE_BREAKOUTS", "false").lower() == "true"
EXECUTION_CAUTION_TP1_PROGRESS = float(os.getenv("EXECUTION_CAUTION_TP1_PROGRESS", "0.25"))
EXECUTION_MAX_TP1_PROGRESS = float(os.getenv("EXECUTION_MAX_TP1_PROGRESS", "0.45"))
EXECUTION_HARD_MAX_TP1_PROGRESS = float(os.getenv("EXECUTION_HARD_MAX_TP1_PROGRESS", "0.60"))
EXECUTION_HIGH_CAUTION_MAX_PROGRESS = float(os.getenv("EXECUTION_HIGH_CAUTION_MAX_PROGRESS", "0.30"))
EXECUTION_TACTICAL_RISK_CAP = float(os.getenv("EXECUTION_TACTICAL_RISK_CAP", "0.65"))


# ── Position sizing basado en riesgo fijo por trade ──────────────────────────
# RISK_PER_TRADE_USD: USD que estás dispuesto a perder si el SL se activa.
# La cantidad se calcula como:
#   cantidad = (RISK_PER_TRADE_USD × risk_multiplier) / distancia_sl_usd
# Ejemplo: risk=50, entry=95000, stop=91200, rm=0.90
#   cantidad = (50 × 0.90) / (95000 - 91200) = 0.01184 BTC
RISK_PER_TRADE_USD = float(os.getenv("RISK_PER_TRADE_USD", "50.0"))

SIDE_LONG = "LONG"
SIDE_SHORT = "SHORT"
VALID_SIDES = (SIDE_LONG, SIDE_SHORT)

ACTIVE = "ACTIVE"
INVALIDATED = "INVALIDATED"
EXPIRED = "EXPIRED"
CLOSED = "CLOSED"

VALIDATION_PENDING = "PENDING"
VALIDATION_RESOLVED = "RESOLVED"


def _compute_qty(entry: float, stop_loss: float, risk_multiplier: float) -> str:
    """
    Calcula la cantidad de moneda base usando riesgo fijo en USD:

        cantidad = (RISK_PER_TRADE_USD × risk_multiplier) / |entry - stop_loss|

    Formateado sin notación científica, sin ceros finales.
    """
    distancia_sl = abs(entry - stop_loss)
    if distancia_sl <= 0:
        return "0"
    riesgo_ajustado = RISK_PER_TRADE_USD * max(risk_multiplier, 0.01)
    qty = riesgo_ajustado / distancia_sl
    # Precisión adaptativa: más decimales para precios altos (BTC), menos para alts baratas
    if entry >= 1000:
        formatted = f"{qty:.5f}"
    elif entry >= 1:
        formatted = f"{qty:.4f}"
    else:
        formatted = f"{qty:.2f}"
    return formatted.rstrip("0").rstrip(".")


def estimate_qty(price: float, risk_multiplier: float = 1.0) -> str:
    if price <= 0 or risk_multiplier <= 0:
        return "0"
    qty = risk_multiplier / price
    if price >= 1000:
        return f"{qty:.6f}"
    if price >= 1:
        return f"{qty:.4f}"
    if price < 0.01:
        return f"{qty:.0f}"
    return f"{qty:.2f}"


def build_order_string(candidate: Dict[str, Any]) -> str:
    """
    String de orden exacto que parse_signal espera:
        LONG BTCUSDT 0.01184 4.11% TP 4.00% SL

    - Cantidad calculada por riesgo fijo: RISK_PER_TRADE_USD × risk_multiplier / distancia_SL
    - TP usa tp1 (objetivo parcial, el más conservador)
    - SL usa stop_loss
    - Porcentajes relativos al entry_price
    """
    side      = candidate["side"]
    symbol    = candidate["symbol"]
    usdt_pair = symbol if symbol.endswith("USDT") else f"{symbol}USDT"

    entry     = float(candidate["entry_price"])
    stop      = float(candidate["stop_loss"])
    tp1       = float(candidate.get("tp1", candidate["take_profit"]))
    risk_mult = float(candidate.get("risk_multiplier", 1.0))

    if entry <= 0:
        return ""

    tp_pct = abs((tp1  - entry) / entry * 100)
    sl_pct = abs((stop - entry) / entry * 100)
    tp_str = f"{max(tp_pct, 0.01):.2f}"
    sl_str = f"{max(sl_pct, 0.01):.2f}"
    qty_str = _compute_qty(entry, stop, risk_mult)

    return f"{side} {usdt_pair} {qty_str} {tp_str}% TP {sl_str}% SL"


def build_alert_inline_keyboard(candidate: Dict[str, Any]) -> Dict[str, Any]:
    """
    InlineKeyboardMarkup con botones de acción.

    callback_data:
        "ENTER:<order_string>"    → listener llama parse_signal directamente
        "REJECT:<symbol>|<side>"  → listener registra rechazo

    Fallback si supera 64 bytes: "ENTER_RAW:<sym>|<side>|<entry>|<stop>|<tp1>|<rm>"
    El listener reconstruye qty con: (RISK_PER_TRADE_USD × rm) / |entry - stop|
    """
    order_str   = build_order_string(candidate)
    enter_data  = f"ENTER:{order_str}"
    reject_data = f"REJECT:{candidate['symbol']}|{candidate['side']}"

    if len(enter_data.encode()) > 64:
        sym   = candidate["symbol"]
        side  = candidate["side"]
        entry = f"{candidate['entry_price']:.6g}"
        stop  = f"{candidate['stop_loss']:.6g}"
        tp1   = f"{candidate.get('tp1', candidate['take_profit']):.6g}"
        rm    = f"{candidate.get('risk_multiplier', 1.0):.2f}"
        enter_data = f"ENTER_RAW:{sym}|{side}|{entry}|{stop}|{tp1}|{rm}"

    return {
        "inline_keyboard": [
            [
                {"text": "✅ Entrar en posición", "callback_data": enter_data},
                {"text": "❌ Rechazar",           "callback_data": reject_data},
            ]
        ]
    }


def send_telegram(message: str, reply_markup: Optional[Dict[str, Any]] = None) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️ Telegram no configurado. Se omite el envío.")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload: Dict[str, Any] = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup

    try:
        response = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        if response.status_code != 200:
            print(f"⚠️ Telegram respondió {response.status_code}: {response.text[:300]}")
            return False
        body = response.json()
        if not body.get("ok", False):
            print(f"⚠️ Telegram rechazó el mensaje: {str(body)[:300]}")
            return False
        return True
    except Exception as exc:
        print(f"❌ Error enviando a Telegram: {exc}")
        return False


# ── Persistencia SQLite ───────────────────────────────────────────────────────
def get_db_connection(db_file: str = DB_FILE) -> sqlite3.Connection:
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    # FIX: sin busy_timeout, dos workflows de GitHub Actions corriendo alert.py en paralelo
    # sobre el mismo archivo pueden chocar con "database is locked" de inmediato.
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


def _alerts_extra_columns() -> Dict[str, str]:
    return {
        "tp1": "REAL",
        "tp2": "REAL",
        "tp1_rr": "REAL",
        "tp2_rr": "REAL",
        "move_to_be_rr": "REAL",
        "breakeven_trigger": "REAL",
        "risk_multiplier": "REAL",
        "expiry_ts": "INTEGER",
        "validation_status": f"TEXT NOT NULL DEFAULT '{VALIDATION_PENDING}'",
        "validation_result": "TEXT",
        "validated_at": "INTEGER",
        "outcome_price": "REAL",
        "outcome_rr": "REAL",
        "bars_to_outcome": "INTEGER",
        "tp1_hit": "INTEGER NOT NULL DEFAULT 0",
        "tp2_hit": "INTEGER NOT NULL DEFAULT 0",
        "close_at_expiry": "REAL",
        "outcome_note": "TEXT",
        "validation_notified_at": "INTEGER",
    }


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            cg_id TEXT NOT NULL,
            side TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            setup_key TEXT NOT NULL,
            setup_hash TEXT NOT NULL,
            regime TEXT NOT NULL,
            rsi_bucket TEXT NOT NULL,
            fib_zone TEXT NOT NULL,
            price_bucket TEXT NOT NULL,
            candle_ts INTEGER NOT NULL,
            entry_price REAL NOT NULL,
            stop_loss REAL NOT NULL,
            take_profit REAL NOT NULL,
            rr_ratio REAL NOT NULL,
            score REAL NOT NULL,
            adx REAL NOT NULL,
            rsi REAL NOT NULL,
            atr REAL NOT NULL,
            reasons_json TEXT NOT NULL,
            invalidation_reason TEXT,
            status TEXT NOT NULL DEFAULT '{ACTIVE}',
            sent_at INTEGER NOT NULL,
            invalidated_at INTEGER,
            improved_from_alert_id INTEGER
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_alerts_symbol_side_timeframe
        ON alerts(symbol, side, timeframe, status, sent_at)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_alerts_setup_hash
        ON alerts(setup_hash, status, sent_at)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS legacy_symbol_cooldowns (
            symbol TEXT PRIMARY KEY,
            sent_at INTEGER NOT NULL
        )
        """
    )
    _migrate_alerts_table(conn)
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_alerts_validation
        ON alerts(validation_status, status, symbol, sent_at)
        """
    )
    conn.commit()


def _migrate_alerts_table(conn: sqlite3.Connection) -> None:
    existing = {
        row["name"] for row in conn.execute("PRAGMA table_info(alerts)").fetchall()
    }
    for col_name, ddl in _alerts_extra_columns().items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE alerts ADD COLUMN {col_name} {ddl}")

    tf_seconds = timeframe_to_seconds(TRADING_TIMEFRAME)
    conn.execute(
        """
        UPDATE alerts
        SET expiry_ts = COALESCE(expiry_ts, candle_ts + ?),
            validation_status = COALESCE(validation_status, ?)
        """,
        (ALERT_FORWARD_BARS * tf_seconds, VALIDATION_PENDING),
    )
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def _data_health_key(symbol: str) -> str:
    return f"data_health:{symbol}"


def record_data_health_failure(conn: sqlite3.Connection, symbol: str, now_ts: int) -> Tuple[int, bool]:
    """Registra una corrida sin datos para `symbol`. Devuelve (corridas seguidas,
    si corresponde avisar por Telegram ahora). Solo avisa una vez al cruzar el
    umbral, y no vuelve a avisar hasta 7 días después (o hasta que se recupere)."""
    state = json.loads(get_meta(conn, _data_health_key(symbol), "{}") or "{}")
    consecutive = state.get("consecutive_failures", 0) + 1
    alerted_at = state.get("alerted_at")
    should_alert = consecutive >= DATA_HEALTH_ALERT_THRESHOLD and (
        alerted_at is None or now_ts - alerted_at > 7 * 24 * 3600
    )
    state["consecutive_failures"] = consecutive
    state["last_failure_at"] = now_ts
    if should_alert:
        state["alerted_at"] = now_ts
    set_meta(conn, _data_health_key(symbol), json.dumps(state))
    return consecutive, should_alert


def record_data_health_success(conn: sqlite3.Connection, symbol: str, now_ts: int) -> None:
    set_meta(conn, _data_health_key(symbol), json.dumps({
        "consecutive_failures": 0,
        "last_success_at": now_ts,
    }))


def import_legacy_state_if_needed(conn: sqlite3.Connection) -> None:
    if get_meta(conn, "legacy_import_done", "0") == "1":
        return

    legacy_path = Path(LEGACY_STATE_FILE)
    if not legacy_path.exists():
        set_meta(conn, "legacy_import_done", "1")
        return

    try:
        legacy_data = json.loads(legacy_path.read_text())
        imported = 0
        for symbol, raw_ts in legacy_data.items():
            if not isinstance(symbol, str) or not isinstance(raw_ts, (int, float)):
                continue
            conn.execute(
                "INSERT INTO legacy_symbol_cooldowns(symbol, sent_at) VALUES(?, ?) "
                "ON CONFLICT(symbol) DO UPDATE SET sent_at = excluded.sent_at",
                (symbol, int(raw_ts)),
            )
            imported += 1
        conn.commit()
        print(f"📦 Migración legacy completada: {imported} cooldowns importados.")
    except Exception as exc:
        print(f"⚠️ No se pudo migrar {LEGACY_STATE_FILE}: {exc}")
    finally:
        set_meta(conn, "legacy_import_done", "1")


# ── Contexto manual ───────────────────────────────────────────────────────────
def load_market_context(path: str = MARKET_CONTEXT_FILE) -> Dict[str, Any]:
    context_path = Path(path)
    if not context_path.exists():
        return {}
    try:
        raw = json.loads(context_path.read_text())
        return raw if isinstance(raw, dict) else {}
    except Exception as exc:
        print(f"⚠️ No se pudo leer {path}: {exc}")
        return {}


def fetch_btc_dominance() -> Optional[float]:
    url = "https://api.coingecko.com/api/v3/global"
    headers = {"accept": "application/json"}
    if CG_API_KEY:
        headers["x-cg-demo-api-key"] = CG_API_KEY
    try:
        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        if r.status_code == 200:
            pct = r.json().get("data", {}).get("market_cap_percentage", {}).get("btc")
            return round(float(pct), 1) if pct else None
    except Exception:
        pass
    return None


def normalize_context(context: Dict[str, Any], symbol: str) -> Dict[str, Any]:
    merged: Dict[str, Any] = {}
    global_ctx = context.get("GLOBAL", {})
    asset_ctx = context.get(symbol, {})
    if isinstance(global_ctx, dict):
        merged.update(global_ctx)
    if isinstance(asset_ctx, dict):
        merged.update(asset_ctx)
    return merged


# ── Indicadores ───────────────────────────────────────────────────────────────
def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["Close"].shift(1)
    tr = pd.concat(
        [
            df["High"] - df["Low"],
            (df["High"] - prev_close).abs(),
            (df["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def compute_adx(df: pd.DataFrame, period: int = 14) -> Tuple[pd.Series, pd.Series, pd.Series]:
    up_move = df["High"].diff()
    down_move = -df["Low"].diff()

    plus_dm = pd.Series(
        [up if (up > down and up > 0) else 0.0 for up, down in zip(up_move.fillna(0), down_move.fillna(0))],
        index=df.index,
    )
    minus_dm = pd.Series(
        [down if (down > up and down > 0) else 0.0 for up, down in zip(up_move.fillna(0), down_move.fillna(0))],
        index=df.index,
    )

    atr = compute_atr(df, period)
    plus_di = 100 * (plus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr.replace(0, 1e-9))
    minus_di = 100 * (minus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr.replace(0, 1e-9))
    dx = 100 * ((plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9))
    adx = dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    return adx, plus_di, minus_di


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    work = df.copy()
    work["ema20"] = work["Close"].ewm(span=20, adjust=False).mean()
    work["ema50"] = work["Close"].ewm(span=50, adjust=False).mean()
    work["ema200"] = work["Close"].ewm(span=200, adjust=False).mean()
    work["rsi"] = compute_rsi(work["Close"], 14)
    work["atr"] = compute_atr(work, 14)
    work["adx"], work["plus_di"], work["minus_di"] = compute_adx(work, 14)
    return work.dropna().reset_index(drop=True)


def fibonacci_context(df: pd.DataFrame, lookback: int = FIB_LOOKBACK) -> Dict[str, Any]:
    recent = df.tail(lookback).copy()
    swing_low = float(recent["Low"].min())
    swing_high = float(recent["High"].max())
    close = float(recent.iloc[-1]["Close"])

    amplitude = max(swing_high - swing_low, 1e-9)
    retracement = (swing_high - close) / amplitude
    retracement = max(0.0, min(1.0, retracement))

    pullback_from_low = (close - swing_low) / amplitude
    pullback_from_low = max(0.0, min(1.0, pullback_from_low))

    return {
        "swing_low": swing_low,
        "swing_high": swing_high,
        "retracement": retracement,
        "pullback_from_low": pullback_from_low,
        "fib_382": swing_high - amplitude * 0.382,
        "fib_500": swing_high - amplitude * 0.500,
        "fib_618": swing_high - amplitude * 0.618,
        "fib_786": swing_high - amplitude * 0.786,
        "fib_from_low_382": swing_low + amplitude * 0.382,
        "fib_from_low_500": swing_low + amplitude * 0.500,
        "fib_from_low_618": swing_low + amplitude * 0.618,
        "fib_from_low_786": swing_low + amplitude * 0.786,
        "amplitude": amplitude,
    }


def compute_vwap_proximity(df: pd.DataFrame, lookback: int = 20) -> Dict[str, Any]:
    recent = df.tail(lookback).copy()
    typical_price = (recent["High"] + recent["Low"] + recent["Close"]) / 3
    candle_range = (recent["High"] - recent["Low"]).clip(lower=1e-9)
    vwap = (typical_price * candle_range).sum() / candle_range.sum()
    close = float(recent.iloc[-1]["Close"])
    distance_pct = (close - vwap) / vwap * 100

    return {
        "vwap": round(float(vwap), 6),
        "distance_pct": round(distance_pct, 2),
        "above_vwap": close > vwap,
    }


def compute_volume_momentum(df: pd.DataFrame, lookback: int = 10) -> Dict[str, Any]:
    recent = df.tail(lookback).copy()

    has_real_volume = (
        "Volume" in recent.columns
        and recent["Volume"].notna().sum() >= max(4, len(recent) // 2)
    )

    if has_real_volume:
        vol_series = recent["Volume"].fillna(0.0)
        avg_vol = float(vol_series.mean())
        last_3_avg = float(vol_series.tail(3).mean())
        volume_source = "real"
    else:
        vol_series = recent["High"] - recent["Low"]
        avg_vol = float(vol_series.mean())
        last_3_avg = float(vol_series.tail(3).mean())
        volume_source = "proxy"

    relative_volume = last_3_avg / max(avg_vol, 1e-9)

    if len(recent) >= 4:
        last_close = float(recent.iloc[-1]["Close"])
        ref_close = float(recent.iloc[-4]["Close"])
        price_up = last_close > ref_close
        price_down = last_close < ref_close
    else:
        price_up = False
        price_down = False

    vol_declining = last_3_avg < avg_vol * 0.85

    return {
        "relative_volume": round(relative_volume, 2),
        "divergence_up": price_up and vol_declining,
        "divergence_down": price_down and vol_declining,
        "strong_momentum": relative_volume >= 1.15,
        "volume_source": volume_source,
        "price_up": price_up,
        "price_down": price_down,
    }


def get_regime(row: pd.Series) -> str:
    ema20 = float(row["ema20"])
    ema50 = float(row["ema50"])
    ema200 = float(row["ema200"])
    if ema20 > ema50 > ema200:
        return "BULL_STACK"
    if ema20 < ema50 < ema200:
        return "BEAR_STACK"
    return "MIXED"


_REGIME_CONTEXT_OFF = {"regime_detail": None, "stickiness_score": 0.0, "regime_confidence": "OFF", "n_blocks": 0}


def _regime_context_or_fallback(work: pd.DataFrame, symbol: str, timeframe: str) -> Dict[str, Any]:
    """Envuelve get_regime_context() en try/except: un bug en market_regime.py
    nunca debe tumbar una evaluación real de alertas con capital en riesgo."""
    if not ENABLE_REGIME_DETAIL:
        return dict(_REGIME_CONTEXT_OFF)
    try:
        return get_regime_context(
            work,
            lookback=REGIME_LOOKBACK,
            block_size=REGIME_BLOCK_SIZE,
            min_blocks=REGIME_MIN_BLOCKS,
            z_trend=REGIME_Z_TREND,
            z_deep=REGIME_Z_DEEP,
            min_adx_for_deep=REGIME_MIN_ADX_FOR_DEEP,
            cache_key=f"{symbol}:{timeframe}",
        )
    except Exception as exc:
        print(f"⚠️ {symbol}: regime_context falló ({exc}); usando fallback inerte.")
        return {"regime_detail": None, "stickiness_score": 0.0, "regime_confidence": "ERROR", "n_blocks": 0}


def rsi_bucket(rsi: float) -> str:
    base = int(max(0, min(95, math.floor(rsi / 5) * 5)))
    return f"{base:02d}-{base + 4:02d}"


def fib_zone(value: float) -> str:
    if 0.382 <= value < 0.500:
        return "0.382-0.500"
    if 0.500 <= value < 0.618:
        return "0.500-0.618"
    if 0.618 <= value <= 0.786:
        return "0.618-0.786"
    return "OUTSIDE"


def price_bucket(price: float, atr: float) -> str:
    step = max(atr * 0.75, price * 0.005, 1e-9)
    return str(int(round(price / step)))


def build_setup_key(candidate: Dict[str, Any]) -> str:
    return "|".join(
        [
            candidate["symbol"],
            candidate["side"],
            candidate["timeframe"],
            candidate["regime"],
            candidate["rsi_bucket"],
            candidate["fib_zone"],
            candidate["price_bucket"],
        ]
    )


def build_setup_hash(setup_key: str) -> str:
    return hashlib.sha256(setup_key.encode("utf-8")).hexdigest()


def asset_group(symbol: str) -> str:
    return ASSET_GROUPS.get(symbol, "Other")


def bool_icon(flag: bool) -> str:
    return "✅" if flag else "❌"


def side_icon(side: str) -> str:
    return "🟢" if side == SIDE_LONG else "🔴"


def side_word(side: str) -> str:
    return "long" if side == SIDE_LONG else "short"


def side_label(side: str) -> str:
    return "COMPRA" if side == SIDE_LONG else "VENTA"


def context_float(context: Dict[str, Any], key: str, default: float) -> float:
    raw = context.get(key, default)
    try:
        value = float(raw)
        return value if math.isfinite(value) else default
    except (TypeError, ValueError):
        return default


def context_bool(context: Dict[str, Any], key: str, default: bool = False) -> bool:
    raw = context.get(key, default)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(raw)


def parse_allowed_sides(context: Dict[str, Any]) -> List[str]:
    raw = context.get("allowed_sides")
    if isinstance(raw, list):
        parsed = [str(side).upper().strip() for side in raw if str(side).upper().strip() in VALID_SIDES]
    elif isinstance(raw, str) and raw.strip():
        parsed = [part.strip().upper() for part in raw.split(",") if part.strip().upper() in VALID_SIDES]
    else:
        parsed = [part.strip().upper() for part in DEFAULT_ALLOWED_SIDES.split(",") if part.strip().upper() in VALID_SIDES]

    if not parsed:
        parsed = [SIDE_LONG]

    if ENABLE_SHORT_ALERTS and SIDE_SHORT not in parsed and not context_bool(context, "hard_block_short", False):
        parsed.append(SIDE_SHORT)

    return list(dict.fromkeys(parsed))


def timeframe_to_seconds(timeframe: str) -> int:
    tf = timeframe.strip().lower()
    mapping = {
        "15m": 15 * 60,
        "15min": 15 * 60,
        "1h": 3600,
        "4h": 4 * 3600,
        "1d": 86400,
        "1w": 7 * 86400,
    }
    return mapping.get(tf, 4 * 3600)


def binance_spot_url(symbol: str) -> Optional[str]:
    pair = symbol_to_pair(symbol)
    if not pair:
        return None
    return f"https://www.binance.com/en/trade/{pair}?type=spot"


def tradingview_url(symbol: str) -> str:
    pair = symbol_to_pair(symbol)
    if pair:
        return f"https://www.tradingview.com/chart/?symbol=BINANCE:{pair}"
    return "https://www.tradingview.com/"


def row_side_distance(candidate: Dict[str, Any]) -> float:
    if candidate["side"] == SIDE_LONG:
        return float(candidate.get("distance_to_swing_high_pct", 99.0))
    return float(candidate.get("distance_to_swing_low_pct", 99.0))


def fib_value_for_side(fib: Dict[str, Any], side: str) -> float:
    return float(fib["retracement"] if side == SIDE_LONG else fib["pullback_from_low"])


def price_near_barrier_penalty(distance_pct: float) -> Tuple[float, List[str]]:
    penalty = 0.0
    reasons: List[str] = []
    if distance_pct <= 0.8:
        penalty -= 1.25
        reasons.append(f"Precio a {distance_pct:.2f}% del nivel estructural")
    elif distance_pct <= 1.5:
        penalty -= 0.60
        reasons.append(f"Precio cerca de nivel estructural ({distance_pct:.2f}%)")
    return penalty, reasons


# ── Confirmación 1D ───────────────────────────────────────────────────────────
def evaluate_macro_confirmation(
    daily_df: pd.DataFrame,
    symbol: str,
    context: Dict[str, Any],
    side: str = SIDE_LONG,
) -> Optional[Dict[str, Any]]:
    work = add_indicators(daily_df)
    if len(work) < 210:
        print(f"⚠️ {symbol}: histórico diario insuficiente ({len(work)} velas útiles).")
        return None

    side = side.upper()
    last = work.iloc[-1]
    close = float(last["Close"])
    ema20 = float(last["ema20"])
    ema50 = float(last["ema50"])
    ema200 = float(last["ema200"])
    rsi = float(last["rsi"])
    adx = float(last["adx"])
    plus_di = float(last["plus_di"])
    minus_di = float(last["minus_di"])
    regime = get_regime(last)
    regime_ctx = _regime_context_or_fallback(work, symbol, MACRO_TIMEFRAME)

    reasons: List[str] = []
    adjustments = {"score": 0.0, "rank": 0.0}
    allowed_sides = parse_allowed_sides(context)

    caution_level = str(context.get("caution_level", "NORMAL")).upper()
    macro_regime = str(context.get("macro_regime", "UNSPECIFIED")).upper()
    macro_bias = str(context.get("macro_bias", "UNSPECIFIED")).upper()
    short_term_bias = str(context.get("short_term_bias", "UNSPECIFIED")).upper()
    note = str(context.get("note", "")).strip()
    btc_dominance = context.get("btc_dominance")
    fast_exit_mode = context_bool(context, "fast_exit_mode", False)

    if side == SIDE_LONG:
        hard_block = context_bool(context, "hard_block_long", False)
        resistance_near = context_bool(context, "long_resistance_near", False)
        resistance_label = str(context.get("long_resistance_label", "")).strip()
        support_label = str(context.get("short_support_label", "")).strip()
        tp1_rr = context_float(context, "tp1_rr", 1.0)
        tp2_rr = context_float(context, "tp2_rr", 1.8)
        max_rr = context_float(context, "max_rr_long", tp2_rr)
        move_to_be_rr = context_float(context, "move_to_be_rr", min(tp1_rr, 0.9))
        risk_multiplier = context_float(context, "risk_multiplier", 1.0)
        min_structural_room_rr = context_float(context, "min_structural_room_rr", 1.10)
        reject_distance_pct = context_float(context, "reject_if_distance_to_resistance_pct_below", 0.0)
        require_breakout_raw = context.get("require_breakout_above")
        try:
            require_breakout = float(require_breakout_raw) if require_breakout_raw is not None else None
        except (TypeError, ValueError):
            require_breakout = None

        technical_ok = (
            close > ema20
            and ema20 >= ema50
            and rsi >= 45
            and rsi <= MACRO_LONG_RSI_MAX
            and (plus_di >= minus_di or adx < 18)
        )

        if regime == "BULL_STACK":
            reasons.append("Diario con estructura alcista")
        elif technical_ok:
            reasons.append("Diario permite longs, aunque no está en pila alcista completa")
        else:
            reasons.append("Diario no confirma longs con claridad")

        if hard_block or SIDE_LONG not in allowed_sides:
            macro_ok = False
            reasons.append("Bloqueo manual del lado long")
        else:
            macro_ok = technical_ok

        if require_breakout is not None and close < require_breakout:
            macro_ok = False
            reasons.append(f"Se exige ruptura/aceptación sobre {require_breakout:,.0f} antes de longs")

        if resistance_near:
            reasons.append(f"Resistencia macro cerca: {resistance_label or 'nivel mayor'}")
        if fast_exit_mode:
            reasons.append("Gestión táctica: salida rápida")
        if note:
            reasons.append(note)

        adjustments["score"] += context_float(context, "long_score_adjustment", 0.0)
        adjustments["rank"] += context_float(context, "long_rank_adjustment", 0.0)

        if resistance_near:
            adjustments["rank"] -= 2.0

        dominance_note = ""
        if btc_dominance is not None and symbol != "BTC":
            if btc_dominance >= 58:
                adjustments["score"] -= 0.5
                adjustments["rank"] -= 2.0
                dominance_note = f"BTC dominance alta ({btc_dominance:.1f}%) — altcoins rezagadas"
                reasons.append(dominance_note)
            elif btc_dominance <= 44:
                adjustments["score"] += 0.3
                dominance_note = f"BTC dominance baja ({btc_dominance:.1f}%) — rotación a altcoins"
                reasons.append(dominance_note)
    else:
        hard_block = context_bool(context, "hard_block_short", False)
        resistance_near = context_bool(context, "short_support_near", False)
        resistance_label = str(context.get("short_support_label", "")).strip()
        support_label = str(context.get("long_resistance_label", "")).strip()
        tp1_rr = context_float(context, "short_tp1_rr", context_float(context, "tp1_rr", 1.0))
        tp2_rr = context_float(context, "short_tp2_rr", context_float(context, "tp2_rr", 1.8))
        max_rr = context_float(context, "max_rr_short", tp2_rr)
        move_to_be_rr = context_float(context, "short_move_to_be_rr", context_float(context, "move_to_be_rr", min(tp1_rr, 0.9)))
        risk_multiplier = context_float(context, "short_risk_multiplier", context_float(context, "risk_multiplier", 1.0))
        min_structural_room_rr = context_float(
            context,
            "min_structural_room_rr_short",
            context_float(context, "min_structural_room_rr", 1.10),
        )
        reject_distance_pct = context_float(context, "reject_if_distance_to_support_pct_below", 0.0)
        require_breakdown_raw = context.get("require_breakdown_below")
        try:
            require_breakdown = float(require_breakdown_raw) if require_breakdown_raw is not None else None
        except (TypeError, ValueError):
            require_breakdown = None

        technical_ok = (
            close < ema20
            and ema20 <= ema50
            and MACRO_SHORT_RSI_MIN <= rsi <= 55
            and (minus_di >= plus_di or adx < 18)
        )

        if regime == "BEAR_STACK":
            reasons.append("Diario con estructura bajista")
        elif technical_ok:
            reasons.append("Diario permite shorts, aunque no está en pila bajista completa")
        else:
            reasons.append("Diario no confirma shorts con claridad")

        if hard_block or SIDE_SHORT not in allowed_sides:
            macro_ok = False
            reasons.append("Bloqueo manual del lado short")
        else:
            macro_ok = technical_ok

        if require_breakdown is not None and close > require_breakdown:
            macro_ok = False
            reasons.append(f"Se exige pérdida/aceptación bajo {require_breakdown:,.0f} antes de shorts")

        if resistance_near:
            reasons.append(f"Soporte macro cerca: {resistance_label or 'nivel mayor'}")
        if fast_exit_mode:
            reasons.append("Gestión táctica: salida rápida")
        if note:
            reasons.append(note)

        adjustments["score"] += context_float(context, "short_score_adjustment", 0.0)
        adjustments["rank"] += context_float(context, "short_rank_adjustment", 0.0)

        if resistance_near:
            adjustments["rank"] -= 2.0

        dominance_note = ""
        if btc_dominance is not None and symbol != "BTC":
            if btc_dominance >= 58:
                adjustments["score"] += 0.25
                adjustments["rank"] += 1.2
                dominance_note = f"BTC dominance alta ({btc_dominance:.1f}%) — presión sobre altcoins"
                reasons.append(dominance_note)
            elif btc_dominance <= 44:
                adjustments["score"] -= 0.35
                dominance_note = f"BTC dominance baja ({btc_dominance:.1f}%) — menor viento para shorts en altcoins"
                reasons.append(dominance_note)

    caution_penalty_map = {
        "LOW": 0.0,
        "NORMAL": 0.0,
        "MEDIUM": -0.25,
        "HIGH": -0.6,
        "EXTREME": -1.0,
    }
    adjustments["score"] += caution_penalty_map.get(caution_level, 0.0)

    side_allowed = side in allowed_sides
    soft_ok = (
        (side == SIDE_LONG and regime != "BEAR_STACK" and close >= ema200 * 0.985 and rsi >= 40)
        or
        (side == SIDE_SHORT and regime != "BULL_STACK" and close <= ema200 * 1.015 and rsi <= 60)
    )

    return {
        "ok": macro_ok,
        "side": side,
        "hard_block": hard_block,
        "side_allowed": side_allowed,
        "soft_ok": soft_ok,
        "btc_dominance": btc_dominance,
        "regime": regime,
        "rsi": round(rsi, 2),
        "adx": round(adx, 2),
        "close": close,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "technical_ok": technical_ok,
        "macro_regime": macro_regime,
        "macro_bias": macro_bias,
        "short_term_bias": short_term_bias,
        "caution_level": caution_level,
        "barrier_near": resistance_near,
        "barrier_label": resistance_label,
        "long_resistance_near": context_bool(context, "long_resistance_near", False),
        "long_resistance_label": str(context.get("long_resistance_label", "")).strip(),
        "short_support_label": str(context.get("short_support_label", "")).strip(),
        "fast_exit_mode": fast_exit_mode,
        "note": note,
        "tp1_rr": round(max(tp1_rr, 0.6), 2),
        "tp2_rr": round(max(tp2_rr, max(tp1_rr + 0.2, 0.9)), 2),
        "max_rr": round(max(max_rr, 0.9), 2),
        "move_to_be_rr": round(max(min(move_to_be_rr, tp1_rr), 0.5), 2),
        "risk_multiplier": round(max(risk_multiplier, 0.1), 2),
        "min_structural_room_rr": round(max(min_structural_room_rr, 0.8), 2),
        "reject_distance_pct": round(max(reject_distance_pct, 0.0), 2),
        "require_level": require_breakout if side == SIDE_LONG else require_breakdown,
        "score_adjustment": round(adjustments["score"], 2),
        "rank_adjustment": round(adjustments["rank"], 2),
        "reasons": reasons,
        "barrier_context_label": support_label if side == SIDE_SHORT else resistance_label,
        "regime_detail": regime_ctx["regime_detail"],
        "stickiness_score": regime_ctx["stickiness_score"],
        "regime_confidence": regime_ctx["regime_confidence"],
        "n_blocks": regime_ctx["n_blocks"],
    }


# ── Confirmación 4H ───────────────────────────────────────────────────────────
def evaluate_setup_confirmation(
    fourh_df: pd.DataFrame,
    symbol: str,
    cg_id: str,
    side: str = SIDE_LONG,
) -> Optional[Dict[str, Any]]:
    work = add_indicators(fourh_df)
    if len(work) < 210:
        print(f"⚠️ {symbol}: histórico 4h insuficiente ({len(work)} velas útiles).")
        return None

    side = side.upper()
    last = work.iloc[-1]
    prev = work.iloc[-2]
    fib = fibonacci_context(work, FIB_LOOKBACK)

    close = float(last["Close"])
    atr = float(last["atr"])
    adx = float(last["adx"])
    rsi = float(last["rsi"])
    plus_di = float(last["plus_di"])
    minus_di = float(last["minus_di"])
    ema20 = float(last["ema20"])
    ema50 = float(last["ema50"])
    ema200 = float(last["ema200"])

    if not all(math.isfinite(x) for x in [close, atr, adx, rsi, plus_di, minus_di, ema20, ema50, ema200]):
        return None

    score = 0.0
    reasons: List[str] = []
    regime = get_regime(last)
    regime_ctx = _regime_context_or_fallback(work, symbol, TRADING_TIMEFRAME)
    bullish_cross = float(prev["ema20"]) <= float(prev["ema50"]) and ema20 > ema50
    bearish_cross = float(prev["ema20"]) >= float(prev["ema50"]) and ema20 < ema50

    vwap_data = compute_vwap_proximity(work, lookback=20)
    vol_data = compute_volume_momentum(work, lookback=10)

    amplitude = max(float(fib["amplitude"]), 1e-9)
    buffer = max(atr * 0.25, close * 0.001)

    # AFLOJAMIENTO GATEADO — apagado por default (ENABLE_REGIME_ADAPTIVE_THRESHOLDS=false).
    # Solo activa si el régimen es de alta convicción (DEEP + sticky + confianza OK).
    # No activar en producción sin validar out-of-sample primero (ver CLAUDE.md).
    regime_loosen_active = (
        ENABLE_REGIME_ADAPTIVE_THRESHOLDS
        and regime_ctx["regime_confidence"] == "OK"
        and regime_ctx["stickiness_score"] >= REGIME_STICKY_MIN_SCORE
        and regime_ctx["regime_detail"] in ("BULL_DEEP", "BEAR_DEEP")
    )
    rsi_band_widen = REGIME_DEEP_LOOSEN_RSI_EXTENSION if regime_loosen_active else 0.0
    vwap_widen = REGIME_DEEP_LOOSEN_VWAP_PCT if regime_loosen_active else 0.0
    if regime_loosen_active:
        reasons.append(
            f"Régimen {regime_ctx['regime_detail']} sticky ({regime_ctx['stickiness_score']:.2f}): "
            f"bandas RSI/VWAP ensanchadas"
        )

    if side == SIDE_LONG:
        if regime == "BULL_STACK":
            score += 2.5
            reasons.append("Régimen alcista EMA20>EMA50>EMA200")
        elif close > ema50 > ema200 and ema20 >= ema50 * 0.997:
            score += 1.5
            reasons.append("Estructura 4H casi en pila alcista")
        if close > ema20:
            score += 1.0
            reasons.append("Precio sobre EMA20")
        if close > ema50:
            score += 1.0
            reasons.append("Precio sobre EMA50")
        if close > ema200:
            score += 1.0
            reasons.append("Precio sobre EMA200")
        if bullish_cross:
            score += 0.75
            reasons.append("Cruce EMA20/EMA50 confirmado")
        if 48 - rsi_band_widen <= rsi <= 64 + rsi_band_widen:
            score += 1.0
            reasons.append(f"RSI sano ({rsi:.1f})")
        elif 44 - rsi_band_widen <= rsi <= 69 + rsi_band_widen:
            score += 0.5
            reasons.append(f"RSI aceptable ({rsi:.1f})")
        if adx >= 22 and plus_di > minus_di:
            score += 1.25
            reasons.append(f"ADX con dirección ({adx:.1f})")
        elif adx >= 16 and plus_di >= minus_di * 0.97:
            score += 0.65
            reasons.append(f"ADX utilizable ({adx:.1f})")

        zone_value = fib_value_for_side(fib, side)
        zone = fib_zone(zone_value)
        if zone == "0.382-0.500":
            score += 0.5
            reasons.append("Retroceso Fib 0.382-0.500")
        elif zone == "0.500-0.618":
            score += 1.0
            reasons.append("Retroceso Fib 0.500-0.618")
        elif zone == "0.618-0.786":
            score += 0.75
            reasons.append("Retroceso Fib 0.618-0.786")

        vwap_dist = vwap_data["distance_pct"]
        if vwap_data["above_vwap"] and vwap_dist <= 1.5:
            score += 1.0
            reasons.append(f"Precio cerca del VWAP (+{vwap_dist:.1f}%)")
        elif vwap_data["above_vwap"] and vwap_dist <= 3.5 + vwap_widen:
            score += 0.4
            reasons.append(f"Precio sobre VWAP (+{vwap_dist:.1f}%)")
        elif vwap_data["above_vwap"] and vwap_dist > 3.5 + vwap_widen:
            score -= 1.0
            reasons.append(f"Precio sobreextendido sobre VWAP (+{vwap_dist:.1f}%)")
        elif not vwap_data["above_vwap"]:
            score -= 0.5
            reasons.append(f"Precio bajo VWAP ({vwap_dist:.1f}%)")

        if vol_data["divergence_up"]:
            score -= 1.5
            reasons.append("Divergencia volumen: precio sube, momentum cae")
        elif vol_data["strong_momentum"] and vol_data["price_up"]:
            score += 0.75
            reasons.append("Momentum de volumen fuerte")

        distance_to_barrier_pct = ((fib["swing_high"] - close) / max(close, 1e-9)) * 100
        penalty, penalty_reasons = price_near_barrier_penalty(distance_to_barrier_pct)
        score += penalty
        reasons.extend(penalty_reasons)

        atr_stop = close - (atr * 1.8)
        structure_stop = fib["swing_low"]
        stop_loss = atr_stop if (close - structure_stop) > atr * 4.0 else max(structure_stop, atr_stop)
        if stop_loss >= close:
            stop_loss = close - max(atr * 1.5, close * 0.01)

        risk = max(close - stop_loss, 1e-9)
        tp_extension_114 = fib["swing_high"] + amplitude * 0.141 - buffer
        tp_extension_127 = fib["swing_high"] + amplitude * 0.272 - buffer

        if adx >= 26:
            tp1_rr = 1.10
            tp2_rr = 2.20
        elif adx >= 21:
            tp1_rr = 1.00
            tp2_rr = 1.80
        else:
            tp1_rr = 0.90
            tp2_rr = 1.40

        if distance_to_barrier_pct <= 1.0:
            tp2_rr = min(tp2_rr, 1.40)
        elif distance_to_barrier_pct <= 1.8:
            tp2_rr = min(tp2_rr, 1.80)

        tp1 = close + risk * tp1_rr
        tp2_rr_price = close + risk * tp2_rr
        tp2_fib_price = tp_extension_114 if distance_to_barrier_pct <= 1.0 else tp_extension_127
        tp2 = min(tp2_rr_price, tp2_fib_price) if tp2_fib_price > close else tp2_rr_price
        tp2 = max(tp2, tp1 + risk * 0.20)
        rr_ratio = (tp2 - close) / risk

        trend_ok = regime == "BULL_STACK" or (close > ema50 > ema200 and ema20 >= ema50 * 0.997)
        direction_ok = plus_di >= minus_di * 0.97
        strength_ok = adx >= 16
        barrier_key = "distance_to_swing_high_pct"
        cross_flag = bullish_cross
        cross_key = "bullish_cross"
    else:
        if regime == "BEAR_STACK":
            score += 2.5
            reasons.append("Régimen bajista EMA20<EMA50<EMA200")
        elif close < ema50 < ema200 and ema20 <= ema50 * 1.003:
            score += 1.5
            reasons.append("Estructura 4H casi en pila bajista")
        if close < ema20:
            score += 1.0
            reasons.append("Precio bajo EMA20")
        if close < ema50:
            score += 1.0
            reasons.append("Precio bajo EMA50")
        if close < ema200:
            score += 1.0
            reasons.append("Precio bajo EMA200")
        if bearish_cross:
            score += 0.75
            reasons.append("Cruce EMA20/EMA50 bajista confirmado")
        if 36 - rsi_band_widen <= rsi <= 52 + rsi_band_widen:
            score += 1.0
            reasons.append(f"RSI sano para short ({rsi:.1f})")
        elif 31 - rsi_band_widen <= rsi <= 57 + rsi_band_widen:
            score += 0.5
            reasons.append(f"RSI aceptable para short ({rsi:.1f})")
        if adx >= 22 and minus_di > plus_di:
            score += 1.25
            reasons.append(f"ADX con presión bajista ({adx:.1f})")
        elif adx >= 16 and minus_di >= plus_di * 0.97:
            score += 0.65
            reasons.append(f"ADX utilizable ({adx:.1f})")

        zone_value = fib_value_for_side(fib, side)
        zone = fib_zone(zone_value)
        if zone == "0.382-0.500":
            score += 0.5
            reasons.append("Pullback Fib 0.382-0.500 desde mínimos")
        elif zone == "0.500-0.618":
            score += 1.0
            reasons.append("Pullback Fib 0.500-0.618 desde mínimos")
        elif zone == "0.618-0.786":
            score += 0.75
            reasons.append("Pullback Fib 0.618-0.786 desde mínimos")

        vwap_dist = vwap_data["distance_pct"]
        if not vwap_data["above_vwap"] and abs(vwap_dist) <= 1.5:
            score += 1.0
            reasons.append(f"Precio cerca del VWAP ({vwap_dist:.1f}%)")
        elif not vwap_data["above_vwap"] and abs(vwap_dist) <= 3.5 + vwap_widen:
            score += 0.4
            reasons.append(f"Precio bajo VWAP ({vwap_dist:.1f}%)")
        elif not vwap_data["above_vwap"] and abs(vwap_dist) > 3.5 + vwap_widen:
            score -= 1.0
            reasons.append(f"Precio sobreextendido bajo VWAP ({vwap_dist:.1f}%)")
        elif vwap_data["above_vwap"]:
            score -= 0.5
            reasons.append(f"Precio sobre VWAP ({vwap_dist:+.1f}%)")

        # Momentum de volumen (4H) quitado del score para SHORT: walk-forward
        # (12m, 569 señales) mostró que volume_strong=True/False generalizan
        # casi igual out-of-sample (+0.110 vs +0.133) — no discrimina, es ruido.
        # vol_data se sigue calculando para mostrar contexto informativo (ver
        # candidate["volume_divergence"]/["volume_strong"] en el mensaje).

        distance_to_barrier_pct = ((close - fib["swing_low"]) / max(close, 1e-9)) * 100
        penalty, penalty_reasons = price_near_barrier_penalty(distance_to_barrier_pct)
        score += penalty
        reasons.extend(penalty_reasons)

        atr_stop = close + (atr * 1.8)
        structure_stop = fib["swing_high"]
        stop_loss = atr_stop if (structure_stop - close) > atr * 4.0 else min(structure_stop, atr_stop)
        if stop_loss <= close:
            stop_loss = close + max(atr * 1.5, close * 0.01)

        risk = max(stop_loss - close, 1e-9)
        tp_extension_114 = fib["swing_low"] - amplitude * 0.141 + buffer
        tp_extension_127 = fib["swing_low"] - amplitude * 0.272 + buffer

        if adx >= 26:
            tp1_rr = 1.10
            tp2_rr = 2.20
        elif adx >= 21:
            tp1_rr = 1.00
            tp2_rr = 1.80
        else:
            tp1_rr = 0.90
            tp2_rr = 1.40

        if distance_to_barrier_pct <= 1.0:
            tp2_rr = min(tp2_rr, 1.40)
        elif distance_to_barrier_pct <= 1.8:
            tp2_rr = min(tp2_rr, 1.80)

        tp1 = close - risk * tp1_rr
        tp2_rr_price = close - risk * tp2_rr
        tp2_fib_price = tp_extension_114 if distance_to_barrier_pct <= 1.0 else tp_extension_127
        tp2 = max(tp2_rr_price, tp2_fib_price) if tp2_fib_price < close else tp2_rr_price
        tp2 = min(tp2, tp1 - risk * 0.20)
        rr_ratio = (close - tp2) / risk

        trend_ok = regime == "BEAR_STACK" or (close < ema50 < ema200 and ema20 <= ema50 * 1.003)
        direction_ok = minus_di >= plus_di * 0.97
        strength_ok = adx >= 16
        barrier_key = "distance_to_swing_low_pct"
        cross_flag = bearish_cross
        cross_key = "bearish_cross"

    # Chop → mean-reversion (gateado, apagado por default). Primer corte heurístico:
    # descarta el bonus de ruptura EMA20/50 y exige zona Fib de pullback para
    # confirmar trend_ok — no es una estrategia de mean-reversion completa, se
    # refina tras validar out-of-sample (ver CLAUDE.md).
    if (
        ENABLE_REGIME_ADAPTIVE_THRESHOLDS
        and REGIME_CHOP_DISABLE_BREAKOUTS
        and regime_ctx["regime_confidence"] == "OK"
        and regime_ctx["regime_detail"] == "SIDEWAYS_CHOP"
    ):
        if cross_flag:
            score -= 0.75
            reasons.append("Chop: bonus de ruptura EMA20/50 descartado (modo mean-reversion)")
            cross_flag = False
        if zone not in {"0.382-0.500", "0.500-0.618", "0.618-0.786"}:
            trend_ok = False
            reasons.append("Chop: setup de ruptura descartado, se exige pullback Fib para mean-reversion")

    setup_score_floor = max(MIN_SCORE - 0.5, 5.25)
    setup_ok = (
        trend_ok
        and direction_ok
        and strength_ok
        and rr_ratio >= 1.05
        and score >= setup_score_floor
    )

    payload = {
        "symbol": symbol,
        "cg_id": cg_id,
        "side": side,
        "timeframe": TRADING_TIMEFRAME,
        "regime": regime,
        "regime_detail": regime_ctx["regime_detail"],
        "stickiness_score": regime_ctx["stickiness_score"],
        "regime_confidence": regime_ctx["regime_confidence"],
        "n_blocks": regime_ctx["n_blocks"],
        "rsi_bucket": rsi_bucket(rsi),
        "fib_zone": zone,
        "price_bucket": price_bucket(close, atr),
        "candle_ts": int(pd.Timestamp(last["ts"]).timestamp()),
        "entry_price": close,
        "stop_loss": float(stop_loss),
        "take_profit": float(tp2),
        "tp1": float(tp1),
        "tp2": float(tp2),
        "tp1_rr": round(tp1_rr, 2),
        "tp2_rr": round(rr_ratio if abs(tp2 - close) < 1e-9 else (abs(tp2 - close) / risk), 2),
        "rr_ratio": float(rr_ratio),
        "score": round(score, 2),
        "adx": round(adx, 2),
        "rsi": round(rsi, 2),
        "atr": float(atr),
        "reasons": reasons,
        "fib_retracement": round(float(zone_value), 4),
        "swing_low": float(fib["swing_low"]),
        "swing_high": float(fib["swing_high"]),
        "asset_group": asset_group(symbol),
        "vwap": vwap_data["vwap"],
        "vwap_distance_pct": vwap_data["distance_pct"],
        "above_vwap": vwap_data["above_vwap"],
        "volume_divergence": vol_data["divergence_up"] if side == SIDE_LONG else vol_data["divergence_down"],
        "volume_strong": vol_data["strong_momentum"],
        "setup_ok": setup_ok,
        "setup_score_floor": round(setup_score_floor, 2),
        barrier_key: round(distance_to_barrier_pct, 2),
        cross_key: cross_flag,
    }
    if side == SIDE_LONG:
        payload["bullish_cross"] = cross_flag
        payload["bearish_cross"] = False
        payload.setdefault("distance_to_swing_low_pct", round(((close - fib["swing_low"]) / max(close, 1e-9)) * 100, 2))
    else:
        payload["bullish_cross"] = False
        payload["bearish_cross"] = cross_flag
        payload.setdefault("distance_to_swing_high_pct", round(((fib["swing_high"] - close) / max(close, 1e-9)) * 100, 2))
    return payload


# ── Confirmación 15m ──────────────────────────────────────────────────────────
def evaluate_timing_confirmation(
    entry_df: pd.DataFrame,
    symbol: str,
    side: str = SIDE_LONG,
) -> Optional[Dict[str, Any]]:
    work = add_indicators(entry_df)
    if len(work) < 60:
        print(f"⚠️ {symbol}: histórico 15m insuficiente ({len(work)} velas útiles).")
        return None

    side = side.upper()
    last = work.iloc[-1]
    close = float(last["Close"])
    ema20 = float(last["ema20"])
    ema50 = float(last["ema50"])
    rsi = float(last["rsi"])
    atr = float(last["atr"])

    vwap_data = compute_vwap_proximity(work, lookback=16)
    vol_data = compute_volume_momentum(work, lookback=12)
    local_high = float(work.tail(24)["High"].max())
    local_low = float(work.tail(24)["Low"].min())

    reasons: List[str] = []
    score_adjustment = 0.0
    rank_adjustment = 0.0
    points = 0.0
    hard_fail = False

    trend_gap_pct = ((ema20 - ema50) / max(ema50, 1e-9)) * 100

    if side == SIDE_LONG:
        distance_to_local_barrier_pct = ((local_high - close) / max(close, 1e-9)) * 100

        if ema20 >= ema50:
            reasons.append("15m acompaña la dirección")
            points += 1.2
        elif close > ema50 and trend_gap_pct >= -0.35:
            reasons.append("15m casi alineado; pullback controlado")
            points += 0.6
            score_adjustment -= 0.10
        else:
            reasons.append("15m pierde estructura inmediata")
            hard_fail = True

        if close >= ema20 * 0.996:
            reasons.append("Precio ejecutable respecto a EMA20 15m")
            points += 1.2
        elif close >= ema20 * 0.992:
            reasons.append("Precio ligeramente bajo EMA20 15m")
            points += 0.4
            score_adjustment -= 0.15
        else:
            reasons.append("Precio demasiado débil contra EMA20 15m")
            hard_fail = True

        if 40 <= rsi <= 72:
            reasons.append(f"RSI 15m razonable ({rsi:.1f})")
            points += 0.9
        elif 37 <= rsi <= 75:
            reasons.append(f"RSI 15m usable ({rsi:.1f})")
            points += 0.3
        else:
            reasons.append(f"RSI 15m incómodo ({rsi:.1f})")
            hard_fail = True

        if vol_data["divergence_up"]:
            reasons.append("Divergencia de momentum en 15m")
            score_adjustment -= 0.35
            rank_adjustment -= 1.0
        elif vol_data["strong_momentum"] and vol_data["price_up"]:
            reasons.append("Momentum de entrada 15m fuerte")
            score_adjustment += 0.25
            points += 0.8

        if vwap_data["above_vwap"]:
            if abs(vwap_data["distance_pct"]) <= 3.2:
                reasons.append(f"Precio aceptable vs VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                points += 0.8
            elif vwap_data["distance_pct"] <= 4.5:
                reasons.append(f"Entrada algo estirada sobre VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                score_adjustment -= 0.20
            else:
                reasons.append(f"Entrada demasiado extendida sobre VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                hard_fail = True
        else:
            if vwap_data["distance_pct"] >= -1.2:
                reasons.append(f"Ligero descuento bajo VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                points += 0.25
            elif vwap_data["distance_pct"] >= -2.5:
                reasons.append(f"Bajo VWAP 15m, requiere rebote ({vwap_data['distance_pct']:+.1f}%)")
                score_adjustment -= 0.15
            else:
                reasons.append(f"Demasiado bajo VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                hard_fail = True

        if distance_to_local_barrier_pct <= 0.20:
            reasons.append(f"Pegado a micro-resistencia ({distance_to_local_barrier_pct:.2f}% del máximo local)")
            score_adjustment -= 0.35
            rank_adjustment -= 0.8
            hard_fail = True
        elif distance_to_local_barrier_pct <= 0.60:
            reasons.append(f"Cerca del máximo local ({distance_to_local_barrier_pct:.2f}%)")
            score_adjustment -= 0.10
            rank_adjustment -= 0.4
        elif distance_to_local_barrier_pct <= 1.20:
            reasons.append(f"Aún con espacio táctico antes del máximo local ({distance_to_local_barrier_pct:.2f}%)")
            points += 0.25
    else:
        distance_to_local_barrier_pct = ((close - local_low) / max(close, 1e-9)) * 100

        if ema20 <= ema50:
            reasons.append("15m acompaña la presión bajista")
            points += 1.2
        elif close < ema50 and trend_gap_pct <= 0.35:
            reasons.append("15m casi alineado; rebote controlado")
            points += 0.6
            score_adjustment -= 0.10
        else:
            reasons.append("15m pierde estructura inmediata para short")
            hard_fail = True

        if close <= ema20 * 1.004:
            reasons.append("Precio ejecutable respecto a EMA20 15m")
            points += 1.2
        elif close <= ema20 * 1.008:
            reasons.append("Precio ligeramente sobre EMA20 15m")
            points += 0.4
            score_adjustment -= 0.15
        else:
            reasons.append("Precio demasiado fuerte contra EMA20 15m")
            hard_fail = True

        if 28 <= rsi <= 60:
            reasons.append(f"RSI 15m razonable para short ({rsi:.1f})")
            points += 0.9
        elif 25 <= rsi <= 63:
            reasons.append(f"RSI 15m usable para short ({rsi:.1f})")
            points += 0.3
        else:
            reasons.append(f"RSI 15m incómodo para short ({rsi:.1f})")
            hard_fail = True

        if vol_data["divergence_down"]:
            reasons.append("Divergencia de momentum en 15m")
            score_adjustment -= 0.35
            rank_adjustment -= 1.0
        elif vol_data["strong_momentum"] and vol_data["price_down"]:
            reasons.append("Momentum de entrada 15m fuerte")
            score_adjustment += 0.25
            points += 0.8

        if not vwap_data["above_vwap"]:
            if abs(vwap_data["distance_pct"]) <= 3.2:
                reasons.append(f"Precio aceptable vs VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                points += 0.8
            elif abs(vwap_data["distance_pct"]) <= 4.5:
                reasons.append(f"Entrada algo estirada bajo VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                score_adjustment -= 0.20
            else:
                reasons.append(f"Entrada demasiado extendida bajo VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                hard_fail = True
        else:
            if vwap_data["distance_pct"] <= 1.2:
                reasons.append(f"Ligero premio sobre VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                points += 0.25
            elif vwap_data["distance_pct"] <= 2.5:
                reasons.append(f"Sobre VWAP 15m, requiere giro ({vwap_data['distance_pct']:+.1f}%)")
                score_adjustment -= 0.15
            else:
                reasons.append(f"Demasiado sobre VWAP 15m ({vwap_data['distance_pct']:+.1f}%)")
                hard_fail = True

        if distance_to_local_barrier_pct <= 0.20:
            reasons.append(f"Pegado a micro-soporte ({distance_to_local_barrier_pct:.2f}% del mínimo local)")
            score_adjustment -= 0.35
            rank_adjustment -= 0.8
            hard_fail = True
        elif distance_to_local_barrier_pct <= 0.60:
            reasons.append(f"Cerca del mínimo local ({distance_to_local_barrier_pct:.2f}%)")
            score_adjustment -= 0.10
            rank_adjustment -= 0.4
        elif distance_to_local_barrier_pct <= 1.20:
            reasons.append(f"Aún con espacio táctico antes del mínimo local ({distance_to_local_barrier_pct:.2f}%)")
            points += 0.25

    timing_ok = (not hard_fail) and points >= 2.4

    return {
        "ok": timing_ok,
        "side": side,
        "points": round(points, 2),
        "rsi": round(rsi, 2),
        "ema20": ema20,
        "ema50": ema50,
        "atr": atr,
        "vwap": vwap_data["vwap"],
        "vwap_distance_pct": vwap_data["distance_pct"],
        "volume_divergence": vol_data["divergence_up"] if side == SIDE_LONG else vol_data["divergence_down"],
        "volume_strong": vol_data["strong_momentum"],
        "distance_to_local_barrier_pct": round(distance_to_local_barrier_pct, 2),
        "score_adjustment": round(score_adjustment, 2),
        "rank_adjustment": round(rank_adjustment, 2),
        "reasons": reasons,
    }


def apply_context_execution_policy(candidate: Dict[str, Any], macro_eval: Dict[str, Any]) -> Dict[str, Any]:
    side = candidate["side"]
    if side == SIDE_LONG:
        risk = max(candidate["entry_price"] - candidate["stop_loss"], 1e-9)
    else:
        risk = max(candidate["stop_loss"] - candidate["entry_price"], 1e-9)

    policy_tp1_rr = float(macro_eval.get("tp1_rr", candidate.get("tp1_rr", 1.0)))
    policy_tp2_rr = float(macro_eval.get("tp2_rr", candidate.get("tp2_rr", 1.8)))
    policy_max_rr = float(macro_eval.get("max_rr", policy_tp2_rr))
    min_structural_room_rr = float(macro_eval.get("min_structural_room_rr", 1.10))
    reject_distance_pct = float(macro_eval.get("reject_distance_pct", 0.0))

    base_tp1_rr = float(candidate.get("tp1_rr", 1.0))
    base_tp2_rr = float(candidate.get("tp2_rr", candidate.get("rr_ratio", 1.8)))

    final_tp1_rr = min(base_tp1_rr, policy_tp1_rr)
    final_tp2_rr = min(base_tp2_rr, policy_tp2_rr, policy_max_rr)
    final_tp1_rr = max(min(final_tp1_rr, final_tp2_rr - 0.15), 0.60)
    final_tp2_rr = max(final_tp2_rr, final_tp1_rr + 0.15)

    barrier_distance_pct = row_side_distance(candidate)
    if reject_distance_pct > 0 and barrier_distance_pct <= reject_distance_pct:
        candidate["setup_ok"] = False
        barrier_name = "resistencia" if side == SIDE_LONG else "soporte"
        candidate["reasons"].append(
            f"Policy: {barrier_name} demasiado cerca ({barrier_distance_pct:.2f}% <= {reject_distance_pct:.2f}%)"
        )

    candidate["tp1_rr"] = round(final_tp1_rr, 2)
    candidate["tp2_rr"] = round(final_tp2_rr, 2)
    if side == SIDE_LONG:
        candidate["tp1"] = float(candidate["entry_price"] + risk * final_tp1_rr)
        candidate["tp2"] = float(candidate["entry_price"] + risk * final_tp2_rr)
        candidate["take_profit"] = candidate["tp2"]
        candidate["rr_ratio"] = round((candidate["take_profit"] - candidate["entry_price"]) / risk, 2)
        candidate["breakeven_trigger"] = float(candidate["entry_price"] + risk * min(float(macro_eval.get("move_to_be_rr", final_tp1_rr)), final_tp1_rr))
    else:
        candidate["tp1"] = float(candidate["entry_price"] - risk * final_tp1_rr)
        candidate["tp2"] = float(candidate["entry_price"] - risk * final_tp2_rr)
        candidate["take_profit"] = candidate["tp2"]
        candidate["rr_ratio"] = round((candidate["entry_price"] - candidate["take_profit"]) / risk, 2)
        candidate["breakeven_trigger"] = float(candidate["entry_price"] - risk * min(float(macro_eval.get("move_to_be_rr", final_tp1_rr)), final_tp1_rr))

    candidate["move_to_be_rr"] = round(min(float(macro_eval.get("move_to_be_rr", final_tp1_rr)), final_tp1_rr), 2)
    candidate["risk_multiplier"] = round(float(macro_eval.get("risk_multiplier", 1.0)), 2)

    if candidate["rr_ratio"] < min_structural_room_rr:
        candidate["setup_ok"] = False
        candidate["reasons"].append(
            f"Policy: espacio estructural insuficiente tras cap de target ({candidate['rr_ratio']:.2f}R)"
        )

    if macro_eval.get("fast_exit_mode"):
        candidate["reasons"].append("Policy: usar parcial en TP1 y mover a BE rápido")

    return candidate


# ── Integración multi-timeframe ───────────────────────────────────────────────

def compute_required_min_rr(candidate: Dict[str, Any], macro_eval: Dict[str, Any]) -> float:
    """
    Evita contradicciones entre el filtro global MIN_RR y los caps tácticos del contexto.
    Si el contexto recorta el target máximo a 1.20R / 1.55R, no tiene sentido exigir 2.0R.
    Conserva el umbral más estricto que siga siendo alcanzable por la política vigente.
    """
    # FIX: el techo debe salir del propio contexto (macro_eval), no de candidate — a esta
    # altura candidate["tp2_rr"] ya fue capado por apply_context_execution_policy, y comparar
    # el resultado contra sí mismo volvía el gate tautológico (nunca podía fallar).
    policy_tp2_rr = float(macro_eval.get("tp2_rr", 1.8))
    policy_max_rr = float(macro_eval.get("max_rr", policy_tp2_rr))
    rr_policy_cap = max(
        min(policy_tp2_rr, policy_max_rr),
        float(macro_eval.get("min_structural_room_rr", 1.0)),
    )
    return round(max(1.0, min(float(MIN_RR), rr_policy_cap)), 2)


def execution_metrics_for_candidate(candidate: Dict[str, Any], current_price: Optional[float]) -> Dict[str, Any]:
    side = candidate["side"]
    signal_price = float(candidate["entry_price"])
    current = float(current_price if current_price is not None else signal_price)
    stop = float(candidate["stop_loss"])
    tp1 = float(candidate.get("tp1", candidate.get("take_profit", signal_price)))
    tp2 = float(candidate.get("tp2", candidate.get("take_profit", tp1)))

    if side == SIDE_LONG:
        current_risk = current - stop
        original_tp1_distance = max(tp1 - signal_price, 1e-9)
        favorable_move = current - signal_price
        valid_side = current > stop
        tp1_remaining = tp1 - current
        tp2_remaining = tp2 - current
    else:
        current_risk = stop - current
        original_tp1_distance = max(signal_price - tp1, 1e-9)
        favorable_move = signal_price - current
        valid_side = current < stop
        tp1_remaining = current - tp1
        tp2_remaining = current - tp2

    progress_to_tp1 = favorable_move / original_tp1_distance
    current_rr_tp1 = tp1_remaining / max(current_risk, 1e-9) if valid_side else -99.0
    current_rr_tp2 = tp2_remaining / max(current_risk, 1e-9) if valid_side else -99.0
    price_drift_pct = ((current - signal_price) / max(signal_price, 1e-9)) * 100
    favorable_drift_pct = (favorable_move / max(signal_price, 1e-9)) * 100

    return {
        "signal_price": round(signal_price, 8),
        "current_price": round(current, 8),
        "original_rr": round(float(candidate.get("rr_ratio", 0.0)), 2),
        "current_rr_tp1": round(current_rr_tp1, 2),
        "current_rr_tp2": round(current_rr_tp2, 2),
        "progress_to_tp1": round(progress_to_tp1, 4),
        "progress_to_tp1_pct": round(progress_to_tp1 * 100, 1),
        "price_drift_pct": round(price_drift_pct, 2),
        "favorable_drift_pct": round(favorable_drift_pct, 2),
        "current_risk": round(current_risk, 8),
        "valid_side": bool(valid_side),
        "tp1_remaining": round(tp1_remaining, 8),
        "tp2_remaining": round(tp2_remaining, 8),
    }


def apply_execution_quality_gate(candidate: Dict[str, Any], current_price: Optional[float]) -> Dict[str, Any]:
    """
    Clasifica si una señal sigue siendo ejecutable al precio actual.
    Evita convertir en alerta una señal válida que ya corrió demasiado hacia TP1
    o cuyo R:R real se deterioró por llegar tarde.
    """
    metrics = execution_metrics_for_candidate(candidate, current_price)
    candidate["execution"] = metrics
    # FIX: candidate["current_price"] nunca se asignaba, por lo que el entry-window gate
    # (línea ~3269, `candidate.get("current_price")`) siempre leía None y nunca corría,
    # sin importar ENABLE_ENTRY_WINDOW_GATE. Se asigna aquí, antes del early-return de abajo,
    # para que sobreviva hasta el loop de envío independientemente de ese flag.
    candidate["current_price"] = current_price
    candidate["execution_state"] = "NOT_CHECKED"
    candidate["execution_decision"] = "Filtro de ejecución desactivado"

    if not ENABLE_EXECUTION_QUALITY_GATE:
        return candidate

    current_rr = float(metrics["current_rr_tp2"])
    progress = float(metrics["progress_to_tp1"])
    progress_pct = float(metrics["progress_to_tp1_pct"])
    caution_level = str(candidate.get("macro", {}).get("caution_level", "NORMAL")).upper()
    state = "EXECUTABLE"
    decision = "Entrada ejecutable al precio actual"
    blockers: List[str] = []
    warnings: List[str] = []

    if not metrics["valid_side"]:
        state = "INVALID_NOW"
        blockers.append("precio actual ya vulneró el stop")
    elif current_rr < EXECUTION_MIN_CURRENT_RR:
        state = "INVALID_NOW"
        blockers.append(f"R:R actual {current_rr:.2f}R < mínimo {EXECUTION_MIN_CURRENT_RR:.2f}R")
    elif progress >= EXECUTION_HARD_MAX_TP1_PROGRESS:
        state = "LATE"
        blockers.append(f"ya recorrió {progress_pct:.1f}% hacia TP1")
    elif progress >= EXECUTION_MAX_TP1_PROGRESS:
        state = "LATE"
        blockers.append(f"entrada tardía: {progress_pct:.1f}% hacia TP1")
    elif caution_level in {"HIGH", "EXTREME"} and progress >= EXECUTION_HIGH_CAUTION_MAX_PROGRESS:
        state = "LATE"
        blockers.append(f"cautela {caution_level} y avance {progress_pct:.1f}% hacia TP1")
    else:
        if progress >= EXECUTION_CAUTION_TP1_PROGRESS:
            state = "CAUTION"
            warnings.append(f"avance {progress_pct:.1f}% hacia TP1")
        if current_rr < EXECUTION_CAUTION_CURRENT_RR:
            state = "CAUTION"
            warnings.append(f"R:R actual moderado {current_rr:.2f}R")

    if state in {"INVALID_NOW", "LATE"}:
        candidate["alert"] = False
        decision = "; ".join(blockers) if blockers else "Entrada no ejecutable al precio actual"
        candidate["reasons"].append(f"Execution gate: {decision}")
    elif state == "CAUTION":
        decision = "; ".join(warnings) if warnings else "Entrada ejecutable con cautela"
        candidate["risk_multiplier"] = round(
            min(float(candidate.get("risk_multiplier", 1.0)), EXECUTION_TACTICAL_RISK_CAP),
            2,
        )
        candidate["reasons"].append(f"Execution gate: ejecutar con cautela ({decision})")
    else:
        decision = "Entrada ejecutable: precio aún no ha perseguido el movimiento"

    candidate["execution_state"] = state
    candidate["execution_decision"] = decision

    if state in {"EXECUTABLE", "CAUTION"}:
        # Si el usuario ejecuta ahora, el R:R real debe reflejar el precio actual, no solo la vela 4H.
        candidate["signal_price"] = float(metrics["signal_price"])
        candidate["entry_price"] = float(metrics["current_price"])
        candidate["rr_ratio"] = round(float(metrics["current_rr_tp2"]), 2)
        candidate["tp1_rr"] = round(float(metrics["current_rr_tp1"]), 2)
        candidate["tp2_rr"] = round(float(metrics["current_rr_tp2"]), 2)
        if candidate["side"] == SIDE_LONG:
            risk = max(candidate["entry_price"] - candidate["stop_loss"], 1e-9)
            candidate["breakeven_trigger"] = float(candidate["entry_price"] + risk * min(float(candidate.get("move_to_be_rr", 0.8)), max(float(metrics["current_rr_tp1"]), 0.1)))
        else:
            risk = max(candidate["stop_loss"] - candidate["entry_price"], 1e-9)
            candidate["breakeven_trigger"] = float(candidate["entry_price"] - risk * min(float(candidate.get("move_to_be_rr", 0.8)), max(float(metrics["current_rr_tp1"]), 0.1)))

    return candidate



def compute_tactical_eligibility(
    candidate: Dict[str, Any],
    macro_eval: Dict[str, Any],
    timing_eval: Dict[str, Any],
) -> Tuple[bool, str]:
    """
    Ruta táctica para setups muy limpios en 4H + 15m, aun cuando el 1D no esté totalmente alineado.
    Mantiene sesgo "láser": exige score alto, timing válido y no permite hard blocks ni lados prohibidos.
    """
    if not ENABLE_TACTICAL_ALERTS:
        return False, ""
    if candidate.get("macro_ok"):
        return False, ""
    if not candidate.get("setup_ok") or not candidate.get("timing_ok"):
        return False, ""
    if candidate.get("score", 0.0) < max(TACTICAL_MIN_SCORE, MIN_SCORE + 1.0):
        return False, ""
    if candidate.get("rr_ratio", 0.0) < candidate.get("required_min_rr", 1.0):
        return False, ""
    if macro_eval.get("hard_block") or not macro_eval.get("side_allowed", True):
        return False, ""
    if not macro_eval.get("soft_ok", False):
        return False, ""
    if float(timing_eval.get("points", 0.0)) < TACTICAL_MIN_TIMING_POINTS:
        return False, ""
    return True, "macro_soft_override"


def build_candidate(
    symbol: str,
    cg_id: str,
    macro_eval: Dict[str, Any],
    setup_eval: Dict[str, Any],
    timing_eval: Dict[str, Any],
) -> Dict[str, Any]:
    candidate = dict(setup_eval)
    side = candidate["side"]

    score_adjustment = macro_eval["score_adjustment"] + timing_eval["score_adjustment"]
    candidate["score"] = round(candidate["score"] + score_adjustment, 2)
    candidate["rank_adjustment"] = round(macro_eval["rank_adjustment"] + timing_eval["rank_adjustment"], 2)

    setup_score_floor = float(setup_eval.get("setup_score_floor", max(MIN_SCORE - 0.5, 5.25)))
    candidate["macro_ok"] = macro_eval["ok"]
    candidate["timing_ok"] = timing_eval["ok"]
    candidate["setup_ok"] = setup_eval["setup_ok"] and candidate["score"] >= setup_score_floor
    candidate["macro"] = macro_eval
    candidate["timing"] = timing_eval

    combined_reasons = list(setup_eval["reasons"])
    combined_reasons.extend([f"1D: {text}" for text in macro_eval["reasons"]])
    combined_reasons.extend([f"15m: {text}" for text in timing_eval["reasons"]])
    candidate["reasons"] = combined_reasons

    candidate = apply_context_execution_policy(candidate, macro_eval)
    candidate["confirmations_passed"] = int(candidate["macro_ok"]) + int(candidate["setup_ok"]) + int(candidate["timing_ok"])
    candidate["required_min_rr"] = compute_required_min_rr(candidate, macro_eval)

    full_alert = (
        candidate["confirmations_passed"] == 3
        and candidate["score"] >= MIN_SCORE
        and candidate["rr_ratio"] >= candidate["required_min_rr"]
    )
    tactical_alert, tactical_reason = compute_tactical_eligibility(candidate, macro_eval, timing_eval)

    candidate["full_alert"] = full_alert
    candidate["tactical_alert"] = tactical_alert
    candidate["alert_profile"] = "NONE"
    candidate["profile_reason"] = ""

    if full_alert:
        candidate["alert"] = True
        candidate["alert_profile"] = "FULL"
        candidate["profile_reason"] = "three_of_three"
    elif tactical_alert:
        candidate["alert"] = True
        candidate["alert_profile"] = "TACTICAL"
        candidate["profile_reason"] = tactical_reason
        candidate["risk_multiplier"] = round(
            min(float(candidate.get("risk_multiplier", 1.0)), TACTICAL_RISK_MULTIPLIER_CAP),
            2,
        )
        candidate["reasons"].append(
            "Modo táctico: macro 1D no está perfecto, pero 4H y 15m están alineados con score alto."
        )
    else:
        candidate["alert"] = False

    candidate["setup_key"] = build_setup_key(candidate)
    candidate["setup_hash"] = build_setup_hash(candidate["setup_key"])

    # CHANGE 2-3: Quality Gates - New validations
    quality_gate_blockers: List[str] = []
    
    # Gate 1: ADX Minimum
    if ENABLE_EXECUTION_QUALITY_GATE:
        adx_valid, adx_reason = validate_adx_minimum(candidate["adx"])
        if not adx_valid:
            quality_gate_blockers.append(adx_reason)
            candidate["alert"] = False
    
    # Gate 2: RSI Confirmation (only if score is high enough to warrant alert)
    if ENABLE_RSI_CONFIRMATION and candidate["alert"]:
        rsi_valid, rsi_reason = validate_rsi_confirmation(candidate["rsi"], candidate["adx"], candidate["regime"])
        if not rsi_valid:
            quality_gate_blockers.append(rsi_reason)
            candidate["alert"] = False
    
    # Gate 3: Regime Filter
    if candidate["alert"] and not ALLOW_MIXED_REGIME:
        regime_valid, regime_reason = validate_regime_filter(candidate["regime"])
        if not regime_valid:
            quality_gate_blockers.append(regime_reason)
            candidate["alert"] = False

    # Gate 4: Banda de RSI validada por walk-forward (solo SHORT)
    if REQUIRE_RSI_BAND_SHORT and candidate["alert"]:
        rsi_band_valid, rsi_band_reason = validate_rsi_band_short(candidate["rsi"], side)
        if not rsi_band_valid:
            quality_gate_blockers.append(rsi_band_reason)
            candidate["alert"] = False

    # Gate 5: Fuera de zona Fibonacci validado por walk-forward (solo SHORT)
    if REQUIRE_FIB_OUTSIDE_SHORT and candidate["alert"]:
        fib_gate_valid, fib_gate_reason = validate_fib_outside_short(candidate["fib_zone"], side)
        if not fib_gate_valid:
            quality_gate_blockers.append(fib_gate_reason)
            candidate["alert"] = False

    # Gate 6: Distancia a VWAP validada por walk-forward (solo SHORT)
    if REQUIRE_VWAP_PROXIMITY_SHORT and candidate["alert"]:
        vwap_gate_valid, vwap_gate_reason = validate_vwap_proximity_short(candidate.get("vwap_distance_pct", 0.0), side)
        if not vwap_gate_valid:
            quality_gate_blockers.append(vwap_gate_reason)
            candidate["alert"] = False

    if quality_gate_blockers:
        candidate["reasons"].extend(quality_gate_blockers)

    blockers: List[str] = []
    if not candidate["macro_ok"] and not tactical_alert:
        blockers.append("macro")
    if not candidate["setup_ok"]:
        blockers.append("setup")
    if not candidate["timing_ok"]:
        blockers.append("timing")
    if candidate["score"] < MIN_SCORE:
        blockers.append(f"score<{MIN_SCORE:.2f}")
    if candidate["adx"] < MIN_ADX:
        blockers.append(f"adx<{MIN_ADX:.0f}")
    if candidate["rr_ratio"] < candidate["required_min_rr"]:
        blockers.append(f"rr<{candidate['required_min_rr']:.2f}")

    blocker_text = "ok" if not blockers else ",".join(blockers)

    print(
        f"🔍 {symbol} {side}: 1D={bool_icon(candidate['macro_ok'])}, "
        f"4H={bool_icon(candidate['setup_ok'])}, "
        f"15m={bool_icon(candidate['timing_ok'])}, "
        f"score={candidate['score']:.2f}, "
        f"rr={candidate['rr_ratio']:.2f}/{candidate['required_min_rr']:.2f}, "
        f"profile={candidate['alert_profile']}, "
        f"alert={candidate['alert']} | blockers={blocker_text}"
    )
    return candidate



# ── Invalidación / deduplicación ──────────────────────────────────────────────
def resolve_price_outcome_since_alert(row: sqlite3.Row, now_ts: int) -> Optional[Dict[str, Any]]:
    """
    Antes de descartar una alerta por cambio de tesis (macro/timing), comprueba
    qué hizo el precio realmente desde que se envió: si ya tocó SL/TP1/TP2 de
    forma orgánica, o si sigue "viva" y solo la estamos cerrando por criterio.
    Sin esto, toda alerta INVALIDATED queda sin outcome_rr y es imposible medir
    si la invalidación temprana ahorra pérdidas o corta ganadores a tiempo.
    """
    candle_ts = int(row["candle_ts"])
    days_needed = max(2, math.ceil((now_ts - candle_ts) / 86400) + 2)
    days_needed = min(days_needed, VALIDATION_FETCH_MAX_DAYS)

    tf_seconds = timeframe_to_seconds(TRADING_TIMEFRAME)
    candles_per_day = max(1, int(86400 / tf_seconds))
    candles_needed = min(days_needed * candles_per_day + 10, 1000)

    candles = fetch_klines(str(row["symbol"]), TRADING_TIMEFRAME, candles_needed, now_ts=now_ts)
    if candles is None or candles.empty:
        return None

    candles = candles.copy()
    candles["ts_epoch"] = candles["ts"].astype("int64") // 10**9
    future = candles[candles["ts_epoch"] > candle_ts].copy()
    if future.empty:
        return None

    entry_price = float(row["entry_price"])
    stop_loss = float(row["stop_loss"])
    tp1 = float(row["tp1"] if row["tp1"] is not None else row["take_profit"])
    tp2 = float(row["tp2"] if row["tp2"] is not None else row["take_profit"])
    side = str(row["side"])

    outcome = simulate_alert_outcome(
        future_candles=future,
        entry_price=entry_price,
        stop_loss=stop_loss,
        tp1=tp1,
        tp2=tp2,
        side=side,
        expired=False,
    )
    if outcome is not None:
        # SL o TP ya se tocaron de forma real: esto es un cierre, no una
        # invalidación discrecional por tesis rota.
        outcome["outcome_rr"] = _outcome_rr(side, entry_price, float(outcome["outcome_price"]), stop_loss)
        return outcome

    # Ni SL ni TP tocados todavía: la cerramos por criterio, así que el
    # outcome_rr queda a mercado (mark-to-market) en el momento del cierre.
    last_close = float(future.iloc[-1]["Close"])
    return {
        "result": "INVALIDATED_EARLY",
        "status": INVALIDATED,
        "outcome_price": last_close,
        "bars_to_outcome": len(future),
        "tp1_hit": 0,
        "tp2_hit": 0,
        "close_at_expiry": None,
        "outcome_note": "Tesis invalidada antes de tocar SL/TP; R a mercado en el cierre discrecional",
        "outcome_rr": _outcome_rr(side, entry_price, last_close, stop_loss),
    }


def invalidate_old_alerts(conn: sqlite3.Connection, candidate: Dict[str, Any]) -> None:
    rows = conn.execute(
        """
        SELECT *
        FROM alerts
        WHERE symbol = ?
          AND side = ?
          AND timeframe = ?
          AND status = ?
        ORDER BY sent_at DESC
        """,
        (candidate["symbol"], candidate["side"], candidate["timeframe"], ACTIVE),
    ).fetchall()

    now_ts = int(time.time())
    for row in rows:
        reason = None
        side = candidate["side"]
        if not candidate.get("macro_ok", True):
            reason = "Confirmación macro perdida"
        elif not candidate.get("timing_ok", True):
            reason = "Timing de entrada perdido"
        elif side == SIDE_LONG and candidate["regime"] != "BULL_STACK":
            reason = "Régimen alcista perdido"
        elif side == SIDE_SHORT and candidate["regime"] != "BEAR_STACK":
            reason = "Régimen bajista perdido"
        elif side == SIDE_LONG and candidate["entry_price"] <= float(row["stop_loss"]):
            reason = "Stop técnico vulnerado"
        elif side == SIDE_SHORT and candidate["entry_price"] >= float(row["stop_loss"]):
            reason = "Stop técnico vulnerado"
        elif side == SIDE_LONG and candidate["rsi"] < 40:
            reason = "RSI debilitado"
        elif side == SIDE_SHORT and candidate["rsi"] > 60:
            reason = "RSI debilitado"
        elif side == SIDE_LONG and candidate["entry_price"] < float(row["entry_price"]) - max(candidate["atr"], candidate["entry_price"] * 0.01):
            reason = "Precio deteriorado"
        elif side == SIDE_SHORT and candidate["entry_price"] > float(row["entry_price"]) + max(candidate["atr"], candidate["entry_price"] * 0.01):
            reason = "Precio deteriorado"

        if not reason:
            continue

        outcome = resolve_price_outcome_since_alert(row, now_ts)
        if outcome is None:
            # No se pudo reconstruir el precio real (fallo de red/API): cae al
            # comportamiento anterior, sin outcome_rr, en vez de bloquear la invalidación.
            conn.execute(
                """
                UPDATE alerts
                SET status = ?, invalidated_at = ?, invalidation_reason = ?
                WHERE id = ?
                """,
                (INVALIDATED, now_ts, reason, row["id"]),
            )
            continue

        if outcome["status"] == CLOSED:
            # El precio ya había tocado SL/TP antes de que detectáramos el
            # cambio de tesis: es un cierre real, no una invalidación discrecional.
            conn.execute(
                """
                UPDATE alerts
                SET status = ?,
                    invalidated_at = ?,
                    invalidation_reason = ?,
                    validation_status = ?,
                    validation_result = ?,
                    validated_at = ?,
                    outcome_price = ?,
                    outcome_rr = ?,
                    bars_to_outcome = ?,
                    tp1_hit = ?,
                    tp2_hit = ?,
                    close_at_expiry = ?,
                    outcome_note = ?
                WHERE id = ?
                """,
                (
                    CLOSED, now_ts, reason,
                    VALIDATION_RESOLVED, outcome["result"], now_ts,
                    outcome["outcome_price"], outcome["outcome_rr"], outcome["bars_to_outcome"],
                    outcome["tp1_hit"], outcome["tp2_hit"], outcome["close_at_expiry"], outcome["outcome_note"],
                    row["id"],
                ),
            )
        else:
            conn.execute(
                """
                UPDATE alerts
                SET status = ?,
                    invalidated_at = ?,
                    invalidation_reason = ?,
                    validation_status = ?,
                    validation_result = ?,
                    validated_at = ?,
                    outcome_price = ?,
                    outcome_rr = ?,
                    bars_to_outcome = ?,
                    tp1_hit = ?,
                    tp2_hit = ?,
                    outcome_note = ?
                WHERE id = ?
                """,
                (
                    INVALIDATED, now_ts, reason,
                    VALIDATION_RESOLVED, outcome["result"], now_ts,
                    outcome["outcome_price"], outcome["outcome_rr"], outcome["bars_to_outcome"],
                    outcome["tp1_hit"], outcome["tp2_hit"], outcome["outcome_note"],
                    row["id"],
                ),
            )
    conn.commit()


def is_material_improvement(candidate: Dict[str, Any], row: sqlite3.Row) -> bool:
    score_better = candidate["score"] >= float(row["score"]) + 1.0
    rr_better = candidate["rr_ratio"] >= float(row["rr_ratio"]) + 0.20
    fib_better = candidate["fib_zone"] in {"0.500-0.618", "0.618-0.786"} and row["fib_zone"] == "0.382-0.500"
    fresh_cross = candidate.get("bullish_cross", False) or candidate.get("bearish_cross", False)
    return score_better or rr_better or fib_better or fresh_cross


def is_similar_setup(candidate: Dict[str, Any], row: sqlite3.Row) -> bool:
    if row["setup_hash"] == candidate["setup_hash"]:
        return True

    score = 0.0
    if row["regime"] == candidate["regime"]:
        score += 0.35
    if row["rsi_bucket"] == candidate["rsi_bucket"]:
        score += 0.15
    if row["fib_zone"] == candidate["fib_zone"]:
        score += 0.20
    if row["price_bucket"] == candidate["price_bucket"]:
        score += 0.20

    price_close = abs(float(row["entry_price"]) - candidate["entry_price"]) <= max(candidate["atr"] * 0.8, candidate["entry_price"] * 0.006)
    if price_close:
        score += 0.10

    return score >= 0.75


def blocked_by_legacy_cooldown(conn: sqlite3.Connection, symbol: str, now_ts: int) -> bool:
    row = conn.execute(
        "SELECT sent_at FROM legacy_symbol_cooldowns WHERE symbol = ?",
        (symbol,),
    ).fetchone()
    if not row:
        return False
    return (now_ts - int(row["sent_at"])) < COOLDOWN_HOURS * 3600


def is_circuit_broken(conn: sqlite3.Connection, symbol: str, side: str, now_ts: int) -> Tuple[bool, int]:
    """Cuenta invalidaciones discrecionales (status=INVALIDATED, no CLOSED por
    SL/TP real) de este symbol+side dentro de la ventana. Si supera el umbral,
    bloquea nuevas alertas hasta que las invalidaciones recientes salgan de la
    ventana por sí solas — sin estado persistido aparte."""
    if not ENABLE_CIRCUIT_BREAKER:
        return False, 0
    cutoff = now_ts - CIRCUIT_BREAKER_WINDOW_HOURS * 3600
    row = conn.execute(
        """
        SELECT COUNT(*) AS c FROM alerts
        WHERE symbol = ? AND side = ? AND status = ? AND invalidated_at >= ?
        """,
        (symbol, side, INVALIDATED, cutoff),
    ).fetchone()
    count = row["c"]
    return count >= CIRCUIT_BREAKER_MAX_INVALIDATIONS, count


def should_send_alert(conn: sqlite3.Connection, candidate: Dict[str, Any]) -> Tuple[bool, Optional[int], str]:
    now_ts = int(time.time())
    cutoff = now_ts - (COOLDOWN_HOURS * 3600)

    broken, invalidation_count = is_circuit_broken(conn, candidate["symbol"], candidate["side"], now_ts)
    if broken:
        return (
            False,
            None,
            f"Circuit breaker: {invalidation_count} invalidaciones en {CIRCUIT_BREAKER_WINDOW_HOURS}h",
        )

    if blocked_by_legacy_cooldown(conn, candidate["symbol"], now_ts):
        return False, None, "Cooldown heredado aún vigente"

    rows = conn.execute(
        """
        SELECT *
        FROM alerts
        WHERE symbol = ?
          AND side = ?
          AND timeframe = ?
          AND sent_at >= ?
          AND status = ?
        ORDER BY sent_at DESC
        """,
        (candidate["symbol"], candidate["side"], candidate["timeframe"], cutoff, ACTIVE),
    ).fetchall()

    if not rows:
        return True, None, "Sin alerta similar activa"

    for row in rows:
        if is_similar_setup(candidate, row):
            if is_material_improvement(candidate, row):
                return True, int(row["id"]), "Mejora material sobre alerta activa"
            return False, int(row["id"]), "Setup similar dentro de 24h"

    return True, None, "No hay setup comparable en 24h"


def save_alert(conn: sqlite3.Connection, candidate: Dict[str, Any], improved_from_alert_id: Optional[int]) -> None:
    now_ts = int(time.time())
    tf_seconds = timeframe_to_seconds(candidate["timeframe"])
    expiry_ts = int(candidate["candle_ts"] + ALERT_FORWARD_BARS * tf_seconds)

    conn.execute(
        """
        INSERT INTO alerts (
            symbol, cg_id, side, timeframe, setup_key, setup_hash, regime, rsi_bucket,
            fib_zone, price_bucket, candle_ts, entry_price, stop_loss, take_profit,
            rr_ratio, score, adx, rsi, atr, reasons_json, status, sent_at,
            improved_from_alert_id, tp1, tp2, tp1_rr, tp2_rr, move_to_be_rr,
            breakeven_trigger, risk_multiplier, expiry_ts, validation_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            candidate["symbol"],
            candidate["cg_id"],
            candidate["side"],
            candidate["timeframe"],
            candidate["setup_key"],
            candidate["setup_hash"],
            candidate["regime"],
            candidate["rsi_bucket"],
            candidate["fib_zone"],
            candidate["price_bucket"],
            candidate["candle_ts"],
            candidate["entry_price"],
            candidate["stop_loss"],
            candidate["take_profit"],
            candidate["rr_ratio"],
            candidate["score"],
            candidate["adx"],
            candidate["rsi"],
            candidate["atr"],
            json.dumps(candidate["reasons"], ensure_ascii=False),
            ACTIVE,
            now_ts,
            improved_from_alert_id,
            candidate.get("tp1"),
            candidate.get("tp2"),
            candidate.get("tp1_rr"),
            candidate.get("tp2_rr"),
            candidate.get("move_to_be_rr"),
            candidate.get("breakeven_trigger"),
            candidate.get("risk_multiplier"),
            expiry_ts,
            VALIDATION_PENDING,
        ),
    )
    conn.commit()


# ── Ranking y selección ───────────────────────────────────────────────────────
def validate_rsi_confirmation(rsi: float, adx: float, regime: str) -> Tuple[bool, str]:
    """
    CHANGE 2: RSI Confirmation Layer
    Rechaza RSI extremos (>65 o <35) sin confirmación de trend fuerte (ADX).
    Previene falsos positivos en mercados sin tendencia.
    
    Args:
        rsi: Valor del RSI (0-100)
        adx: Valor del ADX (0-100)
        regime: BEAR_STACK, BULL_STACK, o MIXED
    
    Returns:
        (is_valid, reason_if_invalid)
    """
    # Rango normal (30-70): siempre válido
    if 30 <= rsi <= 70:
        return True, ""
    
    # Extremos requieren trend fuerte
    is_extreme = rsi > RSI_EXTREME_THRESHOLD or rsi < (100 - RSI_EXTREME_THRESHOLD)
    
    if is_extreme and adx < MIN_ADX_FOR_RSI_EXTREME:
        return False, f"RSI {rsi:.1f} extremo sin trend (ADX {adx:.1f} < {MIN_ADX_FOR_RSI_EXTREME})"
    
    # MIXED regime + RSI extremo: siempre rechazar
    if regime == "MIXED" and is_extreme:
        return False, f"RSI {rsi:.1f} extremo en régimen ambiguo (MIXED)"
    
    return True, ""


def validate_adx_minimum(adx: float) -> Tuple[bool, str]:
    """
    CHANGE 2: ADX Minimum Gate
    Rechaza setups sin confirmación de trend.
    ADX < 25 = 100% invalidación en datos históricos.
    
    Args:
        adx: Valor del ADX
    
    Returns:
        (is_valid, reason_if_invalid)
    """
    if adx < MIN_ADX:
        return False, f"ADX {adx:.1f} demasiado bajo (mínimo {MIN_ADX})"
    return True, ""


def validate_rsi_band_short(rsi: float, side: str) -> Tuple[bool, str]:
    """
    Gate validado por walk-forward: para SHORT, RSI fuera de [RSI_BAND_SHORT_MIN,
    RSI_BAND_SHORT_MAX) tiene expectancy negativa out-of-sample (backtest 12m).
    No aplica a LONG por falta de muestra (solo 107/994 señales del backtest).
    """
    if side != SIDE_SHORT:
        return True, ""
    if RSI_BAND_SHORT_MIN <= rsi < RSI_BAND_SHORT_MAX:
        return True, ""
    return False, f"RSI {rsi:.1f} fuera de banda validada [{RSI_BAND_SHORT_MIN:.0f}-{RSI_BAND_SHORT_MAX:.0f}) para short"


def validate_fib_outside_short(fib_zone_value: str, side: str) -> Tuple[bool, str]:
    """
    Gate validado por walk-forward: para SHORT, entradas dentro de zona Fibonacci
    (0.382-0.786) tienen expectancy negativa out-of-sample (backtest 12m), aunque
    con muestra chica. La mayoría de señales ya caen en OUTSIDE.
    """
    if side != SIDE_SHORT:
        return True, ""
    if fib_zone_value == "OUTSIDE":
        return True, ""
    return False, f"Entrada dentro de zona Fibonacci ({fib_zone_value}) para short"


def validate_vwap_proximity_short(vwap_distance_pct: float, side: str) -> Tuple[bool, str]:
    """
    Gate validado por walk-forward: para SHORT, entradas con |distancia a VWAP|
    > MAX_VWAP_DISTANCE_SHORT_PCT rinden negativo en ambas mitades del split
    (in-sample y out-of-sample) — evita perseguir precio ya sobreextendido.
    """
    if side != SIDE_SHORT:
        return True, ""
    if abs(vwap_distance_pct) <= MAX_VWAP_DISTANCE_SHORT_PCT:
        return True, ""
    return False, f"Distancia a VWAP {vwap_distance_pct:+.1f}% sobreextendida para short (máx {MAX_VWAP_DISTANCE_SHORT_PCT:.1f}%)"


def validate_regime_filter(regime: str) -> Tuple[bool, str]:
    """
    CHANGE 3: Rechaza MIXED regime
    MIXED regime causó 100% invalidación en datos históricos.
    
    Args:
        regime: BEAR_STACK, BULL_STACK, o MIXED
    
    Returns:
        (is_valid, reason_if_invalid)
    """
    if regime == "MIXED" and not ALLOW_MIXED_REGIME:
        return False, f"Régimen ambiguo ({regime}) - esperar claridad"
    return True, ""


def validate_entry_window(
    current_price: float,
    entry_price: float,
    max_slip_pct: float = MAX_ENTRY_SLIP_PCT
) -> Tuple[bool, str]:
    """
    PHASE 2 CHANGE 6: Entry Window Gate
    Valida que entry sea alcanzable (precio actual cerca del entry planificado).
    Previene alertas donde el timing ya pasó.
    
    Args:
        current_price: Precio actual del mercado
        entry_price: Precio de entry planificado
        max_slip_pct: % máximo de slip permitido (default 2%)
    
    Returns:
        (is_valid, reason_if_invalid)
    """
    if current_price <= 0 or entry_price <= 0:
        return True, ""  # Sin validación si datos incompletos
    
    # Distancia al entry (%)
    entry_distance = abs(current_price - entry_price) / entry_price * 100
    
    # Si ya se pasó mucho del entry, rechazar
    if entry_distance > max_slip_pct:
        return False, f"Ventana de entrada cerrada (slip {entry_distance:.2f}% > {max_slip_pct}%)"
    
    return True, ""


def compute_rank_score(candidate: Dict[str, Any]) -> Tuple[float, List[str]]:
    notes: List[str] = []
    rank = 0.0
    side = candidate["side"]

    rank += candidate["score"] * 9.0
    notes.append(f"score {candidate['score']:.2f}")

    adx_component = min(candidate["adx"], 40.0) * 0.6
    rank += adx_component
    notes.append(f"adx {candidate['adx']:.1f}")

    ideal_rsi = 57.0 if side == SIDE_LONG else 43.0
    rsi_alignment = max(0.0, 1.0 - abs(candidate["rsi"] - ideal_rsi) / 14.0)
    rsi_component = rsi_alignment * 6.0
    rank += rsi_component
    notes.append(f"rsi-fit {rsi_component:.2f}")

    rr_component = min(candidate["rr_ratio"], 3.2) * 2.2
    rank += rr_component
    notes.append(f"rr {candidate['rr_ratio']:.2f}")

    fib_bonus_map = {
        "OUTSIDE": -2.0,
        "0.382-0.500": 0.8,
        "0.500-0.618": 2.0,
        "0.618-0.786": 1.5,
    }
    fib_component = fib_bonus_map.get(candidate["fib_zone"], 0.0)
    rank += fib_component
    notes.append(f"fib {candidate['fib_zone']}")

    if candidate.get("bullish_cross") or candidate.get("bearish_cross"):
        rank += 2.5
        notes.append("cruce reciente")

    if side == SIDE_LONG:
        risk_pct = max((candidate["entry_price"] - candidate["stop_loss"]) / max(candidate["entry_price"], 1e-9), 0.0)
    else:
        risk_pct = max((candidate["stop_loss"] - candidate["entry_price"]) / max(candidate["entry_price"], 1e-9), 0.0)

    if risk_pct < 0.006:
        rank -= 1.5
        notes.append("stop estrecho")
    elif risk_pct < 0.01:
        rank -= 0.5
        notes.append("stop ajustado")

    if candidate["symbol"] in {"BTC", "ETH"}:
        rank += 1.25
        notes.append("major")

    if row_side_distance(candidate) <= 0.8:
        rank -= 1.2
        notes.append("cerca nivel estructural")

    rank += float(candidate.get("rank_adjustment", 0.0))
    if candidate.get("rank_adjustment", 0.0):
        notes.append(f"ajuste macro/timing {candidate['rank_adjustment']:+.2f}")

    if candidate.get("alert_profile") == "TACTICAL":
        rank -= 6.0
        notes.append("táctica 2/3")
    elif candidate.get("confirmations_passed", 0) < 3:
        rank -= 50.0
        notes.append("sin 3/3 confirmaciones")

    return round(rank, 2), notes


def rank_candidates(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    for candidate in candidates:
        clone = dict(candidate)
        rank_score, rank_notes = compute_rank_score(clone)
        clone["rank_score"] = rank_score
        clone["rank_notes"] = rank_notes
        ranked.append(clone)

    ranked.sort(
        key=lambda item: (
            item["rank_score"],
            item["score"],
            item["adx"],
            item["rr_ratio"],
        ),
        reverse=True,
    )
    return ranked


def select_ranked_candidates(ranked: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    if not ENABLE_RANKING:
        return ranked, []

    selected: List[Dict[str, Any]] = []
    deferred: List[Dict[str, Any]] = []
    group_counts: Dict[str, int] = {}

    for candidate in ranked:
        group_name = candidate["asset_group"]
        if len(selected) >= MAX_ALERTS_PER_RUN:
            deferred.append(candidate)
            continue
        if group_counts.get(group_name, 0) >= MAX_ALERTS_PER_GROUP:
            deferred.append(candidate)
            continue

        selected.append(candidate)
        group_counts[group_name] = group_counts.get(group_name, 0) + 1

    return selected, deferred


def build_human_signal_summary(candidate: Dict[str, Any]) -> Dict[str, str]:
    macro_eval = candidate.get("macro", {})
    side = candidate["side"]
    caution_level = str(macro_eval.get("caution_level", "NORMAL")).upper()
    barrier_near = bool(macro_eval.get("barrier_near", False))
    fast_exit_mode = bool(macro_eval.get("fast_exit_mode", False))
    timing_points = float(candidate.get("timing", {}).get("points", 0.0))
    final_score = float(candidate.get("score", 0.0))
    adx = float(candidate.get("adx", 0.0))
    exec_state = str(candidate.get("execution_state", "NOT_CHECKED"))
    if candidate.get("alert") and exec_state == "CAUTION":
        action = "compra" if side == SIDE_LONG else "venta"
        return {
            "label": f"{side_label(side)} EJECUTABLE CON CAUTELA",
            "reading": "La señal técnica existe, pero la calidad de entrada ya no es perfecta al precio actual.",
            "main_risk": str(candidate.get("execution_decision", "El precio ya avanzó o el R:R se redujo.")),
            "recommendation": f"Considerar {action} solo con tamaño reducido y gestión rápida; no perseguir si sigue alejándose.",
        }

    if candidate.get("alert") and candidate.get("alert_profile") == "TACTICAL":
        if side == SIDE_LONG:
            return {
                "label": "COMPRA TÁCTICA",
                "reading": "La estructura de 4H y el timing de 15m son fuertes, aunque el diario aún no está totalmente alineado.",
                "main_risk": "El principal riesgo es que el 1D siga pesado y limite la extensión del movimiento.",
                "recommendation": "Ejecutar solo como trade táctico, con tamaño reducido y gestión rápida en TP1/BE.",
            }
        return {
            "label": "VENTA TÁCTICA",
            "reading": "La presión de 4H y el timing de 15m son sólidos, aunque el diario aún no confirma todo el escenario.",
            "main_risk": "El principal riesgo es un rebote del 1D que frene la continuación bajista.",
            "recommendation": "Ejecutar solo como trade táctico, con tamaño reducido y gestión rápida en TP1/BE.",
        }

    if side == SIDE_LONG:
        strong_label = "COMPRA FUERTE"
        valid_label = "COMPRA VÁLIDA"
        caution_label = "COMPRA CON CAUTELA"
        weak_label = "SEÑAL DE COMPRA, PERO DÉBIL"
        macro_conflict = "SETUP ALCISTA, PERO CONTRA MACRO"
        no_setup = "AÚN NO HAY SETUP OPERABLE"
        discard = "DESCARTAR"
        if candidate.get("macro_ok") and candidate.get("setup_ok") and candidate.get("timing_ok"):
            if final_score >= 8.0 and timing_points >= 4.0 and adx >= 25 and not barrier_near and caution_level not in {"HIGH", "EXTREME"}:
                label = strong_label
                reading = "El activo mantiene contexto favorable, setup sólido y timing aceptable."
                recommendation = "Se puede considerar entrada, respetando stop y sin perseguir demasiado el precio."
            elif final_score >= 6.8:
                label = valid_label
                reading = "La señal de compra está confirmada y el contexto técnico acompaña."
                recommendation = "Entrada posible, idealmente sin perseguir demasiado el precio y respetando el stop."
            else:
                label = caution_label
                reading = "Hay señal de compra, pero con advertencias que justifican una ejecución prudente."
                recommendation = "Se puede operar con cautela; mejor si confirma continuidad o aparece un pullback corto."
        elif candidate.get("macro_ok") and candidate.get("setup_ok") and not candidate.get("timing_ok"):
            label = weak_label
            reading = "El contexto y el setup acompañan, pero el momento de entrada aún no convence."
            recommendation = "No entrar todavía. Esperar que el 15m confirme mejor o que el precio mejore la entrada."
        elif not candidate.get("macro_ok") and candidate.get("setup_ok"):
            label = macro_conflict
            reading = "La estructura operativa existe, pero el contexto diario no acompaña."
            recommendation = "Solo vigilar. Evitar longs agresivos mientras el diario no mejore."
        elif candidate.get("macro_ok") and not candidate.get("setup_ok"):
            label = no_setup
            reading = "El contexto permite longs, pero el 4H todavía no confirma una oportunidad limpia."
            recommendation = "Esperar a que el 4H reconstruya mejor la estructura antes de operar."
        else:
            label = discard
            reading = "La señal no tiene suficiente respaldo entre contexto, setup y timing."
            recommendation = "No operar este activo por ahora."

        if not candidate.get("timing_ok"):
            main_risk = "El timing de entrada sigue flojo y podrías entrar tarde o con poco impulso."
        elif not candidate.get("macro_ok"):
            main_risk = "El contexto diario no acompaña y el precio puede rechazar aunque el 4H luzca bien."
        elif barrier_near:
            main_risk = "Hay resistencia macro cerca y el precio podría frenarse antes de desarrollar el movimiento."
        elif candidate.get("volume_divergence"):
            main_risk = "El impulso muestra divergencia y aumenta la probabilidad de retroceso."
        elif float(candidate.get("distance_to_swing_high_pct", 9.0)) <= 0.8:
            main_risk = "El precio está muy cerca del swing high reciente y puede reaccionar allí."
        elif fast_exit_mode:
            main_risk = "El escenario exige gestión táctica; la posición no debería darse mucho espacio."
        else:
            main_risk = "El riesgo técnico parece controlado mientras respete el stop."
    else:
        strong_label = "VENTA FUERTE"
        valid_label = "VENTA VÁLIDA"
        caution_label = "VENTA CON CAUTELA"
        weak_label = "SEÑAL DE VENTA, PERO DÉBIL"
        macro_conflict = "SETUP BAJISTA, PERO CONTRA MACRO"
        no_setup = "AÚN NO HAY SETUP OPERABLE"
        discard = "DESCARTAR"
        if candidate.get("macro_ok") and candidate.get("setup_ok") and candidate.get("timing_ok"):
            if final_score >= 8.0 and timing_points >= 4.0 and adx >= 25 and not barrier_near and caution_level not in {"HIGH", "EXTREME"}:
                label = strong_label
                reading = "El activo mantiene presión bajista limpia, setup sólido y timing aceptable."
                recommendation = "Se puede considerar short, respetando stop y evitando vender demasiado extendido."
            elif final_score >= 6.8:
                label = valid_label
                reading = "La señal de venta está confirmada y el contexto técnico acompaña."
                recommendation = "Short posible, idealmente sin perseguir demasiado la caída y respetando el stop."
            else:
                label = caution_label
                reading = "Hay señal de venta, pero con advertencias que justifican ejecución prudente."
                recommendation = "Se puede operar con cautela; mejor si confirma continuidad o aparece un rebote corto."
        elif candidate.get("macro_ok") and candidate.get("setup_ok") and not candidate.get("timing_ok"):
            label = weak_label
            reading = "El contexto y el setup acompañan, pero el momento de entrada aún no convence."
            recommendation = "No entrar todavía. Esperar que el 15m confirme mejor o que el precio mejore la entrada."
        elif not candidate.get("macro_ok") and candidate.get("setup_ok"):
            label = macro_conflict
            reading = "La estructura operativa existe, pero el contexto diario no acompaña."
            recommendation = "Solo vigilar. Evitar shorts agresivos mientras el diario no mejore."
        elif candidate.get("macro_ok") and not candidate.get("setup_ok"):
            label = no_setup
            reading = "El contexto permite shorts, pero el 4H todavía no confirma una oportunidad limpia."
            recommendation = "Esperar a que el 4H reconstruya mejor la estructura antes de operar."
        else:
            label = discard
            reading = "La señal no tiene suficiente respaldo entre contexto, setup y timing."
            recommendation = "No operar este activo por ahora."

        if not candidate.get("timing_ok"):
            main_risk = "El timing de entrada sigue flojo y podrías vender tarde o contra un rebote."
        elif not candidate.get("macro_ok"):
            main_risk = "El contexto diario no acompaña y el precio puede rebotar aunque el 4H luzca bien."
        elif barrier_near:
            main_risk = "Hay soporte macro cerca y el precio podría frenarse antes de desarrollar la caída."
        elif candidate.get("volume_divergence"):
            main_risk = "La caída muestra divergencia y aumenta la probabilidad de rebote."
        elif float(candidate.get("distance_to_swing_low_pct", 9.0)) <= 0.8:
            main_risk = "El precio está muy cerca del swing low reciente y puede reaccionar allí."
        elif fast_exit_mode:
            main_risk = "El escenario exige gestión táctica; la posición no debería darse mucho espacio."
        else:
            main_risk = "El riesgo técnico parece controlado mientras respete el stop."

    return {
        "label": label,
        "reading": reading,
        "main_risk": main_risk,
        "recommendation": recommendation,
    }


def sort_watch_candidates(watch_candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ranked = []
    for candidate in watch_candidates:
        clone = dict(candidate)
        clone["human_summary"] = build_human_signal_summary(clone)
        clone["watch_priority"] = round(
            float(clone.get("setup_score", clone.get("score", 0.0))) * 2.0
            + float(clone.get("score", 0.0))
            + (1.0 if clone.get("macro_ok") else 0.0)
            + (0.5 if clone.get("timing_ok") else 0.0)
            + min(float(clone.get("adx", 0.0)), 30.0) * 0.05,
            2,
        )
        ranked.append(clone)

    ranked.sort(
        key=lambda item: (
            item.get("watch_priority", 0.0),
            item.get("setup_score", item.get("score", 0.0)),
            item.get("score", 0.0),
            item.get("adx", 0.0),
        ),
        reverse=True,
    )
    return ranked


# ── Validación de cumplimiento ────────────────────────────────────────────────
def _outcome_rr(side: str, entry: float, exit_price: float, stop_loss: float) -> float:
    if side == SIDE_LONG:
        risk = max(entry - stop_loss, 1e-9)
        return round((exit_price - entry) / risk, 4)
    risk = max(stop_loss - entry, 1e-9)
    return round((entry - exit_price) / risk, 4)


def simulate_alert_outcome(
    future_candles: pd.DataFrame,
    entry_price: float,
    stop_loss: float,
    tp1: float,
    tp2: float,
    side: str,
    expired: bool,
) -> Optional[Dict[str, Any]]:
    if future_candles is None or future_candles.empty:
        return None

    for idx, row in future_candles.reset_index(drop=True).iterrows():
        low = float(row["Low"])
        high = float(row["High"])
        close = float(row["Close"])
        candle_num = idx + 1

        if side == SIDE_LONG:
            if low <= stop_loss:
                return {
                    "result": "SL_HIT",
                    "status": CLOSED,
                    "outcome_price": stop_loss,
                    "bars_to_outcome": candle_num,
                    "tp1_hit": 0,
                    "tp2_hit": 0,
                    "close_at_expiry": None,
                    "outcome_note": "SL tocado antes de objetivos",
                }
            if high >= tp2:
                return {
                    "result": "TP2_HIT",
                    "status": CLOSED,
                    "outcome_price": tp2,
                    "bars_to_outcome": candle_num,
                    "tp1_hit": 1,
                    "tp2_hit": 1,
                    "close_at_expiry": None,
                    "outcome_note": "TP2 alcanzado",
                }
            if high >= tp1:
                return {
                    "result": "TP1_HIT",
                    "status": CLOSED,
                    "outcome_price": tp1,
                    "bars_to_outcome": candle_num,
                    "tp1_hit": 1,
                    "tp2_hit": 0,
                    "close_at_expiry": None,
                    "outcome_note": "TP1 alcanzado",
                }
        else:
            if high >= stop_loss:
                return {
                    "result": "SL_HIT",
                    "status": CLOSED,
                    "outcome_price": stop_loss,
                    "bars_to_outcome": candle_num,
                    "tp1_hit": 0,
                    "tp2_hit": 0,
                    "close_at_expiry": None,
                    "outcome_note": "SL tocado antes de objetivos",
                }
            if low <= tp2:
                return {
                    "result": "TP2_HIT",
                    "status": CLOSED,
                    "outcome_price": tp2,
                    "bars_to_outcome": candle_num,
                    "tp1_hit": 1,
                    "tp2_hit": 1,
                    "close_at_expiry": None,
                    "outcome_note": "TP2 alcanzado",
                }
            if low <= tp1:
                return {
                    "result": "TP1_HIT",
                    "status": CLOSED,
                    "outcome_price": tp1,
                    "bars_to_outcome": candle_num,
                    "tp1_hit": 1,
                    "tp2_hit": 0,
                    "close_at_expiry": None,
                    "outcome_note": "TP1 alcanzado",
                }

    if expired:
        return {
            "result": "EXPIRED",
            "status": EXPIRED,
            "outcome_price": close,
            "bars_to_outcome": len(future_candles),
            "tp1_hit": 0,
            "tp2_hit": 0,
            "close_at_expiry": close,
            "outcome_note": "Horizonte agotado sin TP/SL",
        }

    return None


def validate_open_alerts(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT *
        FROM alerts
        WHERE status = ?
          AND validation_status = ?
        ORDER BY sent_at ASC
        """,
        (ACTIVE, VALIDATION_PENDING),
    ).fetchall()

    if not rows:
        return []

    now_ts = int(time.time())
    grouped: Dict[str, List[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(str(row["symbol"]), []).append(row)

    resolved: List[Dict[str, Any]] = []
    tf_seconds = timeframe_to_seconds(TRADING_TIMEFRAME)
    candles_per_day = max(1, int(86400 / tf_seconds))

    for symbol, group in grouped.items():
        oldest_ts = min(int(r["candle_ts"]) for r in group)
        days_needed = max(2, math.ceil((now_ts - oldest_ts) / 86400) + 2)
        days_needed = min(days_needed, VALIDATION_FETCH_MAX_DAYS)
        candles_needed = min(days_needed * candles_per_day + 10, 1000)
        candles = fetch_klines(symbol, TRADING_TIMEFRAME, candles_needed, now_ts=now_ts)
        if candles is None or candles.empty:
            continue

        candles = candles.copy()
        candles["ts_epoch"] = candles["ts"].astype("int64") // 10**9

        for row in group:
            candle_ts = int(row["candle_ts"])
            expiry_ts = int(row["expiry_ts"] or (candle_ts + ALERT_FORWARD_BARS * tf_seconds))
            horizon_bars = max(1, int(round((expiry_ts - candle_ts) / tf_seconds)))

            future = candles[
                (candles["ts_epoch"] > candle_ts) &
                (candles["ts_epoch"] <= expiry_ts)
            ].head(horizon_bars).copy()

            expired = now_ts >= expiry_ts
            outcome = simulate_alert_outcome(
                future_candles=future,
                entry_price=float(row["entry_price"]),
                stop_loss=float(row["stop_loss"]),
                tp1=float(row["tp1"] if row["tp1"] is not None else row["take_profit"]),
                tp2=float(row["tp2"] if row["tp2"] is not None else row["take_profit"]),
                side=str(row["side"]),
                expired=expired,
            )
            if outcome is None:
                continue

            outcome_rr = _outcome_rr(str(row["side"]), float(row["entry_price"]), float(outcome["outcome_price"]), float(row["stop_loss"]))
            conn.execute(
                """
                UPDATE alerts
                SET status = ?,
                    validation_status = ?,
                    validation_result = ?,
                    validated_at = ?,
                    outcome_price = ?,
                    outcome_rr = ?,
                    bars_to_outcome = ?,
                    tp1_hit = ?,
                    tp2_hit = ?,
                    close_at_expiry = ?,
                    outcome_note = ?
                WHERE id = ?
                """,
                (
                    outcome["status"],
                    VALIDATION_RESOLVED,
                    outcome["result"],
                    now_ts,
                    outcome["outcome_price"],
                    outcome_rr,
                    outcome["bars_to_outcome"],
                    outcome["tp1_hit"],
                    outcome["tp2_hit"],
                    outcome["close_at_expiry"],
                    outcome["outcome_note"],
                    int(row["id"]),
                ),
            )
            resolved.append(
                {
                    "id": int(row["id"]),
                    "symbol": row["symbol"],
                    "side": row["side"],
                    "result": outcome["result"],
                    "outcome_rr": outcome_rr,
                    "tp1_hit": outcome["tp1_hit"],
                    "tp2_hit": outcome["tp2_hit"],
                }
            )

    conn.commit()
    return resolved



def format_outcome_message(row: sqlite3.Row) -> str:
    esc = html.escape
    side = str(row["side"])
    result = str(row["validation_result"])
    rr = float(row["outcome_rr"] or 0.0)

    if result == "TP2_HIT":
        headline = "✅ Objetivo completo cumplido"
    elif result == "TP1_HIT":
        headline = "🟡 Parcial cumplida"
    elif result == "SL_HIT":
        headline = "❌ Setup invalidado (stop tocado)"
    elif result == "INVALIDATED_EARLY":
        headline = "🔄 Cerrado por cambio de tesis (mark-to-market)"
    else:
        headline = "⌛ Horizonte expirado"

    return (
        f"{side_icon(side)} <b>Outcome {esc(side_label(side))}: {esc(str(row['symbol']))}</b>\n"
        f"📌 <b>Resultado:</b> {esc(headline)}\n"
        f"🏁 <b>Estado:</b> {esc(result)}\n"
        f"💵 <b>Salida:</b> ${float(row['outcome_price'] or 0):.4f}\n"
        f"⚖️ <b>Resultado en R:</b> {rr:+.2f}R\n"
        f"📍 <b>Entrada:</b> ${float(row['entry_price']):.4f} | "
        f"SL ${float(row['stop_loss']):.4f} | TP ${float(row['take_profit']):.4f}"
    )

def maybe_notify_validated_alerts(conn: sqlite3.Connection) -> int:
    if not SEND_OUTCOME_UPDATES:
        return 0

    rows = conn.execute(
        """
        SELECT *
        FROM alerts
        WHERE validation_status = ?
          AND validation_notified_at IS NULL
        ORDER BY validated_at ASC
        """,
        (VALIDATION_RESOLVED,),
    ).fetchall()

    notified = 0
    now_ts = int(time.time())
    for row in rows:
        if send_telegram(format_outcome_message(row)):
            conn.execute(
                "UPDATE alerts SET validation_notified_at = ? WHERE id = ?",
                (now_ts, int(row["id"])),
            )
            notified += 1
    conn.commit()
    return notified


# ── Formato de mensajes ───────────────────────────────────────────────────────

def format_message(candidate: Dict[str, Any], decision_reason: str) -> str:
    esc = html.escape
    human = build_human_signal_summary(candidate)
    reasons_text = esc(", ".join(candidate["reasons"]))
    side = candidate["side"]

    rank_line = ""
    if ENABLE_RANKING:
        rank_line = (
            f"🏅 <b>Prioridad:</b> {candidate['rank_score']:.2f}"
            f" | Grupo: {esc(candidate['asset_group'])}\n"
        )

    vwap_dist = candidate.get("vwap_distance_pct", 0.0)
    if side == SIDE_LONG:
        vwap_icon = "🟢" if candidate.get("above_vwap") and abs(vwap_dist) <= 1.5 else ("🟡" if abs(vwap_dist) <= 3.5 else "🔴")
    else:
        vwap_icon = "🟢" if (not candidate.get("above_vwap")) and abs(vwap_dist) <= 1.5 else ("🟡" if abs(vwap_dist) <= 3.5 else "🔴")
    vwap_label = f"{'+' if vwap_dist >= 0 else ''}{vwap_dist:.1f}% vs VWAP ${candidate.get('vwap', 0):.4f}"

    if candidate.get("volume_divergence"):
        vol_label = "⚠️ Divergencia de momentum"
    elif candidate.get("volume_strong"):
        vol_label = "✅ Momentum fuerte"
    else:
        vol_label = "➖ Momentum neutral"

    macro_eval = candidate.get("macro", {})
    timing_eval = candidate.get("timing", {})
    macro_line = (
        f"🌐 <b>Macro 1D:</b> {bool_icon(candidate['macro_ok'])} | "
        f"{esc(macro_eval.get('macro_regime', 'UNSPECIFIED'))} | "
        f"sesgo {esc(macro_eval.get('macro_bias', 'UNSPECIFIED'))}\n"
    )
    timing_line = (
        f"🎯 <b>Timing 15m:</b> {bool_icon(candidate['timing_ok'])} | "
        f"RSI {timing_eval.get('rsi', 0):.2f} | "
        f"VWAP {timing_eval.get('vwap_distance_pct', 0):+.1f}%\n"
    )
    setup_line = f"⚙️ <b>Setup 4H:</b> {bool_icon(candidate['setup_ok'])} | confirmaciones {candidate['confirmations_passed']}/3\n"

    caution_line = ""
    if macro_eval.get("caution_level"):
        caution_line += f"⚠️ <b>Cautela:</b> {esc(str(macro_eval['caution_level']))}\n"
    if macro_eval.get("barrier_label"):
        barrier_name = "Resistencia mayor" if side == SIDE_LONG else "Soporte mayor"
        caution_line += f"🚧 <b>{barrier_name}:</b> {esc(str(macro_eval['barrier_label']))}\n"
    if macro_eval.get("fast_exit_mode"):
        caution_line += "🏃 <b>Gestión:</b> salida rápida\n"
    if macro_eval.get("note"):
        caution_line += f"📝 <b>Nota macro:</b> {esc(str(macro_eval['note']))}\n"

    risk_multiplier = float(candidate.get("risk_multiplier", 1.0))
    exec_data = candidate.get("execution", {})
    exec_state = str(candidate.get("execution_state", "NOT_CHECKED"))
    exec_icon = "🟢" if exec_state == "EXECUTABLE" else ("🟡" if exec_state == "CAUTION" else "🔴")
    signal_price_line = ""
    if exec_data and abs(float(exec_data.get("signal_price", candidate["entry_price"])) - float(candidate["entry_price"])) > max(candidate["entry_price"] * 0.0001, 1e-9):
        signal_price_line = f"📍 <b>Precio señal:</b> ${float(exec_data.get('signal_price', candidate['entry_price'])):.4f} | "
    execution_quality_line = ""
    if exec_data:
        execution_quality_line = (
            f"{exec_icon} <b>Decisión ejecución:</b> {esc(exec_state)} | {esc(str(candidate.get('execution_decision', '')))}\n"
            f"{signal_price_line}<b>Precio actual usado:</b> ${float(exec_data.get('current_price', candidate['entry_price'])):.4f}\n"
            f"⚖️ <b>R:R actual:</b> TP1 {float(exec_data.get('current_rr_tp1', candidate.get('tp1_rr', 0))):.2f}R | "
            f"TP2 {float(exec_data.get('current_rr_tp2', candidate.get('tp2_rr', candidate['rr_ratio']))):.2f}R | "
            f"avance TP1 {float(exec_data.get('progress_to_tp1_pct', 0.0)):.1f}%\n"
        )
    execution_line = (
        f"{execution_quality_line}"
        f"🧪 <b>Plan de salida:</b> TP1 ${candidate.get('tp1', 0):.4f} ({candidate.get('tp1_rr', 0):.2f}R) | "
        f"TP2 ${candidate.get('tp2', candidate['take_profit']):.4f} ({candidate.get('tp2_rr', candidate['rr_ratio']):.2f}R)\n"
        f"🛟 <b>Breakeven:</b> mover SL al tocar ${candidate.get('breakeven_trigger', 0):.4f} "
        f"({candidate.get('move_to_be_rr', 0):.2f}R) | tamaño x{risk_multiplier:.2f}\n"
    )

    barrier_line = (
        f"📏 <b>Espacio táctico:</b> {row_side_distance(candidate):.2f}% hasta "
        f"{'resistencia' if side == SIDE_LONG else 'soporte'} estructural\n"
    )

    profile_label = "LÁSER" if candidate.get("alert_profile") == "FULL" else ("TÁCTICA" if candidate.get("alert_profile") == "TACTICAL" else "WATCH")
    return (
        f"{side_icon(side)} <b>ALERTA {esc(side)} {esc(profile_label)}: {esc(candidate['symbol'])}</b>\n"
        f"🗣️ <b>Lectura:</b> {esc(human['label'])}\n\n"
        f"📌 <b>Resumen:</b> {esc(human['reading'])}\n"
        f"⚠️ <b>Riesgo principal:</b> {esc(human['main_risk'])}\n"
        f"✅ <b>Recomendación:</b> {esc(human['recommendation'])}\n\n"
        f"⏱️ <b>Timeframe:</b> {esc(candidate['timeframe'])}\n"
        f"🎯 <b>Lado:</b> {esc(side)}\n"
        f"🧬 <b>Perfil:</b> {esc(profile_label)}\n"
        f"💰 <b>Precio:</b> ${candidate['entry_price']:.4f}\n"
        f"📊 <b>Score:</b> {candidate['score']:.2f}\n"
        f"📈 <b>ADX:</b> {candidate['adx']:.2f}\n"
        f"📉 <b>RSI:</b> {candidate['rsi']:.2f}\n"
        f"🧭 <b>Régimen:</b> {esc(candidate['regime'])}\n"
        f"🧩 <b>Fib:</b> {esc(candidate['fib_zone'])}\n"
        f"⚖️ <b>R:R final:</b> {candidate['rr_ratio']:.2f}\n"
        f"🛑 <b>STOP (SL):</b> ${candidate['stop_loss']:.4f}\n"
        f"{execution_line}"
        f"{barrier_line}"
        f"{vwap_icon} <b>VWAP:</b> {esc(vwap_label)}\n"
        f"📦 <b>Volumen:</b> {esc(vol_label)}\n"
        f"{macro_line}"
        f"{setup_line}"
        f"{timing_line}"
        f"{rank_line}"
        f"{caution_line}\n"
        f"📝 <b>Análisis:</b> {reasons_text}\n"
        f"🧠 <b>Motivo de envío:</b> {esc(decision_reason)}\n\n"
        f"<code>{esc(build_order_string(candidate))}</code>"
    )

def format_run_summary(
    selected: List[Dict[str, Any]],
    deferred: List[Dict[str, Any]],
    blocked: List[str],
    total_ready: int,
    watch_candidates: Optional[List[Dict[str, Any]]] = None,
    resolved_alerts: Optional[List[Dict[str, Any]]] = None,
) -> str:
    esc = html.escape

    lines = ["📋 <b>RESUMEN EJECUCIÓN</b>", ""]
    lines.append(f"✅ <b>Enviadas:</b> {len(selected)}")

    if selected:
        for item in selected:
            lines.append(f"  • {esc(item['symbol'])} {esc(item['side'])} | score {item['score']:.2f}")

    if watch_candidates:
        watch_symbols = [item["symbol"] for item in watch_candidates[:5]]
        lines.append(f"👀 <b>Watch:</b> {esc(', '.join(watch_symbols))}")

    if blocked:
        lines.append(f"⏸️ <b>Bloqueadas ({len(blocked)}):</b>")
        for text in blocked[:10]:
            lines.append(f"• {esc(text)}")

    return "\n".join(lines)


# ── Main ──────────────────────────────────────────────────────────────────────
def main() -> None:
    start = time.time()
    conn = get_db_connection(DB_FILE)
    # FIX: sin try/finally, una excepción no capturada a mitad de la corrida dejaba la
    # conexión SQLite abierta.
    try:
        init_db(conn)
        import_legacy_state_if_needed(conn)

        resolved_alerts = validate_open_alerts(conn)
        if resolved_alerts:
            print(f"🧾 Alerts validadas en esta corrida: {len(resolved_alerts)}")
        notified_alerts = maybe_notify_validated_alerts(conn)
        if notified_alerts:
            print(f"📣 Outcomes notificados: {notified_alerts}")

        market_context = load_market_context(MARKET_CONTEXT_FILE)
        btc_dominance = fetch_btc_dominance()
        if btc_dominance is not None:
            print(f"📊 BTC Dominance: {btc_dominance:.1f}%")
        else:
            print("⚠️ BTC Dominance no disponible — se omite del análisis macro.")

        print(f"🚀 Iniciando escaneo de {len(CRYPTO_IDS)} activos...")
        sent_count = 0
        total_ready = 0
        ready_candidates: List[Dict[str, Any]] = []
        watch_candidates: List[Dict[str, Any]] = []
        blocked_messages: List[str] = []

        for cg_id, symbol in CRYPTO_IDS.items():
            # FIX: el escaneo en vivo usaba OHLC sintético de CoinGecko (sin volumen real)
            # mientras el backtester que "valida" la calibración usa klines reales de
            # Bybit/OKX — dos procesos generadores de datos distintos. Se unifica sobre
            # data_source.fetch_klines/fetch_latest_price (mismo módulo que backtester.py).
            # 300 velas (no 210/220 justos) porque add_indicators() descarta ~25-30 filas
            # de warm-up (RSI/ATR/ADX con min_periods=14, en cascada para ADX) antes del
            # guard len(work) >= 210 de evaluate_setup_confirmation/evaluate_macro_confirmation.
            daily_df = fetch_klines(symbol, "1d", 300)
            fourh_df = fetch_klines(symbol, TRADING_TIMEFRAME, 300)
            entry_df = fetch_klines(symbol, ENTRY_TIMEFRAME, 100)
            current_price = fetch_latest_price(symbol)

            if daily_df is None or fourh_df is None or entry_df is None:
                consecutive_failures, should_alert_data_health = record_data_health_failure(
                    conn, symbol, int(time.time())
                )
                blocked_messages.append(
                    f"{symbol}: datos insuficientes para 1D/4H/15m ({consecutive_failures} corridas seguidas)"
                )
                if should_alert_data_health:
                    send_telegram(
                        f"⚠️ <b>{symbol}</b> sin datos por {consecutive_failures} corridas consecutivas "
                        f"(~{consecutive_failures * 4}h). Ningún proveedor (Bybit/OKX) devolvió velas."
                    )
                time.sleep(SLEEP_BETWEEN_ASSETS)
                continue

            record_data_health_success(conn, symbol, int(time.time()))

            normalized_context = normalize_context(market_context, symbol)
            if btc_dominance is not None:
                normalized_context["btc_dominance"] = btc_dominance

            allowed_sides = parse_allowed_sides(normalized_context)
            for side in allowed_sides:
                macro_eval = evaluate_macro_confirmation(daily_df, symbol, normalized_context, side=side)
                setup_eval = evaluate_setup_confirmation(fourh_df, symbol, cg_id, side=side)
                timing_eval = evaluate_timing_confirmation(entry_df, symbol, side=side)

                if not macro_eval or not setup_eval or not timing_eval:
                    blocked_messages.append(f"{symbol} {side}: no se pudo evaluar alguna confirmación")
                    continue

                candidate = build_candidate(symbol, cg_id, macro_eval, setup_eval, timing_eval)
                candidate = apply_execution_quality_gate(candidate, current_price)
                invalidate_old_alerts(conn, candidate)

                if not candidate["alert"]:
                    exec_suffix = ""
                    if candidate.get("execution_state") in {"INVALID_NOW", "LATE"}:
                        exec_suffix = f" | ejecución {candidate.get('execution_state')}: {candidate.get('execution_decision')}"
                    gate_reasons = [
                        r for r in candidate.get("reasons", [])
                        if any(kw in r for kw in ["ADX", "RSI", "Régimen", "Execution gate", "gate"])
                    ]
                    gate_suffix = f" | {gate_reasons[0]}" if gate_reasons else ""
                    reason = (
                        f"{symbol} {side}: {candidate['confirmations_passed']}/3 | "
                        f"score {candidate['score']:.2f} | adx {candidate.get('adx', 0):.0f} | "
                        f"regime {candidate.get('regime', '?')}{exec_suffix}{gate_suffix}"
                    )
                    blocked_messages.append(reason)
                    if candidate.get("macro_ok") or candidate.get("setup_ok"):
                        watch_candidates.append(candidate)
                    continue

                total_ready += 1
                should_send, improved_from_alert_id, decision_reason = should_send_alert(conn, candidate)
                if should_send:
                    candidate["improved_from_alert_id"] = improved_from_alert_id
                    candidate["decision_reason"] = decision_reason
                    ready_candidates.append(candidate)
                else:
                    blocked_message = f"{symbol} {side}: {decision_reason}"
                    blocked_messages.append(blocked_message)
                    print(f"⏳ {symbol} {side}: omitida. {decision_reason}.")

            time.sleep(SLEEP_BETWEEN_ASSETS)

        ranked_candidates = rank_candidates(ready_candidates) if ready_candidates else []
        sorted_watch_candidates = sort_watch_candidates(watch_candidates) if watch_candidates else []
        if ranked_candidates:
            print("🏅 Ranking interno:")
            for idx, item in enumerate(ranked_candidates, start=1):
                print(
                    f"   {idx}. {item['symbol']} {item['side']} | prioridad={item['rank_score']:.2f} | "
                    f"grupo={item['asset_group']} | perfil={item.get('alert_profile','FULL')} | score={item['score']:.2f}"
                )

        selected_candidates, deferred_candidates = select_ranked_candidates(ranked_candidates)

        for item in deferred_candidates:
            print(
                f"⏸️ {item['symbol']} {item['side']}: diferida por ranking/diversificación. "
                f"prioridad={item['rank_score']:.2f}, grupo={item['asset_group']}"
            )

        if sorted_watch_candidates:
            print("👀 Vigilancia táctica:")
            for item in sorted_watch_candidates[:5]:
                human = item.get("human_summary") or build_human_signal_summary(item)
                print(f"   - {item['symbol']} {item['side']}: {human['label']}")

        for candidate in selected_candidates:
            # PHASE 2 CHANGE 6: Entry Window Gate
            # Get current price (optional, can be None if data source unavailable)
            current_price = candidate.get("current_price")

            if ENABLE_ENTRY_WINDOW_GATE and current_price:
                entry_valid, entry_reason = validate_entry_window(
                    current_price,
                    candidate["entry_price"],
                    MAX_ENTRY_SLIP_PCT
                )
                if not entry_valid:
                    print(f"⚠️ {candidate['symbol']} {candidate['side']}: {entry_reason} (alerta descartada)")
                    blocked_messages.append(f"{candidate['symbol']}: {entry_reason}")
                    continue

            markup = build_alert_inline_keyboard(candidate)
            sent_ok = send_telegram(format_message(candidate, candidate["decision_reason"]), reply_markup=markup)
            if sent_ok:
                save_alert(conn, candidate, candidate.get("improved_from_alert_id"))
                sent_count += 1
            else:
                print(f"⚠️ {candidate['symbol']} {candidate['side']}: alerta no guardada porque Telegram no confirmó el envío.")

        if SEND_RUN_SUMMARY and (selected_candidates or deferred_candidates or blocked_messages or resolved_alerts):
            summary_sent = send_telegram(
                format_run_summary(
                    selected_candidates,
                    deferred_candidates,
                    blocked_messages,
                    total_ready,
                    sorted_watch_candidates,
                    resolved_alerts=resolved_alerts,
                )
            )
            if not summary_sent:
                print("⚠️ No se pudo enviar el resumen de ejecución.")

        duration = round(time.time() - start, 1)
        print(f"🏁 Fin del escaneo. Alertas enviadas: {sent_count}. Duración: {duration}s")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
