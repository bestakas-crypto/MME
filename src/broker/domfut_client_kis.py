# MME/src/broker/domfut_client_kis.py
from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

try:
    from src import kis_auth as ka
except Exception:
    import kis_auth as ka  # type: ignore

from .domfut_order import order as fo_order, order_rvsecncl
from .domfut_balance import inquire_balance_raw, extract_symbol_position_info

log = logging.getLogger("koinvs.domfut_kis")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except Exception:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)).strip())
    except Exception:
        return default


def _to_int(x: Any, default: int = 0) -> int:
    try:
        if x is None:
            return default
        s = str(x).strip()
        if s == "":
            return default
        return int(float(s))
    except Exception:
        return default


def _to_float(x: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if x is None:
            return default
        s = str(x).strip()
        if s == "":
            return default
        return float(s)
    except Exception:
        return default


class DomFutKisClient:
    """
    국내선물 KIS 브로커 어댑터
    - 주문: broker/domfut_order.py 사용
    - 정정: broker/domfut_order.py 의 order_rvsecncl 사용
    - 체결/주문조회: inquire-ccnl
    - 잔고/포지션: inquire-balance
    - 현재가: quotations/inquire-price
    """

    def __init__(self, env: str = "paper"):
        self.env = (env or "paper").lower()
        self._env_dv = "demo" if self.env == "paper" else "real"

        svr = "vps" if self.env == "paper" else "prod"
        cfg = ka.getEnv()
        product = cfg["my_prod"]
        ka.auth(svr=svr, product=product)

        trenv = ka.getTREnv()
        token = getattr(trenv, "my_token", None)
        if not token:
            raise RuntimeError("KIS 접근토큰이 없습니다. kis_auth.auth() 상태를 확인하세요.")

        self.fill_timeout_sec = _env_int("FUT_FILL_TIMEOUT_SEC", 60)
        self.fill_poll_sec = _env_float("FUT_FILL_POLL_SEC", 1.0)

        self.inq_ccld_url = os.getenv(
            "FUT_INQ_CCLD_URL",
            "/uapi/domestic-futureoption/v1/trading/inquire-ccnl",
        )
        self.inq_ccld_trid = os.getenv(
            "FUT_INQ_CCLD_TRID",
            "VTTO5201R" if self.env == "paper" else "TTTO5201R",
        )

        self.enable_pos_api = (os.getenv("ENABLE_FUT_POS_API", "1").strip() == "1")

        self.enable_price_api = (os.getenv("ENABLE_FUT_PRICE_API", "1").strip() == "1")
        self.quote_url = os.getenv(
            "FUT_PRICE_URL",
            "/uapi/domestic-futureoption/v1/quotations/inquire-price",
        )
        self.quote_trid = os.getenv("FUT_PRICE_TRID", "FHMIF10000000")
        self.quote_symbol_param = os.getenv("FUT_PRICE_SYMBOL_PARAM", "FID_INPUT_ISCD")
        self.quote_market_div_code = os.getenv("FUT_PRICE_MRKT_DIV_CODE", "F")

        self._price_cache_ttl_default = float(os.getenv("FUT_PRICE_CACHE_TTL_SEC", "0.5"))
        self._price_cache_ttl = self._price_cache_ttl_default
        self._last_price_ok_by_symbol: Dict[str, Dict[str, Any]] = {}
        self._price_fail_count = 0
        self.last_price_error: Optional[Dict[str, Any]] = None

        self._pos_cache_ts = 0.0
        self._pos_cache_rows: List[Dict[str, Any]] = []
        self._pos_cache_sum: Dict[str, Any] = {}
        self._pos_cache_ttl_default = float(os.getenv("FUT_POS_CACHE_TTL_SEC", "1.0"))
        self._pos_cache_ttl = self._pos_cache_ttl_default

        self.last_pos_error: Optional[Dict[str, Any]] = None
        self._last_balance_rows_ok: List[Dict[str, Any]] = []
        self._last_balance_sum_ok: Dict[str, Any] = {}
        self._last_balance_ok_ts = 0.0
        self._last_pos_ok_by_symbol: Dict[str, Dict[str, Any]] = {}
        self._pos_fail_count = 0

        log.info(
            "DomFutKisClient 초기화 완료 (env=%s, svr=%s, pos_api=%s, price_api=%s)",
            self.env,
            svr,
            self.enable_pos_api,
            self.enable_price_api,
        )

    def set_auth(self, _ka_module) -> None:
        """
        하위 호환용.
        현재 구현은 모듈 기반 kis_auth를 직접 사용하므로 no-op.
        """
        return

    @staticmethod
    def _pick_odno(res: Dict[str, Any]) -> Optional[str]:
        for k in ("ODNO", "odno", "order_no", "order_id"):
            v = res.get(k)
            if v:
                return str(v)
        out = res.get("output")
        if isinstance(out, dict):
            for k in ("ODNO", "odno", "order_no", "order_id"):
                v = out.get(k)
                if v:
                    return str(v)
        return None

    @staticmethod
    def _calc_backoff_ttl(fail_count: int) -> float:
        ladder = [0.5, 1.0, 2.0, 3.0, 5.0]
        idx = min(max(fail_count - 1, 0), len(ladder) - 1)
        return ladder[idx]

    def _resolve_day_dv(self) -> str:
        return os.getenv("FUT_SESSION_DV", "day").strip().lower() or "day"

    def _order_common(
        self,
        *,
        shtn_pdno: str,
        qty: int,
        sll_buy_dvsn_cd: str,
        unit_price: str,
        ord_dvsn_cd: str,
    ) -> Dict[str, Any]:
        trenv = ka.getTREnv()
        ord_dv = self._resolve_day_dv()

        if self._env_dv == "demo" and ord_dv != "day":
            ord_dv = "day"

        try:
            res = fo_order(
                env_dv=self._env_dv,
                ord_dv=ord_dv,
                ord_prcs_dvsn_cd="02",
                cano=trenv.my_acct,
                acnt_prdt_cd=trenv.my_prod,
                sll_buy_dvsn_cd=sll_buy_dvsn_cd,
                shtn_pdno=shtn_pdno,
                ord_qty=str(int(qty)),
                unit_price=unit_price,
                nmpr_type_cd="",
                krx_nmpr_cndt_cd="",
                ord_dvsn_cd=ord_dvsn_cd,
            )
        except Exception as e:
            return {"status": "FAIL", "msg": f"order_call_error:{e}", "raw": {}}

        if not isinstance(res, dict) or not res:
            return {"status": "FAIL", "msg": "empty_response", "raw": {}}

        odno = self._pick_odno(res)
        if odno:
            side = "BUY" if sll_buy_dvsn_cd == "02" else "SELL"
            return {
                "status": "SUCCESS",
                "broker_order_id": odno,
                "symbol": shtn_pdno,
                "side": side,
                "order_qty": int(qty),
                "raw": {"order_resp": res},
            }

        msg = str(res.get("msg") or res.get("msg1") or res.get("error") or "no_order_id")
        return {"status": "FAIL", "msg": msg, "raw": {"order_resp": res}}

    def _order_market(self, *, shtn_pdno: str, qty: int, sll_buy_dvsn_cd: str) -> Dict[str, Any]:
        return self._order_common(
            shtn_pdno=shtn_pdno,
            qty=qty,
            sll_buy_dvsn_cd=sll_buy_dvsn_cd,
            unit_price="0",
            ord_dvsn_cd="02",
        )

    def _order_limit(
        self,
        *,
        shtn_pdno: str,
        qty: int,
        sll_buy_dvsn_cd: str,
        price: float,
    ) -> Dict[str, Any]:
        unit_price = f"{float(price):.2f}"
        return self._order_common(
            shtn_pdno=shtn_pdno,
            qty=qty,
            sll_buy_dvsn_cd=sll_buy_dvsn_cd,
            unit_price=unit_price,
            ord_dvsn_cd="01",
        )

    def buy_market(self, shtn_pdno: str, qty: int = 1) -> Dict[str, Any]:
        return self._order_market(shtn_pdno=shtn_pdno, qty=qty, sll_buy_dvsn_cd="02")

    def sell_market(self, shtn_pdno: str, qty: int = 1) -> Dict[str, Any]:
        return self._order_market(shtn_pdno=shtn_pdno, qty=qty, sll_buy_dvsn_cd="01")

    def buy_limit(self, shtn_pdno: str, qty: int, price: float) -> Dict[str, Any]:
        return self._order_limit(shtn_pdno=shtn_pdno, qty=qty, sll_buy_dvsn_cd="02", price=price)

    def sell_limit(self, shtn_pdno: str, qty: int, price: float) -> Dict[str, Any]:
        return self._order_limit(shtn_pdno=shtn_pdno, qty=qty, sll_buy_dvsn_cd="01", price=price)

    def place_order(
        self,
        *,
        symbol: str,
        side: str,
        qty: int,
        client_order_id: str = "",
        price: Optional[float] = None,
    ) -> Dict[str, Any]:
        _ = client_order_id

        if qty <= 0:
            return {"status": "FAIL", "msg": "qty<=0", "broker_order_id": None, "raw": {}}

        s = (side or "").lower().strip()
        symbol = str(symbol or "").strip()

        if not symbol:
            return {"status": "FAIL", "msg": "symbol_missing", "broker_order_id": None, "raw": {}}

        if price is None:
            if s == "buy":
                return self.buy_market(symbol, qty=qty)
            if s == "sell":
                return self.sell_market(symbol, qty=qty)
            return {"status": "FAIL", "msg": f"bad_side:{side}", "broker_order_id": None, "raw": {}}

        if s == "buy":
            return self.buy_limit(symbol, qty=qty, price=price)
        if s == "sell":
            return self.sell_limit(symbol, qty=qty, price=price)
        return {"status": "FAIL", "msg": f"bad_side:{side}", "broker_order_id": None, "raw": {}}

    def inquire_orders_today(self, symbol: str = "") -> List[Dict[str, Any]]:
        trenv = ka.getTREnv()
        today = datetime.now().strftime("%Y%m%d")

        params: Dict[str, Any] = {
            "CANO": trenv.my_acct,
            "ACNT_PRDT_CD": trenv.my_prod,
            "STRT_ORD_DT": today,
            "END_ORD_DT": today,
            "SLL_BUY_DVSN_CD": "00",
            "CCLD_NCCS_DVSN": "00",
            "SORT_SQN": "DS",
            "STRT_ODNO": "",
            "PDNO": symbol or "",
            "MKET_ID_CD": "00",
            "CTX_AREA_FK200": "",
            "CTX_AREA_NK200": "",
        }

        try:
            res = ka._url_fetch(self.inq_ccld_url, self.inq_ccld_trid, "", params)
        except Exception as e:
            log.warning("inquire_orders_today 예외: %s", e, exc_info=True)
            return []

        if not res.isOK():
            log.warning("inquire_orders_today 실패: symbol=%s", symbol)
            return []

        body = res.getBody()
        out = None
        for k in ("output1", "output", "output2"):
            if hasattr(body, k):
                out = getattr(body, k)
                break

        rows: List[Dict[str, Any]] = []
        if isinstance(out, list):
            rows = [r for r in out if isinstance(r, dict)]
        elif isinstance(out, dict):
            rows = [out]

        normed: List[Dict[str, Any]] = []
        for r in rows:
            norm = self._normalize_order_row(r)
            if symbol and norm["symbol"] != symbol:
                continue
            normed.append(norm)

        return normed

    def get_open_orders(self, symbol: str = "") -> List[Dict[str, Any]]:
        rows = self.inquire_orders_today(symbol=symbol)
        return [r for r in rows if int(r.get("unfilled_qty") or 0) > 0]

    def _normalize_order_row(self, r: Dict[str, Any]) -> Dict[str, Any]:
        odno = str(
            r.get("odno")
            or r.get("ODNO")
            or r.get("ord_no")
            or r.get("ORD_NO")
            or r.get("orgn_odno")
            or r.get("ORGN_ODNO")
            or ""
        ).strip()

        sym = str(
            r.get("pdno")
            or r.get("PDNO")
            or r.get("shtn_pdno")
            or r.get("SHTN_PDNO")
            or r.get("item_no")
            or r.get("ITEM_NO")
            or ""
        ).strip()

        side_cd = str(r.get("sll_buy_dvsn_cd") or r.get("SLL_BUY_DVSN_CD") or "").strip()
        if side_cd == "02":
            side = "BUY"
        elif side_cd == "01":
            side = "SELL"
        else:
            side = str(
                r.get("sll_buy_dvsn_name")
                or r.get("SLL_BUY_DVSN_NAME")
                or r.get("side")
                or r.get("SIDE")
                or ""
            ).upper().strip()

        order_qty = _to_int(
            r.get("ord_qty")
            or r.get("ORD_QTY")
            or r.get("order_qty")
            or r.get("ORDER_QTY")
            or r.get("tot_ord_qty")
            or r.get("TOT_ORD_QTY")
            or r.get("ord_cqty")
            or r.get("ORD_CQTY"),
            0,
        )
        filled_qty = _to_int(
            r.get("tot_ccld_qty")
            or r.get("TOT_CCLD_QTY")
            or r.get("filled_qty")
            or r.get("FILLED_QTY")
            or r.get("ccld_qty")
            or r.get("CCLD_QTY"),
            0,
        )
        unfilled_qty = _to_int(
            r.get("nccs_qty")
            or r.get("NCCS_QTY")
            or r.get("rmn_qty")
            or r.get("RMN_QTY")
            or r.get("unfilled_qty")
            or r.get("UNFILLED_QTY"),
            max(0, order_qty - filled_qty),
        )
        price = _to_float(
            r.get("unit_price")
            or r.get("UNIT_PRICE")
            or r.get("ord_unpr")
            or r.get("ORD_UNPR")
            or r.get("avg_idx")
            or r.get("AVG_IDX")
            or r.get("price")
            or r.get("PRICE"),
            None,
        )
        ord_dvsn_cd = str(r.get("ord_dvsn_cd") or r.get("ORD_DVSN_CD") or "").strip()

        return {
            "order_no": odno,
            "symbol": sym,
            "side": side,
            "side_code": side_cd,
            "order_qty": order_qty,
            "filled_qty": filled_qty,
            "unfilled_qty": unfilled_qty,
            "price": price,
            "ord_dvsn_cd": ord_dvsn_cd,
            "raw": r,
        }

    def inquire_order_fill_status(self, order_no: str, symbol: str = "") -> Dict[str, Any]:
        rows = self.inquire_orders_today(symbol=symbol)
        target = str(order_no or "").strip().lstrip("0") or "0"

        for row in rows:
            row_no = str(row.get("order_no") or "").strip().lstrip("0") or "0"
            if row_no != target:
                continue

            filled_qty = int(row.get("filled_qty") or 0)
            unfilled_qty = int(row.get("unfilled_qty") or 0)
            price = _to_float(row.get("price"), None)

            status = "NOT_FOUND"
            if unfilled_qty == 0 and filled_qty > 0:
                status = "FILLED"
            elif unfilled_qty > 0 and filled_qty > 0:
                status = "PARTIAL"
            elif unfilled_qty > 0 and filled_qty == 0:
                status = "PENDING"

            return {
                "ok": True,
                "status": status,
                "order_no": str(order_no),
                "filled_qty": filled_qty,
                "rem_qty": unfilled_qty,
                "avg_price": price,
                "raw": row,
            }

        return {"ok": True, "status": "NOT_FOUND", "order_no": str(order_no)}

    def modify_order_to_market(
        self,
        *,
        original_order_no: str,
        symbol: str,
        side: str,
        qty: int,
    ) -> Dict[str, Any]:
        if qty <= 0:
            return {"status": "FAIL", "msg": "qty<=0", "raw": {}}

        trenv = ka.getTREnv()
        day_dv = self._resolve_day_dv()

        if self._env_dv == "demo" and day_dv != "day":
            log.warning("paper 환경에서는 night 정정 미지원 -> day로 강제 보정")
            day_dv = "day"

        try:
            res = order_rvsecncl(
                env_dv=self._env_dv,
                day_dv=day_dv,
                ord_prcs_dvsn_cd="02",
                cano=trenv.my_acct,
                acnt_prdt_cd=trenv.my_prod,
                rvse_cncl_dvsn_cd="01",
                orgn_odno=str(original_order_no),
                ord_qty=str(int(qty)),
                unit_price="0",
                nmpr_type_cd="02",
                krx_nmpr_cndt_cd="0",
                rmn_qty_yn="Y",
                ord_dvsn_cd="02",
                fuop_item_dvsn_cd="",
            )
        except Exception as e:
            return {"status": "FAIL", "msg": f"modify_call_error:{e}", "raw": {}}

        if not isinstance(res, dict) or not res:
            return {"status": "FAIL", "msg": "empty_modify_response", "raw": res}

        odno = self._pick_odno(res)
        ok = False

        if res.get("status") == "SUCCESS":
            ok = True
        elif res.get("ok") is True:
            ok = True
        elif str(res.get("rt_cd", "")).strip() == "0":
            ok = True
        elif odno:
            ok = True

        return {
            "status": "SUCCESS" if ok else "FAIL",
            "msg": res.get("msg") or res.get("msg1") or "ok",
            "broker_order_id": odno,
            "raw": res,
        }

    def _fetch_price_once_raw(self, shtn_pdno: str) -> Dict[str, Any]:
        now = time.time()

        if not self.enable_price_api:
            return {
                "ok": False,
                "stale": False,
                "symbol": shtn_pdno,
                "last_price": None,
                "bid": None,
                "ask": None,
                "ts": now,
                "error": {"msg": "price_api_disabled"},
                "source": "domfut_quote",
            }

        params = {
            "FID_COND_MRKT_DIV_CODE": self.quote_market_div_code,
            self.quote_symbol_param: shtn_pdno,
        }

        try:
            res = ka._url_fetch(self.quote_url, self.quote_trid, "", params)
        except Exception as e:
            return {
                "ok": False,
                "stale": False,
                "symbol": shtn_pdno,
                "last_price": None,
                "bid": None,
                "ask": None,
                "ts": now,
                "error": {"msg": "price_request_exception", "detail": str(e)},
                "source": "domfut_quote",
            }

        if not res.isOK():
            try:
                err_msg = f"{res.getErrorCode()}:{res.getErrorMessage()}"
            except Exception:
                err_msg = "request_failed"

            return {
                "ok": False,
                "stale": False,
                "symbol": shtn_pdno,
                "last_price": None,
                "bid": None,
                "ask": None,
                "ts": now,
                "error": {"msg": err_msg, "params": params},
                "source": "domfut_quote",
            }

        body = res.getBody()
        output1 = getattr(body, "output1", None)
        if output1 is None and hasattr(body, "__dict__") and isinstance(body.__dict__, dict):
            output1 = body.__dict__.get("output1")
        if hasattr(output1, "__dict__") and isinstance(output1.__dict__, dict):
            output1 = dict(output1.__dict__)
        if not isinstance(output1, dict):
            output1 = {}

        last_price = _to_float(output1.get("futs_prpr"), None)

        bid = None
        ask = None
        for k in ("bid", "bid_price", "best_bid", "buy_price"):
            if k in output1:
                bid = _to_float(output1.get(k), None)
                if bid is not None:
                    break
        for k in ("ask", "ask_price", "best_ask", "sell_price"):
            if k in output1:
                ask = _to_float(output1.get(k), None)
                if ask is not None:
                    break

        if last_price is None:
            return {
                "ok": False,
                "stale": False,
                "symbol": shtn_pdno,
                "last_price": None,
                "bid": bid,
                "ask": ask,
                "ts": now,
                "error": {
                    "msg": "cannot_parse_last_price",
                    "expected_field": "output1.futs_prpr",
                    "params": params,
                    "raw_keys": list(output1.keys())[:20],
                },
                "source": "domfut_quote",
            }

        return {
            "ok": True,
            "stale": False,
            "symbol": shtn_pdno,
            "last_price": last_price,
            "bid": bid,
            "ask": ask,
            "ts": now,
            "error": None,
            "source": "domfut_quote",
        }

    def get_current_price_snapshot(self, shtn_pdno: str) -> Dict[str, Any]:
        now = time.time()
        last_ok = self._last_price_ok_by_symbol.get(shtn_pdno)

        if last_ok:
            age = now - float(last_ok.get("ts") or 0.0)
            if age < self._price_cache_ttl:
                cached = dict(last_ok)
                cached["ok"] = True
                cached["stale"] = False
                return cached

        snap = self._fetch_price_once_raw(shtn_pdno)

        if bool(snap.get("ok", False)) and snap.get("last_price") is not None:
            self._last_price_ok_by_symbol[shtn_pdno] = dict(snap)
            self.last_price_error = None
            self._price_fail_count = 0
            self._price_cache_ttl = self._price_cache_ttl_default
            return snap

        self.last_price_error = snap.get("error") or {"msg": "price_fetch_failed"}
        self._price_fail_count += 1
        self._price_cache_ttl = self._calc_backoff_ttl(self._price_fail_count)

        if last_ok:
            stale = dict(last_ok)
            stale["ok"] = False
            stale["stale"] = True
            stale["error"] = self.last_price_error
            return stale

        return {
            "ok": False,
            "stale": False,
            "symbol": shtn_pdno,
            "last_price": None,
            "bid": None,
            "ask": None,
            "ts": now,
            "error": self.last_price_error,
            "source": "domfut_quote",
        }

    def get_current_price(self, shtn_pdno: str) -> float:
        snap = self.get_current_price_snapshot(shtn_pdno)
        px = _to_float(snap.get("last_price"), 0.0)
        return px or 0.0

    def _refresh_balance_cache(self) -> bool:
        if not self.enable_pos_api:
            self.last_pos_error = {"msg": "pos_api_disabled"}
            return False

        rows, summary, hdr = inquire_balance_raw(
            env=self.env,
            max_pages=_env_int("FUT_POS_MAX_PAGES", 5),
        )

        hdr_ok = bool((hdr or {}).get("ok", False))
        if not rows and not hdr_ok:
            self.last_pos_error = {"msg": "inquire_balance_failed", "hdr": hdr}
            self._pos_fail_count += 1
            self._pos_cache_ttl = self._calc_backoff_ttl(self._pos_fail_count)
            log.warning(
                "잔고조회 실패: fail_count=%s ttl=%.1f error=%s",
                self._pos_fail_count,
                self._pos_cache_ttl,
                self.last_pos_error,
            )
            return False

        self._pos_cache_rows = list(rows)
        self._pos_cache_sum = dict(summary or {})
        self._pos_cache_ts = time.time()

        self._last_balance_rows_ok = list(rows)
        self._last_balance_sum_ok = dict(summary or {})
        self._last_balance_ok_ts = self._pos_cache_ts

        self.last_pos_error = None
        self._pos_fail_count = 0
        self._pos_cache_ttl = self._pos_cache_ttl_default
        return True

    def get_balance_snapshot(self, *, force: bool = False) -> Dict[str, Any]:
        now = time.time()

        if not force and self._pos_cache_rows and (now - self._pos_cache_ts) < self._pos_cache_ttl:
            return {
                "ok": True,
                "rows": list(self._pos_cache_rows),
                "summary": dict(self._pos_cache_sum),
                "stale": False,
                "ts": self._pos_cache_ts,
            }

        ok = self._refresh_balance_cache()
        if ok:
            return {
                "ok": True,
                "rows": list(self._pos_cache_rows),
                "summary": dict(self._pos_cache_sum),
                "stale": False,
                "ts": self._pos_cache_ts,
            }

        if self._last_balance_rows_ok:
            return {
                "ok": False,
                "rows": list(self._last_balance_rows_ok),
                "summary": dict(self._last_balance_sum_ok),
                "stale": True,
                "ts": self._last_balance_ok_ts,
                "error": self.last_pos_error,
            }

        return {
            "ok": False,
            "rows": [],
            "summary": {},
            "stale": False,
            "ts": now,
            "error": self.last_pos_error,
        }

    def get_position(self, shtn_pdno: str) -> Dict[str, Any]:
        now = time.time()
        snap = self.get_balance_snapshot(force=False)

        if not snap.get("ok", False):
            last_ok = self._last_pos_ok_by_symbol.get(shtn_pdno)
            if last_ok:
                stale_pos = dict(last_ok)
                stale_pos["ok"] = False
                stale_pos["stale"] = True
                stale_pos["error"] = snap.get("error") or {"msg": "position_fetch_failed"}
                stale_pos["ts"] = last_ok.get("ts", now)
                return stale_pos

            return {
                "ok": False,
                "stale": False,
                "symbol": shtn_pdno,
                "net_qty": 0,
                "avg_entry": None,
                "upnl_krw": None,
                "side": None,
                "error": snap.get("error") or {"msg": "position_fetch_failed"},
                "ts": now,
            }

        info = extract_symbol_position_info(snap.get("rows") or [], symbol=shtn_pdno)
        net_qty = int(info.get("net_qty") or 0)
        avg_entry = info.get("avg_entry")
        upnl_krw = info.get("upnl_krw")

        if net_qty > 0:
            side = 1
        elif net_qty < 0:
            side = 5
        else:
            side = None

        pos = {
            "ok": True,
            "stale": False,
            "symbol": shtn_pdno,
            "net_qty": net_qty,
            "avg_entry": avg_entry,
            "upnl_krw": upnl_krw,
            "side": side,
            "error": None,
            "ts": snap.get("ts", now),
        }
        self._last_pos_ok_by_symbol[shtn_pdno] = dict(pos)
        return pos