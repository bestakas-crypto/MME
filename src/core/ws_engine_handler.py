# MME/src/core/ws_engine_handler.py
from __future__ import annotations

# 사장님 지적사항: 하드코딩 대신 프로젝트 상수를 사용하여 정합성 확보
from src.constants import SIDE_BUY, SIDE_SELL
from src.state_machine import State
from src.utils.logger import logger

class WSEngineHandler:
    """
    WebSocket 가격 이벤트 핸들러
    파일명: MME/src/core/ws_engine_handler.py
    수정 사항: enqueue() 인터페이스 추가, 상수 적용, 상태 관리 강화
    """

    def __init__(self, engine, sl_manager, tp_manager):
        self.engine = engine
        self.sm = getattr(engine, "sm", engine)
        self.sl_manager = sl_manager
        self.tp_manager = tp_manager

        self.monitoring = False
        self.symbol = None
        self.side = None
        self.sl_price = 0.0
        # tp_price는 사장님 명령대로 로직에서 완전히 제외 (인터페이스만 유지)
        self.tp_price = 0.0

    def _get_current_state(self):
        """Engine 또는 StateMachine 객체에서 현재 상태 안전하게 획득"""
        if hasattr(self.engine, "current_state"):
            return self.engine.current_state
        return getattr(self.sm, "current_state", None)

    # ----------------------------------------------------------------
    # [검수 반영] WS 피드(KisKrxfutPriceFeed)와의 호환성을 위한 enqueue 추가
    # ----------------------------------------------------------------
    def enqueue(self, event: dict):
        """EventBus 또는 WS 피드가 이 메서드를 호출하므로 on_event로 연결"""
        self.on_event(event)

    def set_monitoring(self, symbol, side, tp_p, sl_p):
        """손절가 감시 시작 (0 이하의 손절가는 방어 코드로 차단)"""
        self.symbol = str(symbol or "").strip()
        self.side = int(side) if side is not None else None
        self.sl_price = float(sl_p or 0.0)
        
        if self.sl_price <= 0:
            logger.warning("📡 [WS_MONITOR] 유효하지 않은 손절가(%.2f). 감시를 시작하지 않습니다.", self.sl_price)
            return

        self.monitoring = True
        logger.info(
            "📡 [WS_MONITOR] 시작 | symbol=%s side=%s SL=%.2f",
            self.symbol, self.side, self.sl_price
        )

    def stop_monitoring(self):
        """사장님 지적사항: 잔존 상태값까지 모두 깔끔하게 초기화"""
        prev_symbol = self.symbol
        self.monitoring = False
        self.symbol = None
        self.side = None
        self.sl_price = 0.0
        self.tp_price = 0.0

        if prev_symbol:
            logger.info("📡 [WS_MONITOR] 종료 | %s", prev_symbol)

    def on_event(self, event):
        """실시간 시세 이벤트를 분석하여 손절가 터치 시 엔진에 신호 전달"""
        if not self.monitoring or not isinstance(event, dict):
            return

        if event.get("type") != "price":
            return

        symbol = str(event.get("symbol") or "").strip()
        if not symbol or symbol != self.symbol:
            return

        raw_price = event.get("price")
        if raw_price is None:
            return

        try:
            curr_p = float(raw_price)
        except (ValueError, TypeError):
            return

        # 1. 상태 확인: TP_ARMED(브로커 위임 중)일 때만 작동 (방어적 설계)
        current_state = self._get_current_state()
        if current_state != State.TP_ARMED:
            return

        # 2. [사장님 핵심 로직] 상수(SIDE_BUY/SELL)를 사용하여 손절 터치 판단
        hit_sl = False
        if self.side == SIDE_BUY:  # 매수 포지션 -> 가격 하락 시 손절
            if curr_p <= self.sl_price:
                hit_sl = True
        elif self.side == SIDE_SELL:  # 매도 포지션 -> 가격 상승 시 손절
            if curr_p >= self.sl_price:
                hit_sl = True

        # 3. 손절 터치 시 상태 전이 (이후 청산은 main.py 루프가 담당)
        if hit_sl:
            logger.critical(
                "🚨 [WS] 손절가 터치 감지! 즉시 탈출 수행 | curr=%.2f SL=%.2f",
                curr_p, self.sl_price
            )
            # sm.transition_to를 통해 엔진의 청산 로직(EXIT_PENDING) 가동
            if self.sm.transition_to(State.EXIT_PENDING):
                self.stop_monitoring()
            else:
                logger.warning("[WS] EXIT_PENDING 전이 실패 (이미 진행 중이거나 상태 비정상)")