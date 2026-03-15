# src/constants.py

# --- 주문 방향 (Side) ---
SIDE_BUY  = 1      # 매수 (Long)
SIDE_SELL = 5      # 매도 (Short)
SIDE_FLAT = 0      # 전량 강제 청산 (Close All)

# --- 종목 설정 (기본값: 코스피200 선물 정규) ---
# 미니/다른 선물은 엔진에서 이 값을 덮어써서 사용
DEFAULT_TICK_SIZE      = 0.05    # 최소 호가 단위
DEFAULT_TICK_VALUE_KRW = 12500  # 1틱당 가치 (1계약 기준)

# --- 폴링 및 감시 로직 ---
MAX_POLL_INTERVAL_SEC = 5.0
MIN_POLL_INTERVAL_SEC = 1.0
NEAR_THRESHOLD_RATIO  = 0.8
BUFFER_KRW            = 10000

# --- 경로 설정 ---
COMMAND_FILE = "config/order_cmd.conf"
LOG_DIR      = "logs"
DB_FILE      = "data/mme.db"
