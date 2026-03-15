# MME/src/core/tp_manager.py
import math
import logging
from dataclasses import dataclass
from typing import Optional

from src.constants import (
    DEFAULT_TICK_SIZE,
    DEFAULT_TICK_VALUE_KRW,
    SIDE_BUY,
    SIDE_SELL,
)

# 사장님 지적사항: 로거 체계 통일
logger = logging.getLogger("MME.TP")

@dataclass
class TPConfig:
    target_profit_krw: int
    est_round_fee_krw: int = 0  # 왕복 수수료 보정

class TPManager:
    """
    Take Profit 주문 계산기
    파일명: MME/src/core/tp_manager.py
    개조 원칙: 틱 정렬(Alignment) 강화 및 상태 중복 제거
    """

    def __init__(self, broker):
        self.broker = broker
        # 사장님 지적사항: self.tp_order_no 제거 (StateMachine에서 통합 관리)

    # ----------------------------------------------------------------
    # [검수 반영] KRX 틱 단위 가격 정렬 함수
    # ----------------------------------------------------------------
    def _align_to_tick(self, price: float) -> float:
        """사장님 지적: 부동소수점 오차 방지 및 거래소 규격(틱 사이즈) 정렬"""
        if not price: return 0.0
        # 틱 사이즈로 나누고 반올림 후 다시 곱함
        tick_count = round(price / DEFAULT_TICK_SIZE)
        return round(tick_count * DEFAULT_TICK_SIZE, 2)

    def install_tp_for_position(
        self,
        symbol: str,
        side: int,
        quantity: int,
        avg_entry_price: float,
        cfg: TPConfig,
    ) -> Optional[str]:
        """
        포지션 체결가 기반 익절가 계산 및 주문 전송
        """
        if quantity <= 0 or not avg_entry_price:
            logger.warning("TPManager: 유효하지 않은 수량/진입가.")
            return None

        # 1. 익절 가격 계산
        if side == SIDE_SELL:
            tp_price = self._calc_tp_price_for_short(avg_entry_price, quantity, cfg)
        elif side == SIDE_BUY:
            tp_price = self._calc_tp_price_for_long(avg_entry_price, quantity, cfg)
        else:
            return None

        # 2. 사장님 지적사항: 틱 단위 정렬 (거절 방지 핵심)
        tp_price = self._align_to_tick(tp_price)

        # 3. 로깅 (정확한 틱 수 계산 포함)
        ticks_move = int(round(abs(avg_entry_price - tp_price) / DEFAULT_TICK_SIZE))
        logger.info(f"🎯 TP 계산: {avg_entry_price} -> {tp_price:.2f} ({ticks_move}틱 이동)")

        # 4. 청산 주문 발송 (반대 방향)
        exit_side = SIDE_BUY if side == SIDE_SELL else SIDE_SELL
        
        # 사장님 지적사항: kis_api 규격(ORDER_TYPE 등)에 맞춘 필드 구성 확인 필요
        order_payload = {
            "SYMBOL": symbol,
            "SIDE": exit_side,
            "QUANTITY": quantity,
            "PRICE": tp_price,
            "ORD_TYPE": "limit",  # API 규격에 따라 'ORDER_TYPE' 등으로 변경 가능
            "TAG": "TP_INSTALL"
        }

        # 5. 주문 전송 (결과는 SM에서 관리하므로 리턴만 함)
        return self.broker.place_order(order_payload)

    # ---------- 내부 계산 로직 ----------

    def _calc_tp_price_for_short(self, avg_entry, qty, cfg) -> float:
        """매도 포지션 익절가 계산 (진입가 - 이동폭)"""
        gross_target = cfg.target_profit_krw + cfg.est_round_fee_krw
        ticks_needed = math.ceil(gross_target / (qty * DEFAULT_TICK_VALUE_KRW))
        price_move = ticks_needed * DEFAULT_TICK_SIZE
        return avg_entry - price_move

    def _calc_tp_price_for_long(self, avg_entry, qty, cfg) -> float:
        """매수 포지션 익절가 계산 (진입가 + 이동폭)"""
        gross_target = cfg.target_profit_krw + cfg.est_round_fee_krw
        ticks_needed = math.ceil(gross_target / (qty * DEFAULT_TICK_VALUE_KRW))
        price_move = ticks_needed * DEFAULT_TICK_SIZE
        return avg_entry + price_move

    def reset(self):
        """기존 코드와의 하위 호환성을 위해 유지하되 로직은 비움"""
        pass