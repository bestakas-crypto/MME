# MME/src/core/sl_manager.py
from __future__ import annotations

import time

from src.utils.logger import logger


class SLManager:
    def __init__(self, broker):
        self.broker = broker
        self.revise_lock_sec = 0.6
        self.revise_retry_cooldown_sec = 0.6
        self.fallback_position_recheck_sec = 0.10

    @staticmethod
    def _norm_order_no(x) -> str:
        return str(x or "").strip().replace(" ", "").lstrip("0") or "0"

    @staticmethod
    def _extract_msg(res: dict) -> str:
        if not isinstance(res, dict):
            return str(res)
        raw = res.get("raw") if isinstance(res.get("raw"), dict) else {}
        msg = (
            res.get("msg")
            or raw.get("msg1")
            or raw.get("msg")
            or raw.get("message")
            or ""
        )
        return str(msg)

    def _position_alive(self, symbol: str):
        pos = self.broker.get_position(symbol) or {}
        ok = bool(pos.get("ok", False))
        net_qty_signed = int(pos.get("net_qty") or 0)
        return pos, ok, net_qty_signed

    def execute_manual_exit(self, symbol, sm, tp_manager, reason="EMERGENCY"):
        """
        반환 규약:
        - {"status": "DONE"}                           : 이미 포지션 0
        - {"status": "SENT", "order_no": "...", ...}  : 시장가 정정/청산 요청 접수
        - {"status": "PENDING", ...}                  : 이미 정정/청산 추적 중
        - {"status": "COOLDOWN", ...}                 : 재시도 대기
        - {"status": "FAIL"}                          : 판단 보류

        손절 철학:
        1) 손절 트리거 시 open_orders 선조회로 발사 지연시키지 않는다.
        2) 메모리에 저장된 TP 주문번호가 있으면 즉시 시장가 정정을 먼저 시도한다.
        3) 정정 실패 시 즉시 포지션 생존 여부를 재확인한다.
        4) 포지션이 여전히 살아 있을 때에만 fallback 신규 시장가 청산을 허용한다.
        """
        now_ts = time.time()

        if getattr(sm, "last_exit_order_no", None):
            return {
                "status": "PENDING",
                "order_no": sm.last_exit_order_no,
                "phase": getattr(sm, "exit_phase", None),
                "reason": "exit_already_tracking",
            }

        lock_until = float(getattr(sm, "exit_lock_until_ts", 0.0) or 0.0)
        if now_ts < lock_until:
            return {
                "status": "PENDING",
                "order_no": getattr(sm, "exit_origin_order_no", None),
                "phase": getattr(sm, "exit_phase", None),
                "reason": "exit_locked_wait_confirm",
                "wait_sec": max(0.0, lock_until - now_ts),
            }

        logger.info("🚀 [%s] 청산 시퀀스 시작: symbol=%s", reason, symbol)

        pos, ok, net_qty_signed = self._position_alive(symbol)
        if not ok:
            logger.warning("[%s] 포지션 조회 실패 -> 청산 판단 보류", reason)
            return {"status": "FAIL"}

        net_qty = abs(net_qty_signed)
        if net_qty == 0:
            logger.info("[%s] 이미 포지션 0 -> 추가 청산 불필요", reason)
            tp_manager.reset()
            sm.tp_order_no = None
            sm.exit_phase = None
            sm.exit_origin_order_no = None
            sm.exit_lock_until_ts = 0.0
            return {"status": "DONE"}

        exit_side = 1 if net_qty_signed < 0 else 5
        
        # 수정 요청 반영 구간
        tp_no_raw = getattr(sm, "tp_order_no", None)
        tp_no_norm = self._norm_order_no(tp_no_raw)

        if tp_no_raw and tp_no_norm != "0":
            logger.info(
                "🚀 [%s] TP 주문번호(%s) 기반 즉시 시장가 정정 시도 qty=%s side=%s",
                reason,
                tp_no_raw,
                net_qty,
                exit_side,
            )

            res = self.broker.modify_order_to_market(
                original_order_no=tp_no_raw,
                symbol=symbol,
                side=exit_side,
                qty=net_qty,
            )

            if isinstance(res, dict) and res.get("status") == "SUCCESS":
                order_no = res.get("broker_order_id") or res.get("order_no") or str(tp_no_raw)
                logger.info("✅ [%s] 시장가 정정 접수 성공: %s", reason, order_no)
                return {
                    "status": "SENT",
                    "order_no": str(order_no),
                    "phase": "REVSE_SENT",
                    "origin_order_no": str(tp_no_raw),
                    "lock_sec": self.revise_lock_sec,
                }

            fail_msg = self._extract_msg(res)
            logger.warning("🚨 [%s] 시장가 정정 실패: %s", reason, fail_msg)

            time.sleep(self.fallback_position_recheck_sec)
            pos2, ok2, net_qty_signed2 = self._position_alive(symbol)
            if ok2 and int(net_qty_signed2) == 0:
                logger.info("[%s] 정정 실패 후 잔고 0 확인 -> 이미 청산 완료", reason)
                tp_manager.reset()
                sm.tp_order_no = None
                sm.exit_phase = None
                sm.exit_origin_order_no = None
                sm.exit_lock_until_ts = 0.0
                return {"status": "DONE"}

            if not ok2:
                logger.warning("[%s] 정정 실패 후 포지션 재확인 실패 -> 즉시 재시도", reason)
                return {
                    "status": "COOLDOWN",
                    "reason": "revise_failed_recheck_fail",
                    "wait_sec": 0.10,
                    "order_no": str(tp_no_raw),
                    "phase": "REVSE_RETRY_SOON",
                    "origin_order_no": str(tp_no_raw),
                    "lock_sec": 0.10,
                }

            net_qty2 = abs(int(net_qty_signed2 or 0))
            logger.warning(
                "[%s] 정정 실패 후 포지션 생존 확인 -> fallback 신규 시장가 청산 시도 qty=%s",
                reason,
                net_qty2,
            )

            res_odno = self.broker.place_order(
                {
                    "SYMBOL": symbol,
                    "SIDE": exit_side,
                    "QUANTITY": max(1, net_qty2),
                    "PRICE": None,
                }
            )

            if res_odno:
                logger.info("✅ [%s] fallback 신규 시장가 청산 주문 접수: %s", reason, res_odno)
                return {
                    "status": "SENT",
                    "order_no": str(res_odno),
                    "phase": "FALLBACK_MARKET_SENT",
                    "origin_order_no": str(tp_no_raw),
                    "lock_sec": self.revise_lock_sec,
                }

            logger.warning("[%s] fallback 신규 시장가 청산도 미접수 -> 짧게 재시도", reason)
            return {
                "status": "COOLDOWN",
                "reason": "fallback_market_retry_soon",
                "wait_sec": 0.15,
                "order_no": str(tp_no_raw),
                "phase": "FALLBACK_RETRY_SOON",
                "origin_order_no": str(tp_no_raw),
                "lock_sec": 0.15,
            }

        logger.warning("[%s] TP 주문번호 없음 -> 최후 fallback 신규 시장가 청산 시도", reason)

        res_odno = self.broker.place_order(
            {
                "SYMBOL": symbol,
                "SIDE": exit_side,
                "QUANTITY": net_qty,
                "PRICE": None,
            }
        )

        if not res_odno:
            logger.warning("[%s] 신규 시장가 청산 주문 미접수", reason)
            return {"status": "FAIL"}

        logger.info("✅ [%s] 신규 시장가 청산 주문 접수: %s", reason, res_odno)
        return {
            "status": "SENT",
            "order_no": str(res_odno),
            "phase": "FALLBACK_MARKET_SENT",
            "origin_order_no": None,
            "lock_sec": self.revise_lock_sec,
        }

    def monitor_and_execute(self, symbol, stop_loss_krw, sm, tp_manager):
        return False