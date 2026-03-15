# MME/src/state_machine.py
from enum import Enum
from src.utils.logger import logger

class State(Enum):
    IDLE = "IDLE"
    ENTRY_PENDING = "ENTRY_PENDING"
    POSITION_OPEN = "POSITION_OPEN"
    TP_ARMED = "TP_ARMED"
    EXIT_PENDING = "EXIT_PENDING"
    HALTED = "HALTED"

class StateMachine:
    def __init__(self):
        self.current_state = State.IDLE
        self.active_command = None
        self.last_check_time = 0.0

        # --- [보존] 주문 추적 핵심 필드 ---
        self.entry_order_no = None
        self.tp_order_no = None
        self.last_exit_order_no = None
        self.last_exit_attempt_ts = 0.0
        self.last_exit_order_ts = 0.0
        self.exit_phase = None
        self.exit_origin_order_no = None
        self.exit_lock_until_ts = 0.0
        self.last_entry_fill_ts = 0.0
        self.last_entry_order_ts = 0.0
        self.poll_interval = 0.7

        # --- [확장] 자동화 및 웹훅 상태 ---
        self.last_webhook_payload = None
        self.last_webhook_regime = "off"
        self.last_webhook_side = "0"
        self.last_webhook_bar_time = ""
        self.last_webhook_symbol = ""
        self.last_webhook_received_ts = 0.0 
        
        self.trading_mode = "MANUAL"
        self.auto_enabled = False
        self.auto_interval = 60.0
        self.last_auto_check_ts = 0.0
        self.last_auto_exec_bar_time = ""
        self.engine_enabled = True
        
        # [중요] 부팅 시 main.py에서 설정 파일과 동기화됨
        self.dashboard_params = {"quantity": 1, "target_profit_krw": 50000, "stop_loss_krw": 200000}

        self._allowed_transitions = {
            State.IDLE: [State.ENTRY_PENDING, State.HALTED],
            State.ENTRY_PENDING: [State.POSITION_OPEN, State.IDLE, State.HALTED],
            State.POSITION_OPEN: [State.TP_ARMED, State.EXIT_PENDING, State.IDLE, State.HALTED],
            State.TP_ARMED: [State.EXIT_PENDING, State.IDLE, State.HALTED],
            State.EXIT_PENDING: [State.IDLE, State.HALTED],
            State.HALTED: [State.IDLE],
        }

    def transition_to(self, new_state: State) -> bool:
        allowed = self._allowed_transitions.get(self.current_state, [])
        if new_state not in allowed:
            logger.warning("❌ TRANSITION_DENIED: %s -> %s", self.current_state.value, new_state.value)
            return False
        
        old_state = self.current_state
        self.current_state = new_state
        logger.info("✅ STATE_CHANGED: %s -> %s", old_state.value, new_state.value)
        return True

    def set_trading_mode(self, mode: str) -> None:
        # [복원] 잘못된 모드 입력 시 경고 로그 및 차단 로직
        mode_u = str(mode or "").strip().upper()
        if mode_u not in ("MANUAL", "AUTO"):
            logger.warning("INVALID_TRADING_MODE: %r", mode)
            return
        
        self.trading_mode = mode_u
        self.auto_enabled = (mode_u == "AUTO")
        logger.info("TRADING_MODE_CHANGED: %s", self.trading_mode)