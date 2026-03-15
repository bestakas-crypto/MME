# MME/src/main.py
from __future__ import annotations

import json
import math
import os
import threading
import time
from typing import Any, Dict, Tuple

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

from src.broker.kis_api import KISApi
from src.constants import DEFAULT_TICK_SIZE, DEFAULT_TICK_VALUE_KRW, SIDE_BUY, SIDE_SELL
from src.core.command_processor import CommandProcessor
from src.core.price_cache import PriceCache
from src.core.realtime.kis_ws_krx import KisKrxfutPriceFeed
from src.core.sl_manager import SLManager
from src.core.tp_manager import TPConfig, TPManager
from src.core.trade_event_logger import TradeEventLogger
from src.core.volatility_manager import VolatilityManager
from src.core.ws_engine_handler import WSEngineHandler
from src.state_machine import State, StateMachine
from src.utils.logger import logger

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(BASE_DIR, "config", "secrets.paper.env")
RISK_TABLE_PATH = os.path.join(BASE_DIR, "config", "risk_table.json")
TRADE_EVENT_DB_PATH = os.path.join(BASE_DIR, "storage", "trade_events.db")

os.makedirs(os.path.join(BASE_DIR, "config"), exist_ok=True)
os.makedirs(os.path.join(BASE_DIR, "storage"), exist_ok=True)

if os.path.exists(ENV_PATH):
    load_dotenv(ENV_PATH)

raw_account = os.getenv("KIS_ACCOUNT", "")
cano, prdt_cd = (raw_account.split("-") + ["", ""])[:2]

kis_settings = {
    "env": os.getenv("TRADING_ENV", "paper"),
    "simulation_mode": bool(int(os.getenv("SIMULATION_MODE", "0"))),
    "kis_appkey": os.getenv("KIS_API_KEY"),
    "kis_appsecret": os.getenv("KIS_API_SECRET"),
    "kis_cano": cano,
    "kis_acnt_prdt_cd": prdt_cd or "03",
    "min_order_interval_sec": float(os.getenv("MIN_ORDER_INTERVAL_SEC", "0.35")),
}

PROGRAM_SYMBOL = os.getenv("PROGRAM_SYMBOL", "A01603").strip() or "A01603"
app = Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))

sm = StateMachine()
cp = CommandProcessor()
broker = KISApi(kis_settings)
tp_manager = TPManager(broker)
sl_manager = SLManager(broker)
event_logger = TradeEventLogger(TRADE_EVENT_DB_PATH)

cfg = cp.get_base_config()
sm.dashboard_params = {
    "quantity": int(cfg.get("QUANTITY", 1)),
    "target_profit_krw": int(cfg.get("TARGET_PROFIT_KRW", 50000)),
    "stop_loss_krw": int(cfg.get("STOP_LOSS_KRW", 200000)),
}

price_cache = PriceCache(fetcher=broker.fetch_price_once)
price_cache.register_symbol(PROGRAM_SYMBOL)
broker.attach_price_cache(price_cache)


def _now() -> float:
    return time.time()


def _safe_int(v, default: int) -> int:
    try:
        return int(str(v).strip())
    except Exception:
        return int(default)


def _side_to_text(side: Any) -> str:
    try:
        side_i = int(side)
    except Exception:
        return str(side or "")
    if side_i == SIDE_BUY:
        return "BUY"
    if side_i == SIDE_SELL:
        return "SELL"
    if side_i == 0:
        return "EXIT"
    return str(side_i)


def _default_risk_row() -> Dict[str, Any]:
    return {"qty": 1, "tp": 150000, "sl": 200000, "block": False}


def _default_risk_table() -> Dict[str, Dict[str, Any]]:
    return {str(i): _default_risk_row().copy() for i in range(1, 11)}


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "y", "on", "checked")


def _normalize_risk_table(raw: Any) -> Dict[str, Dict[str, Any]]:
    table = _default_risk_table()
    if not isinstance(raw, dict):
        return table

    for i in range(1, 11):
        key = str(i)
        src = raw.get(key, raw.get(i, {}))
        if not isinstance(src, dict):
            src = {}
        row = _default_risk_row()
        row["qty"] = max(1, _safe_int(src.get("qty"), row["qty"]))
        row["tp"] = max(1, _safe_int(src.get("tp"), row["tp"]))
        row["sl"] = max(1, _safe_int(src.get("sl"), row["sl"]))
        row["block"] = _to_bool(src.get("block"))
        table[key] = row
    return table


def _load_risk_table() -> Dict[str, Dict[str, Any]]:
    default_table = _default_risk_table()
    if not os.path.exists(RISK_TABLE_PATH):
        return default_table

    try:
        with open(RISK_TABLE_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return _normalize_risk_table(raw)
    except Exception as e:
        logger.warning("[RISK] risk_table.json 로드 실패: %s", e)
        return default_table


def _save_risk_table(table: Dict[str, Dict[str, Any]]) -> None:
    normalized = _normalize_risk_table(table)
    with open(RISK_TABLE_PATH, "w", encoding="utf-8") as f:
        json.dump(normalized, f, ensure_ascii=False, indent=2)


sm.risk_table = _load_risk_table()


class MockEngine:
    def __init__(self, sm_obj):
        self.sm = sm_obj

    @property
    def current_state(self):
        return self.sm.current_state


class MultiBus:
    def __init__(self, *handlers):
        self.handlers = handlers

    def enqueue(self, event):
        for h in self.handlers:
            if hasattr(h, "enqueue"):
                h.enqueue(event)
            elif hasattr(h, "on_event"):
                h.on_event(event)

    def on_event(self, event):
        self.enqueue(event)


ws_handler = WSEngineHandler(MockEngine(sm), sl_manager, tp_manager)
vol_manager = VolatilityManager(bucket_sec=5, range_window=20, history_size=120)
multi_bus = MultiBus(ws_handler, vol_manager)

ws_feed = KisKrxfutPriceFeed(
    {**kis_settings, "krx_ws_tr_key": PROGRAM_SYMBOL},
    bus=multi_bus,
)


def _log_trade_event(event_type: str, reason: str = "", **extra) -> None:
    try:
        active = sm.active_command or {}
        payload = extra.pop("payload", None)

        try:
            vol_snap = vol_manager.get_snapshot()
        except Exception:
            vol_snap = {"level": 0, "label": "WARMING_UP", "avg_range": 0.0, "warm": False}

        base_payload = {
            "volatility_level": vol_snap.get("level", 0),
            "volatility_label": vol_snap.get("label", "WARMING_UP"),
            "volatility_avg_range": vol_snap.get("avg_range", 0.0),
            "volatility_warm": vol_snap.get("warm", False),
        }

        if isinstance(payload, dict):
            base_payload.update(payload)
        elif payload is not None:
            base_payload["payload"] = payload

        event_logger.log_event(
            event_type=event_type,
            reason=reason,
            state=sm.current_state.value if getattr(sm, "current_state", None) else "",
            symbol=str(extra.pop("symbol", PROGRAM_SYMBOL) or PROGRAM_SYMBOL),
            side=_side_to_text(extra.pop("side", active.get("SIDE"))),
            quantity=extra.pop("quantity", active.get("QUANTITY")),
            price=extra.pop("price", None),
            avg_entry=extra.pop("avg_entry", None),
            tp_price=extra.pop("tp_price", None),
            sl_price=extra.pop("sl_price", None),
            entry_order_no=str(extra.pop("entry_order_no", sm.entry_order_no or "")),
            tp_order_no=str(extra.pop("tp_order_no", sm.tp_order_no or "")),
            exit_order_no=str(extra.pop("exit_order_no", sm.last_exit_order_no or "")),
            target_profit_krw=extra.pop("target_profit_krw", active.get("TARGET_PROFIT_KRW")),
            stop_loss_krw=extra.pop("stop_loss_krw", active.get("STOP_LOSS_KRW")),
            command_id=str(extra.pop("command_id", active.get("COMMAND_ID", "")) or ""),
            payload=base_payload,
        )
    except Exception as e:
        logger.warning("[TRADE_LOG] 이벤트 기록 실패: %s", e)


def _calc_price_delta_from_krw(total_krw: int, quantity: int) -> float:
    qty = max(1, int(quantity or 0))
    ticks = max(1, math.ceil(int(total_krw or 0) / (float(DEFAULT_TICK_VALUE_KRW) * qty)))
    return float(ticks) * float(DEFAULT_TICK_SIZE)


def _calc_ws_monitor_prices(avg, side, qty, tp_krw, sl_krw) -> Tuple[float, float]:
    tp_d = _calc_price_delta_from_krw(tp_krw, qty)
    sl_d = _calc_price_delta_from_krw(sl_krw, qty)
    if side == SIDE_BUY:
        return avg + tp_d, avg - sl_d
    return avg - tp_d, avg + sl_d


def _exit_finalize_to_idle(reason: str) -> None:
    _log_trade_event("EXIT_FINALIZED", reason=reason)
    logger.info("✅ [EXIT_PENDING] %s", reason)
    _reset_after_exit()
    sm.transition_to(State.IDLE)


def _exit_init_runtime() -> None:
    for attr, val in [
        ("exit_started_ts", 0.0),
        ("exit_next_check_ts", 0.0),
        ("exit_check_interval_sec", 1.0),
        ("exit_check_attempts", 0),
        ("exit_last_status", ""),
        ("exit_last_pos_check_ts", 0.0),
        ("exit_last_order_check_ts", 0.0),
    ]:
        if not hasattr(sm, attr):
            setattr(sm, attr, val)


def _exit_schedule_next_check(base_sec: float = 1.0) -> None:
    cur = float(getattr(sm, "exit_check_interval_sec", base_sec) or base_sec)
    nxt = 1.3 if cur < 1.2 else (1.7 if cur < 1.6 else (2.2 if cur < 2.0 else 3.0))
    sm.exit_check_interval_sec = nxt
    sm.exit_next_check_ts = _now() + nxt


def _exit_mark_sent(order_no: str, phase: str = None, origin_order_no: str = None) -> None:
    now_ts = _now()
    sm.last_exit_order_no = str(order_no or "")
    sm.last_exit_attempt_ts = now_ts
    sm.last_exit_order_ts = now_ts
    sm.exit_phase = phase
    sm.exit_origin_order_no = origin_order_no
    sm.exit_started_ts = now_ts
    sm.exit_check_attempts = 0
    sm.exit_last_status = "SENT"
    sm.exit_check_interval_sec = 1.0
    sm.exit_next_check_ts = now_ts + 1.0
    sm.exit_last_pos_check_ts = 0.0
    sm.exit_last_order_check_ts = 0.0


def _exit_should_check(now_ts: float) -> bool:
    return now_ts >= float(getattr(sm, "exit_next_check_ts", 0.0))


def _exit_poll_confirmation(symbol: str) -> bool:
    now_ts = _now()
    sm.exit_check_attempts = int(getattr(sm, "exit_check_attempts", 0)) + 1
    order_no = str(getattr(sm, "last_exit_order_no", "")).strip()

    if order_no:
        try:
            exit_st = broker.get_order_status(order_no, symbol)
            st = str(exit_st.get("status") or "").upper().strip()
            sm.exit_last_status = st
            sm.exit_last_order_check_ts = now_ts

            if st == "FILLED":
                _log_trade_event("EXIT_ORDER_FILLED", reason="order_status_filled", exit_order_no=order_no)
                _exit_finalize_to_idle(f"체결 확인: {order_no}")
                return True

            if st in ("OPEN", "PENDING"):
                _exit_schedule_next_check(1.0)
                return False
        except Exception as e:
            logger.warning("[EXIT_PENDING] 조회 예외: %s", e)

    pos_check_gap = max(1.2, float(getattr(sm, "exit_check_interval_sec", 1.0)))
    if (now_ts - float(getattr(sm, "exit_last_pos_check_ts", 0.0))) >= pos_check_gap:
        pos, ok, _ = safe_get_position(symbol)
        sm.exit_last_pos_check_ts = now_ts
        if ok and int(pos.get("net_qty") or 0) == 0:
            _log_trade_event("POSITION_ZERO_CONFIRMED", reason="exit_position_zero_check")
            _exit_finalize_to_idle("잔고 0 확인")
            return True

    _exit_schedule_next_check(1.0)
    return False


def _reset_after_exit() -> None:
    tp_manager.reset()
    ws_handler.stop_monitoring()

    sm.entry_order_no = None
    sm.tp_order_no = None
    sm.active_command = None
    sm.last_exit_attempt_ts = 0.0
    sm.last_exit_order_no = None
    sm.last_exit_order_ts = 0.0
    sm.last_entry_fill_ts = 0.0
    sm.last_entry_order_ts = 0.0
    sm.poll_interval = 0.7
    sm.exit_phase = None
    sm.exit_origin_order_no = None
    sm.exit_lock_until_ts = 0.0
    sm.exit_started_ts = 0.0
    sm.exit_next_check_ts = 0.0
    sm.exit_check_interval_sec = 1.0
    sm.exit_check_attempts = 0
    sm.exit_last_status = ""
    sm.exit_last_pos_check_ts = 0.0
    sm.exit_last_order_check_ts = 0.0

    logger.info("[ENGINE] 상태 리셋 및 타입 정규화 완료")


def safe_get_position(symbol: str, context: str = "ENGINE"):
    pos = broker.get_position(symbol) or {}
    return pos, bool(pos.get("ok")), bool(pos.get("stale"))


def _build_runtime_command(side: int, form_data) -> dict:
    base = cp.get_base_config()
    qty = _safe_int(form_data.get("quantity"), base["QUANTITY"])
    tp_krw = _safe_int(form_data.get("target_profit_krw"), base["TARGET_PROFIT_KRW"])
    sl_krw = _safe_int(form_data.get("stop_loss_krw"), base["STOP_LOSS_KRW"])
    return {
        "SYMBOL": PROGRAM_SYMBOL,
        "SIDE": int(side),
        "QUANTITY": max(1, qty),
        "TARGET_PROFIT_KRW": max(1, tp_krw),
        "STOP_LOSS_KRW": max(1, sl_krw),
        "COMMAND_ID": f"WEB_{int(time.time())}",
    }


@app.route("/")
def index():
    defaults = dict(sm.dashboard_params)
    defaults.update({"symbol": PROGRAM_SYMBOL, "auto_interval": sm.auto_interval})
    return render_template("index.html", defaults=defaults)


@app.route("/analysis")
def analysis_page():
    return render_template("analysis.html")


@app.route("/webhook", methods=["POST"])
def handle_webhook():
    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"status": "error"}), 400

    if str(payload.get("source") or "").strip().lower() != "tradingview":
        return jsonify({"status": "ignored", "reason": "invalid_source"}), 200

    if str(payload.get("secret")) != os.getenv("WEBHOOK_SECRET", "MY_SECRET"):
        return jsonify({"status": "forbidden"}), 403

    regime = str(payload.get("regime") or "").lower()
    side = str(payload.get("side_code") or "")
    bar_time = str(payload.get("bar_time") or "")

    if not all([regime in ("bull", "bear", "flat", "off"), side in ("1", "5", "0"), bar_time]):
        return jsonify({"status": "error"}), 400

    if sm.last_webhook_bar_time == bar_time:
        return jsonify({"status": "ignored"}), 200

    sm.last_webhook_payload = payload
    sm.last_webhook_regime = regime
    sm.last_webhook_side = side
    sm.last_webhook_bar_time = bar_time
    sm.last_webhook_symbol = str(payload.get("symbol") or "")
    sm.last_webhook_received_ts = _now()

    _log_trade_event(
        "WEBHOOK_ACCEPTED",
        reason=f"regime={regime}",
        side=side,
        payload=payload,
    )
    return jsonify({"status": "accepted"})


@app.route("/command", methods=["POST"])
def handle_command():
    key = str(request.form.get("key") or "").strip()

    if key == "0":
        if sm.current_state == State.IDLE:
            return jsonify({"status": "already_flat"})
        _log_trade_event("MANUAL_EXIT_REQUESTED", reason="dashboard_zero", side=0)
        return jsonify({"status": "success" if sm.transition_to(State.EXIT_PENDING) else "busy"})

    if sm.auto_enabled:
        return jsonify({"status": "blocked"}), 409

    if sm.current_state == State.IDLE and key in ("1", "5"):
        sm.dashboard_params = {
            "quantity": _safe_int(request.form.get("quantity"), 1),
            "target_profit_krw": _safe_int(request.form.get("target_profit_krw"), 50000),
            "stop_loss_krw": _safe_int(request.form.get("stop_loss_krw"), 200000),
        }
        sm.active_command = _build_runtime_command(int(key), sm.dashboard_params)
        if sm.transition_to(State.ENTRY_PENDING):
            _log_trade_event(
                "ENTRY_REQUESTED",
                reason="manual_dashboard",
                side=int(key),
                payload=dict(sm.active_command),
            )
            return jsonify({"status": "success"})

    return jsonify({"status": "busy"})


@app.route("/mode", methods=["POST"])
def handle_mode():
    action = str(request.form.get("action") or "").strip().lower()

    if action == "auto":
        try:
            interval = float(request.form.get("auto_interval", 60.0))
        except Exception:
            interval = 60.0

        sm.auto_interval = max(1.0, interval)
        sm.dashboard_params = {
            "quantity": _safe_int(request.form.get("quantity"), sm.dashboard_params.get("quantity")),
            "target_profit_krw": _safe_int(request.form.get("target_profit_krw"), sm.dashboard_params.get("target_profit_krw")),
            "stop_loss_krw": _safe_int(request.form.get("stop_loss_krw"), sm.dashboard_params.get("stop_loss_krw")),
        }
        sm.set_trading_mode("AUTO")
        _log_trade_event("MODE_CHANGED", reason="AUTO")

    elif action == "manual":
        sm.set_trading_mode("MANUAL")
        _log_trade_event("MODE_CHANGED", reason="MANUAL")

    elif action == "regime_buy":
        logger.info("🔥 레짐 진입 가동 (추세추종)")
        _log_trade_event("REGIME_BUY_TRIGGERED", reason="dashboard_button")

    elif action == "engine_off":
        if sm.current_state != State.IDLE:
            return jsonify({"status": "error", "message": "active"}), 400
        sm.engine_enabled = False
        sm.transition_to(State.HALTED)
        _log_trade_event("ENGINE_SWITCH", reason="OFF")

    elif action == "engine_on":
        sm.engine_enabled = True
        if sm.current_state == State.HALTED:
            sm.transition_to(State.IDLE)
        _log_trade_event("ENGINE_SWITCH", reason="ON")

    return jsonify({"status": "success"})


@app.route("/api/save_risk", methods=["POST"])
def save_risk():
    data = request.get_json(silent=True) or {}
    raw_table = data.get("table")
    if not isinstance(raw_table, dict):
        return jsonify({"status": "error", "message": "invalid_table"}), 400

    try:
        normalized = _normalize_risk_table(raw_table)
        sm.risk_table = normalized
        _save_risk_table(normalized)
        logger.info("🛡️ [RISK] 리스크 설정 저장 완료")
        _log_trade_event("RISK_TABLE_SAVED", reason="dashboard_save", payload=normalized)
        return jsonify({"status": "success", "table": normalized})
    except Exception as e:
        logger.error("[RISK] 저장 실패: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/state", methods=["GET"])
def api_state():
    try:
        vol_snap = vol_manager.get_snapshot()
    except Exception:
        vol_snap = {
            "bucket_sec": 5,
            "range_window": 20,
            "history_size": 0,
            "warm": False,
            "avg_range": 0.0,
            "level": 0,
            "label": "WARMING_UP",
            "current_bucket_ts": None,
            "last_close": None,
        }

    payload = {
        "state": sm.current_state.value,
        "symbol": PROGRAM_SYMBOL,
        "trading_mode": sm.trading_mode,
        "auto_enabled": sm.auto_enabled,
        "engine_enabled": sm.engine_enabled,
        "auto_interval": sm.auto_interval,
        "last_webhook_regime": sm.last_webhook_regime,
        "last_webhook_side": sm.last_webhook_side,
        "last_webhook_bar_time": sm.last_webhook_bar_time,
        "last_webhook_symbol": sm.last_webhook_symbol,
        "last_auto_exec_bar_time": sm.last_auto_exec_bar_time,
        "tp_order_no": sm.tp_order_no,
        "last_exit_order_no": sm.last_exit_order_no,
        "monitoring": bool(getattr(ws_handler, "monitoring", False)),
        "active_command": {
            "SIDE": sm.active_command.get("SIDE") if sm.active_command else "-",
            "QUANTITY": sm.active_command.get("QUANTITY") if sm.active_command else sm.dashboard_params["quantity"],
        },
        "volatility": vol_snap,
        "risk_table": getattr(sm, "risk_table", _default_risk_table()),
    }
    return jsonify(payload)


@app.route("/api/trade_logs", methods=["GET"])
def api_trade_logs():
    limit = _safe_int(request.args.get("limit"), 50)
    rows = event_logger.list_recent(limit=limit)
    return jsonify({"status": "success", "rows": rows})


@app.route("/api/analysis/summary", methods=["GET"])
def api_analysis_summary():
    days = _safe_int(request.args.get("days"), 30)
    summary = event_logger.get_summary(days=days)
    daily_stats = event_logger.list_daily_stats(days=days)
    event_type_counts = event_logger.list_event_type_counts(days=days)
    state_counts = event_logger.list_state_counts(days=days)
    recent = event_logger.list_recent(limit=50)
    return jsonify({
        "status": "success",
        "days": days,
        "summary": summary,
        "daily_stats": daily_stats,
        "event_type_counts": event_type_counts,
        "state_counts": state_counts,
        "recent": recent,
    })


def run_engine():
    while True:
        try:
            if not sm.engine_enabled or sm.current_state == State.HALTED:
                time.sleep(0.5)
                continue

            if sm.auto_enabled and sm.current_state == State.IDLE:
                now_ts = _now()
                if now_ts - sm.last_auto_check_ts >= sm.auto_interval:
                    sm.last_auto_check_ts = now_ts
                    if (now_ts - sm.last_webhook_received_ts) <= max(sm.auto_interval * 2.0, 180.0):
                        t_side = sm.last_webhook_side
                        t_bar = sm.last_webhook_bar_time
                        if t_side in ("1", "5") and t_bar != sm.last_auto_exec_bar_time:
                            sm.active_command = _build_runtime_command(int(t_side), sm.dashboard_params)
                            if sm.transition_to(State.ENTRY_PENDING):
                                sm.last_auto_exec_bar_time = t_bar
                                logger.info("🤖 [AUTO] ENTRY: %s (%s)", t_side, t_bar)
                                _log_trade_event(
                                    "ENTRY_REQUESTED",
                                    reason="auto_webhook",
                                    side=int(t_side),
                                    payload=dict(sm.active_command),
                                )

            state = sm.current_state

            if state == State.ENTRY_PENDING:
                _log_trade_event("ENTRY_ORDER_SEND_ATTEMPT", reason="place_order_call")
                order_no = broker.place_order(sm.active_command)

                if order_no:
                    sm.entry_order_no = str(order_no)
                    sm.last_entry_order_ts = _now()
                    _log_trade_event("ENTRY_ORDER_SENT", reason="accepted_by_broker", entry_order_no=str(order_no))
                    sm.transition_to(State.POSITION_OPEN)
                else:
                    _log_trade_event("ENTRY_ORDER_FAILED", reason="broker_returned_empty")
                    _reset_after_exit()
                    sm.transition_to(State.IDLE)

            elif state == State.POSITION_OPEN:
                if sm.tp_order_no:
                    sm.transition_to(State.TP_ARMED)
                    continue

                pos, ok, stale = safe_get_position(PROGRAM_SYMBOL)

                if ok and not stale and int(pos.get("net_qty") or 0) == 0:
                    entry_age = _now() - float(sm.last_entry_order_ts or 0.0)
                    order_res = broker.get_order_status(sm.entry_order_no, PROGRAM_SYMBOL) if sm.entry_order_no else {}
                    if entry_age < 1.0 or str(order_res.get("status", "")).upper() in ("OPEN", "PENDING"):
                        time.sleep(0.35)
                        continue

                    time.sleep(0.25)
                    pos2, ok2, _ = safe_get_position(PROGRAM_SYMBOL)
                    if ok2 and int(pos2.get("net_qty") or 0) == 0:
                        _log_trade_event("ENTRY_NOT_FILLED_RESET", reason="position_zero_after_recheck")
                        _reset_after_exit()
                        sm.transition_to(State.IDLE)
                        continue

                if ok and int(pos.get("net_qty") or 0) != 0:
                    net_qty = int(pos.get("net_qty"))
                    qty_abs = abs(net_qty)
                    avg_entry = float(pos.get("avg_entry"))
                    side = SIDE_BUY if net_qty > 0 else SIDE_SELL

                    _log_trade_event(
                        "POSITION_CONFIRMED",
                        reason="position_detected",
                        side=side,
                        quantity=qty_abs,
                        avg_entry=avg_entry,
                        price=avg_entry,
                    )

                    tp_no = tp_manager.install_tp_for_position(
                        PROGRAM_SYMBOL,
                        side,
                        qty_abs,
                        avg_entry,
                        TPConfig(target_profit_krw=sm.active_command["TARGET_PROFIT_KRW"]),
                    )
                    if tp_no:
                        sm.tp_order_no = str(tp_no)
                        tp_p, sl_p = _calc_ws_monitor_prices(
                            avg_entry,
                            side,
                            qty_abs,
                            sm.active_command["TARGET_PROFIT_KRW"],
                            sm.active_command["STOP_LOSS_KRW"],
                        )

                        _log_trade_event(
                            "TP_ORDER_SENT",
                            reason="tp_install",
                            side=side,
                            quantity=qty_abs,
                            avg_entry=avg_entry,
                            price=avg_entry,
                            tp_price=tp_p,
                            sl_price=sl_p,
                            tp_order_no=str(tp_no),
                        )

                        ws_handler.set_monitoring(PROGRAM_SYMBOL, side, tp_p, sl_p)

                        _log_trade_event(
                            "SL_ARMED",
                            reason="ws_monitor_started",
                            side=side,
                            quantity=qty_abs,
                            avg_entry=avg_entry,
                            price=avg_entry,
                            tp_price=tp_p,
                            sl_price=sl_p,
                            tp_order_no=str(tp_no),
                        )

                        sm.transition_to(State.TP_ARMED)

                time.sleep(0.35)

            elif state == State.TP_ARMED:
                pos, ok, _ = safe_get_position(PROGRAM_SYMBOL)
                if ok and int(pos.get("net_qty") or 0) == 0:
                    time.sleep(0.25)
                    pos2, ok2, _ = safe_get_position(PROGRAM_SYMBOL)
                    if ok2 and int(pos2.get("net_qty") or 0) == 0:
                        _log_trade_event("POSITION_FLAT_DETECTED", reason="tp_or_external_close")
                        _reset_after_exit()
                        sm.transition_to(State.IDLE)

            elif state == State.EXIT_PENDING:
                _exit_init_runtime()
                now_ts = _now()

                if not getattr(sm, "last_exit_order_no", None):
                    if now_ts >= float(getattr(sm, "exit_lock_until_ts", 0.0)):
                        res = sl_manager.execute_manual_exit(PROGRAM_SYMBOL, sm, tp_manager, "EXIT_PENDING")

                        if res.get("status") == "DONE":
                            _log_trade_event("EXIT_ALREADY_DONE", reason=res.get("reason", "already_flat"))
                            _exit_finalize_to_idle("0 확인")

                        elif res.get("status") == "SENT":
                            _log_trade_event(
                                "EXIT_ORDER_SENT",
                                reason=str(res.get("phase") or ""),
                                exit_order_no=str(res.get("order_no") or ""),
                                payload=res,
                            )
                            _exit_mark_sent(
                                res.get("order_no"),
                                res.get("phase"),
                                res.get("origin_order_no"),
                            )

                if _exit_should_check(now_ts) and _exit_poll_confirmation(PROGRAM_SYMBOL):
                    continue

            time.sleep(0.05)

        except Exception as e:
            logger.error("Loop Error: %s", e)
            _log_trade_event("ENGINE_LOOP_ERROR", reason=str(e))
            time.sleep(1.0)


if __name__ == "__main__":
    _log_trade_event("ENGINE_BOOT", reason="startup")
    price_cache.start()
    ws_feed.start()
    threading.Thread(target=run_engine, daemon=True, name="MMEEngine").start()
    app.run(host="0.0.0.0", port=5000)