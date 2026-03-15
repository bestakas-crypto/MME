# MME/src/core/trade_event_logger.py
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional


class TradeEventLogger:
    """
    주문/체결/TP/SL/청산 이벤트를 SQLite에 적재하는 경량 로거
    - 이벤트 1건당 1 row
    - 분석용 payload_json 저장
    - 최근 로그 / 요약 / 일자별 집계 / 이벤트 타입 집계를 제공
    """

    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS trade_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_ts REAL NOT NULL,
                        event_time TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        reason TEXT,
                        state TEXT,
                        symbol TEXT,
                        side TEXT,
                        quantity INTEGER,
                        price REAL,
                        avg_entry REAL,
                        tp_price REAL,
                        sl_price REAL,
                        entry_order_no TEXT,
                        tp_order_no TEXT,
                        exit_order_no TEXT,
                        target_profit_krw INTEGER,
                        stop_loss_krw INTEGER,
                        command_id TEXT,
                        payload_json TEXT
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_trade_events_event_ts ON trade_events(event_ts DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_trade_events_event_type ON trade_events(event_type)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_trade_events_event_time ON trade_events(event_time DESC)"
                )
                conn.commit()
            finally:
                conn.close()

    def log_event(
        self,
        event_type: str,
        reason: str = "",
        state: str = "",
        symbol: str = "",
        side: str = "",
        quantity: Optional[int] = None,
        price: Optional[float] = None,
        avg_entry: Optional[float] = None,
        tp_price: Optional[float] = None,
        sl_price: Optional[float] = None,
        entry_order_no: str = "",
        tp_order_no: str = "",
        exit_order_no: str = "",
        target_profit_krw: Optional[int] = None,
        stop_loss_krw: Optional[int] = None,
        command_id: str = "",
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        now_ts = time.time()
        event_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts))
        payload_json = ""
        if payload is not None:
            try:
                payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            except Exception:
                payload_json = str(payload)

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO trade_events (
                        event_ts, event_time, event_type, reason, state, symbol, side,
                        quantity, price, avg_entry, tp_price, sl_price,
                        entry_order_no, tp_order_no, exit_order_no,
                        target_profit_krw, stop_loss_krw, command_id, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        float(now_ts),
                        str(event_time),
                        str(event_type or ""),
                        str(reason or ""),
                        str(state or ""),
                        str(symbol or ""),
                        str(side or ""),
                        int(quantity) if quantity is not None else None,
                        float(price) if price is not None else None,
                        float(avg_entry) if avg_entry is not None else None,
                        float(tp_price) if tp_price is not None else None,
                        float(sl_price) if sl_price is not None else None,
                        str(entry_order_no or ""),
                        str(tp_order_no or ""),
                        str(exit_order_no or ""),
                        int(target_profit_krw) if target_profit_krw is not None else None,
                        int(stop_loss_krw) if stop_loss_krw is not None else None,
                        str(command_id or ""),
                        payload_json,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

    def list_recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        safe_limit = max(1, min(int(limit or 100), 500))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT
                        id, event_ts, event_time, event_type, reason, state, symbol, side,
                        quantity, price, avg_entry, tp_price, sl_price,
                        entry_order_no, tp_order_no, exit_order_no,
                        target_profit_krw, stop_loss_krw, command_id, payload_json
                    FROM trade_events
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
                return [dict(row) for row in rows]
            finally:
                conn.close()

    def get_summary(self, days: int = 30) -> Dict[str, Any]:
        safe_days = max(1, min(int(days or 30), 3650))
        cutoff_ts = time.time() - (safe_days * 86400)

        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total_events,
                        SUM(CASE WHEN event_type='ENTRY_REQUESTED' THEN 1 ELSE 0 END) AS entry_requested,
                        SUM(CASE WHEN event_type='ENTRY_ORDER_SENT' THEN 1 ELSE 0 END) AS entry_order_sent,
                        SUM(CASE WHEN event_type='POSITION_CONFIRMED' THEN 1 ELSE 0 END) AS position_confirmed,
                        SUM(CASE WHEN event_type='TP_ORDER_SENT' THEN 1 ELSE 0 END) AS tp_order_sent,
                        SUM(CASE WHEN event_type='SL_ARMED' THEN 1 ELSE 0 END) AS sl_armed,
                        SUM(CASE WHEN event_type='EXIT_ORDER_SENT' THEN 1 ELSE 0 END) AS exit_order_sent,
                        SUM(CASE WHEN event_type='EXIT_ORDER_FILLED' THEN 1 ELSE 0 END) AS exit_order_filled,
                        SUM(CASE WHEN event_type='EXIT_FINALIZED' THEN 1 ELSE 0 END) AS exit_finalized,
                        SUM(CASE WHEN event_type='POSITION_FLAT_DETECTED' THEN 1 ELSE 0 END) AS flat_detected,
                        SUM(CASE WHEN event_type='ENTRY_ORDER_FAILED' THEN 1 ELSE 0 END) AS entry_order_failed,
                        SUM(CASE WHEN event_type='ENGINE_LOOP_ERROR' THEN 1 ELSE 0 END) AS engine_loop_error,
                        MIN(event_time) AS first_event_time,
                        MAX(event_time) AS last_event_time
                    FROM trade_events
                    WHERE event_ts >= ?
                    """,
                    (cutoff_ts,),
                ).fetchone()

                return dict(row) if row else {}
            finally:
                conn.close()

    def list_daily_stats(self, days: int = 30) -> List[Dict[str, Any]]:
        safe_days = max(1, min(int(days or 30), 3650))
        cutoff_ts = time.time() - (safe_days * 86400)

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT
                        substr(event_time, 1, 10) AS ymd,
                        COUNT(*) AS total_events,
                        SUM(CASE WHEN event_type='ENTRY_REQUESTED' THEN 1 ELSE 0 END) AS entry_requested,
                        SUM(CASE WHEN event_type='ENTRY_ORDER_SENT' THEN 1 ELSE 0 END) AS entry_order_sent,
                        SUM(CASE WHEN event_type='POSITION_CONFIRMED' THEN 1 ELSE 0 END) AS position_confirmed,
                        SUM(CASE WHEN event_type='TP_ORDER_SENT' THEN 1 ELSE 0 END) AS tp_order_sent,
                        SUM(CASE WHEN event_type='SL_ARMED' THEN 1 ELSE 0 END) AS sl_armed,
                        SUM(CASE WHEN event_type='EXIT_ORDER_SENT' THEN 1 ELSE 0 END) AS exit_order_sent,
                        SUM(CASE WHEN event_type='EXIT_ORDER_FILLED' THEN 1 ELSE 0 END) AS exit_order_filled,
                        SUM(CASE WHEN event_type='EXIT_FINALIZED' THEN 1 ELSE 0 END) AS exit_finalized,
                        SUM(CASE WHEN event_type='ENGINE_LOOP_ERROR' THEN 1 ELSE 0 END) AS engine_loop_error
                    FROM trade_events
                    WHERE event_ts >= ?
                    GROUP BY substr(event_time, 1, 10)
                    ORDER BY ymd DESC
                    """,
                    (cutoff_ts,),
                ).fetchall()
                return [dict(row) for row in rows]
            finally:
                conn.close()

    def list_event_type_counts(self, days: int = 30) -> List[Dict[str, Any]]:
        safe_days = max(1, min(int(days or 30), 3650))
        cutoff_ts = time.time() - (safe_days * 86400)

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT
                        event_type,
                        COUNT(*) AS cnt
                    FROM trade_events
                    WHERE event_ts >= ?
                    GROUP BY event_type
                    ORDER BY cnt DESC, event_type ASC
                    """,
                    (cutoff_ts,),
                ).fetchall()
                return [dict(row) for row in rows]
            finally:
                conn.close()

    def list_state_counts(self, days: int = 30) -> List[Dict[str, Any]]:
        safe_days = max(1, min(int(days or 30), 3650))
        cutoff_ts = time.time() - (safe_days * 86400)

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT
                        state,
                        COUNT(*) AS cnt
                    FROM trade_events
                    WHERE event_ts >= ?
                    GROUP BY state
                    ORDER BY cnt DESC, state ASC
                    """,
                    (cutoff_ts,),
                ).fetchall()
                return [dict(row) for row in rows]
            finally:
                conn.close()