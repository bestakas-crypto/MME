# MME/src/broker/kis_api.py
import logging
import threading
import time
from typing import Any, Dict, Optional

from src.broker.koinvest_client import KoInvestClient

logger = logging.getLogger("MME.KIS")
DEFAULT_SYMBOL = "A01603"

class KISApi:
    def __init__(self, settings: Dict[str, Any]):
        self.settings = settings or {}
        self.client: Optional[KoInvestClient] = None
        self.connected = False
        self.price_cache = None

        self._last_order_ts = 0.0
        self._min_order_interval_sec = float(
            self.settings.get("min_order_interval_sec", 0.35)
        )
        self._order_lock = threading.Lock()

        self.last_order_result: Dict[str, Any] = {}
        self.last_modify_result: Dict[str, Any] = {}

        logger.info("KISApi(MME) 초기화 시도")
        self.connect()

    def connect(self):
        if self.connected and self.client is not None:
            return

        try:
            self.client = KoInvestClient(self.settings)
            self.client.connect()
            self.connected = True
            logger.info(
                "✅ KISApi(MME) 연결 성공 (env=%s, simulation=%s)",
                self.settings.get("env", "paper"),
                self.settings.get("simulation_mode", False),
            )
        except Exception as e:
            self.client = None
            self.connected = False
            logger.error("❌ KISApi(MME) 연결 실패: %s", e, exc_info=True)
            raise

    def get_last_order_result(self) -> Dict[str, Any]:
        return dict(self.last_order_result or {})

    def get_last_modify_result(self) -> Dict[str, Any]:
        return dict(self.last_modify_result or {})

    def _throttle_order(self):
        with self._order_lock:
            now = time.time()
            elapsed = now - self._last_order_ts
            remain = self._min_order_interval_sec - elapsed
            if remain > 0:
                time.sleep(remain)
            self._last_order_ts = time.time()

    def _resolve_symbol(self, symbol: Optional[str]) -> str:
        return str(symbol or DEFAULT_SYMBOL).strip()

    def _get_domfut_client(self):
        if not self.client:
            return None
        return getattr(self.client, "domfut_kis", None)

    def attach_price_cache(self, price_cache):
        self.price_cache = price_cache

    def fetch_price_once(self, symbol: str) -> dict:
        domfut = self._get_domfut_client()
        if not domfut:
            return {
                "ok": False,
                "stale": False,
                "symbol": self._resolve_symbol(symbol),
                "last_price": None,
                "bid": None,
                "ask": None,
                "ts": time.time(),
                "error": {"msg": "BROKER_NOT_READY"},
                "source": "kis_api",
            }

        try:
            return domfut.get_current_price_snapshot(self._resolve_symbol(symbol))
        except Exception as e:
            logger.error("fetch_price_once 실패: %s", e, exc_info=True)
            return {
                "ok": False,
                "stale": False,
                "symbol": self._resolve_symbol(symbol),
                "last_price": None,
                "bid": None,
                "ask": None,
                "ts": time.time(),
                "error": {"msg": str(e)},
                "source": "kis_api",
            }

    def get_order_status(self, order_no: str, symbol: str = None) -> dict:
        if not order_no:
            return {"ok": False, "status": "INVALID_ORDER_NO"}

        domfut = self._get_domfut_client()
        if not domfut:
            return {"ok": False, "status": "BROKER_NOT_READY"}

        self._throttle_order()

        try:
            if hasattr(domfut, "inquire_order_fill_status"):
                return domfut.inquire_order_fill_status(
                    order_no, self._resolve_symbol(symbol)
                )
        except Exception as e:
            logger.warning("inquire_order_fill_status 호출 실패: %s", e, exc_info=True)

        try:
            open_orders = self.get_open_orders(self._resolve_symbol(symbol))
            norm_order_no = str(order_no).strip().lstrip("0") or "0"

            for row in open_orders:
                row_no = str(row.get("order_no") or "").strip().lstrip("0") or "0"
                if row_no == norm_order_no:
                    return {
                        "ok": True,
                        "status": "OPEN",
                        "order_no": order_no,
                        "symbol": self._resolve_symbol(symbol),
                        "raw": row,
                    }

            pos = self.get_position(self._resolve_symbol(symbol))
            if pos.get("ok") and int(pos.get("net_qty") or 0) != 0:
                return {
                    "ok": True,
                    "status": "FILLED",
                    "order_no": order_no,
                    "symbol": self._resolve_symbol(symbol),
                    "raw": pos,
                }

            return {
                "ok": True,
                "status": "UNKNOWN",
                "order_no": order_no,
                "symbol": self._resolve_symbol(symbol),
            }
        except Exception as e:
            logger.error("get_order_status fallback 실패: %s", e, exc_info=True)
            return {"ok": False, "status": "ERROR", "error": str(e)}

    def place_order(self, cmd: Dict[str, Any]) -> Optional[str]:
        if not self.client:
            self.last_order_result = {"status": "FAIL", "msg": "BROKER_NOT_READY"}
            return None

        self._throttle_order()

        symbol = self._resolve_symbol(cmd.get("SYMBOL"))
        side_code = int(cmd.get("SIDE", 0))
        qty = int(cmd.get("QUANTITY", 0))
        price = cmd.get("PRICE", None)

        side = "buy" if side_code == 1 else "sell" if side_code == 5 else None
        if not side:
            self.last_order_result = {
                "status": "FAIL",
                "msg": f"invalid_side:{side_code}",
                "cmd": dict(cmd or {}),
            }
            logger.warning("place_order invalid SIDE=%r", side_code)
            return None

        try:
            res = self.client.place_order(
                symbol=symbol,
                side=side,
                qty=qty,
                price=price,
                client_order_id=cmd.get("COMMAND_ID"),
            )
            self.last_order_result = dict(res or {})
            if isinstance(res, dict) and res.get("status") == "SUCCESS":
                order_no = res.get("broker_order_id")
                if order_no:
                    return str(order_no)
            return None
        except Exception as e:
            self.last_order_result = {"status": "FAIL", "msg": str(e), "cmd": dict(cmd or {})}
            logger.error("place_order 실패: %s", e, exc_info=True)
            return None

    def get_position(self, symbol: str) -> Dict[str, Any]:
        if not self.client:
            return {
                "ok": False,
                "symbol": self._resolve_symbol(symbol),
                "net_qty": 0,
                "error": {"msg": "BROKER_NOT_READY"},
                "ts": time.time(),
            }

        try:
            return self.client.get_position(self._resolve_symbol(symbol))
        except Exception as e:
            logger.error("get_position 실패: %s", e, exc_info=True)
            return {
                "ok": False,
                "symbol": self._resolve_symbol(symbol),
                "net_qty": 0,
                "error": {"msg": str(e)},
                "ts": time.time(),
            }

    def get_open_orders(self, symbol: str) -> list:
        if not self.client:
            return []
        try:
            return self.client.get_open_orders(self._resolve_symbol(symbol))
        except Exception as e:
            logger.warning("get_open_orders 실패: %s", e, exc_info=True)
            return []

    def modify_order_to_market(self, original_order_no, symbol, side=None, qty=0):
        domfut = self._get_domfut_client()
        if not domfut:
            self.last_modify_result = {"status": "FAIL", "msg": "BROKER_NOT_READY"}
            return {"ok": False, "status": "BROKER_NOT_READY"}

        self._throttle_order()
        try:
            res = domfut.modify_order_to_market(
                original_order_no=original_order_no,
                symbol=self._resolve_symbol(symbol),
                side=side,
                qty=int(qty or 0),
            )
            self.last_modify_result = dict(res or {})
            return res
        except Exception as e:
            self.last_modify_result = {"status": "FAIL", "msg": str(e)}
            logger.error("modify_order_to_market 실패: %s", e, exc_info=True)
            return {"ok": False, "status": "ERROR", "error": str(e)}