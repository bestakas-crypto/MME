# MME/src/broker/koinvest_client.py
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

try:
    import pykis
    from pykis import Api, DomainInfo
except Exception:
    pykis = None
    Api = None
    DomainInfo = None

from .domfut_client_kis import DomFutKisClient

log = logging.getLogger("koinvs.broker")


class KoInvestClient:
    def __init__(self, settings: Dict[str, Any]):
        self.settings = settings or {}
        self.env = (self.settings.get("env") or "paper").lower()
        self.simulation_mode = bool(self.settings.get("simulation_mode", False))

        self.api: Optional[Api] = None
        self.domfut_kis: Optional[DomFutKisClient] = None
        self.connected = False

        log.info(
            "KIS 클라이언트 초기화 (env=%s, simulation=%s)",
            self.env,
            self.simulation_mode,
        )

    def connect(self) -> None:
        appkey = self.settings.get("kis_appkey")
        appsecret = self.settings.get("kis_appsecret")
        cano = self.settings.get("kis_cano", "")
        acnt_prdt_cd = self.settings.get("kis_acnt_prdt_cd", "")
        account_full = self.settings.get("kis_account_full", f"{cano}-{acnt_prdt_cd}")

        if not (appkey and appsecret):
            raise RuntimeError("KIS 앱키/시크릿이 없습니다. secrets.paper.env를 확인하세요.")
        if not (cano and acnt_prdt_cd):
            raise RuntimeError("계좌번호(CANO/ACNT_PRDT_CD)가 settings에 없습니다.")

        if Api is not None and pykis is not None:
            try:
                key_info = {"appkey": appkey, "appsecret": appsecret}
                account_info = {"account_code": cano, "product_code": acnt_prdt_cd}
                domain_info = pykis.DomainInfo(kind="virtual") if self.env == "paper" else None

                if domain_info is None:
                    self.api = Api(key_info=key_info, account_info=account_info)
                else:
                    self.api = Api(
                        key_info=key_info,
                        account_info=account_info,
                        domain_info=domain_info,
                    )
                log.info("pykis.Api 초기화 성공")
            except Exception as e:
                self.api = None
                log.warning("pykis.Api 초기화 실패. DomFutKisClient만 사용합니다: %s", e)

        self.domfut_kis = DomFutKisClient(env=self.env)
        self.connected = True

        log.info(
            "✅ KoInvestClient 연결 성공 (env=%s, account=%s, pykis=%s)",
            self.env,
            account_full,
            "ON" if self.api is not None else "OFF",
        )

    def place_order(
        self,
        symbol: str,
        side: str,
        qty: int,
        price: Optional[float] = None,
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not self.connected or self.domfut_kis is None:
            return {"status": "FAIL", "msg": "kis_not_connected"}

        s = (side or "").lower().strip()
        if s not in ("buy", "sell"):
            return {"status": "FAIL", "msg": f"invalid_side:{side}"}

        q = int(qty) if qty is not None else 0
        if q <= 0:
            return {"status": "FAIL", "msg": f"invalid_qty:{qty}"}

        shtn_pdno = (symbol or "").strip()
        if not shtn_pdno:
            return {"status": "FAIL", "msg": "symbol_missing"}

        try:
            raw = self.domfut_kis.place_order(
                symbol=shtn_pdno,
                side=s,
                qty=q,
                client_order_id=client_order_id or "",
                price=price,
            )

            broker_order_id = None
            if isinstance(raw, dict):
                broker_order_id = raw.get("broker_order_id")
                if not broker_order_id:
                    broker_order_id = raw.get("order_id")
                if not broker_order_id:
                    broker_order_id = raw.get("odno")
                if not broker_order_id:
                    broker_order_id = raw.get("ODNO")
                if not broker_order_id:
                    out = raw.get("output")
                    if isinstance(out, dict):
                        broker_order_id = (
                            out.get("broker_order_id")
                            or out.get("order_id")
                            or out.get("odno")
                            or out.get("ODNO")
                        )

            ok = False
            msg = "ok"
            if isinstance(raw, dict):
                if raw.get("status") == "SUCCESS":
                    ok = True
                elif raw.get("ok") is True:
                    ok = True
                elif str(raw.get("rt_cd", "")).strip() == "0":
                    ok = True
                msg = raw.get("msg") or raw.get("msg1") or raw.get("message") or msg
            else:
                msg = "unknown_raw_response"

            result = {
                "status": "SUCCESS" if ok else "FAIL",
                "msg": msg,
                "broker_order_id": broker_order_id,
                "client_order_id": client_order_id,
                "symbol": shtn_pdno,
                "side": s,
                "qty": q,
                "raw": raw,
            }

            log.info(
                "place_order result: status=%s broker_order_id=%s symbol=%s side=%s qty=%s",
                result["status"],
                result["broker_order_id"],
                shtn_pdno,
                s,
                q,
            )
            return result

        except Exception as e:
            log.error("❌ place_order 실패: %s", e, exc_info=True)
            return {
                "status": "FAIL",
                "msg": str(e),
                "symbol": shtn_pdno,
                "side": s,
                "qty": q,
            }

    def get_position(self, symbol: str) -> Dict[str, Any]:
        if not self.connected or self.domfut_kis is None:
            return {
                "ok": False,
                "stale": False,
                "symbol": (symbol or "").strip(),
                "net_qty": 0,
                "avg_entry": None,
                "upnl_krw": None,
                "side": None,
                "error": {"msg": "kis_not_connected"},
                "ts": time.time(),
            }

        shtn_pdno = (symbol or "").strip()
        if not shtn_pdno:
            return {
                "ok": False,
                "stale": False,
                "symbol": "",
                "net_qty": 0,
                "avg_entry": None,
                "upnl_krw": None,
                "side": None,
                "error": {"msg": "symbol_missing"},
                "ts": time.time(),
            }

        try:
            raw = self.domfut_kis.get_position(shtn_pdno=shtn_pdno)
            return self._normalize_position(raw, shtn_pdno)
        except Exception as e:
            log.error("❌ get_position 실패: %s", e, exc_info=True)
            return {
                "ok": False,
                "stale": False,
                "symbol": shtn_pdno,
                "net_qty": 0,
                "avg_entry": None,
                "upnl_krw": None,
                "side": None,
                "error": {"msg": str(e)},
                "ts": time.time(),
            }

    def get_open_orders(self, symbol: str) -> List[Dict[str, Any]]:
        if not self.connected or self.domfut_kis is None:
            return []
        try:
            return self.domfut_kis.get_open_orders(symbol=symbol)
        except Exception:
            log.warning("⚠️ get_open_orders 실패", exc_info=True)
            return []

    def modify_order_to_market(
        self,
        *,
        original_order_no: str,
        symbol: str,
        side: str,
        qty: int,
    ) -> Dict[str, Any]:
        if not self.connected or self.domfut_kis is None:
            return {"status": "FAIL", "msg": "kis_not_connected"}

        try:
            return self.domfut_kis.modify_order_to_market(
                original_order_no=original_order_no,
                symbol=symbol,
                side=side,
                qty=int(qty),
            )
        except Exception as e:
            log.error("❌ modify_order_to_market 실패: %s", e, exc_info=True)
            return {"status": "FAIL", "msg": str(e)}

    def get_positions(self) -> List[Dict[str, Any]]:
        if not self.connected or self.domfut_kis is None:
            return []

        try:
            snap = self.domfut_kis.get_balance_snapshot(force=True)
            rows = snap.get("rows") or []
            if isinstance(rows, list):
                return rows
            return []
        except Exception:
            log.warning("⚠️ get_positions 실패", exc_info=True)
            return []

    @staticmethod
    def _to_int(x: Any, default: int = 0) -> int:
        try:
            if x is None:
                return default
            return int(float(x))
        except Exception:
            return default

    @staticmethod
    def _to_float(x: Any, default: Optional[float] = None) -> Optional[float]:
        try:
            if x is None:
                return default
            return float(x)
        except Exception:
            return default

    def _normalize_position(self, raw: Any, symbol: str) -> Dict[str, Any]:
        now = time.time()

        if raw is None:
            return {
                "ok": False,
                "stale": False,
                "symbol": symbol,
                "net_qty": 0,
                "avg_entry": None,
                "upnl_krw": None,
                "side": None,
                "error": {"msg": "raw_position_is_none"},
                "ts": now,
                "raw": raw,
            }

        if isinstance(raw, dict) and "ok" in raw and "net_qty" in raw:
            net_qty = self._to_int(raw.get("net_qty"), 0)
            avg_entry = self._to_float(raw.get("avg_entry"), None)
            upnl_krw = self._to_float(raw.get("upnl_krw"), None)

            side = raw.get("side")
            if side not in (1, 5, None):
                if net_qty > 0:
                    side = 1
                elif net_qty < 0:
                    side = 5
                else:
                    side = None

            return {
                "ok": bool(raw.get("ok", False)),
                "stale": bool(raw.get("stale", False)),
                "symbol": str(raw.get("symbol") or symbol),
                "net_qty": net_qty,
                "avg_entry": avg_entry,
                "upnl_krw": upnl_krw,
                "side": side,
                "error": raw.get("error"),
                "ts": raw.get("ts", now),
                "raw": raw,
            }

        return {
            "ok": False,
            "stale": False,
            "symbol": symbol,
            "net_qty": 0,
            "avg_entry": None,
            "upnl_krw": None,
            "side": None,
            "error": {"msg": "cannot_parse_position"},
            "ts": now,
            "raw": raw,
        }