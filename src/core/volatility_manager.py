# MME/src/core/volatility_manager.py
import time
from collections import deque
from dataclasses import dataclass
from itertools import islice
from src.utils.logger import logger

@dataclass
class Candle:
    bucket_ts: int  # Second 단위 정규화된 시작 시각
    open: float
    high: float
    low: float
    close: float

    @property
    def range(self) -> float:
        """봉의 고저폭 (Volatility 측정의 핵심 단위)"""
        return float(self.high) - float(self.low)

class VolatilityManager:
    """
    1단계 변동성 측정 전용 매니저 (최종 확정형)
    - ms/sec 타임스탬프 자동 보정
    - 역순 틱(Out-of-order) 방어로 시계열 무결성 보장
    - history_size >= range_window 논리적 보호 적용
    - 5초 단위 OHLC 버킷 집계 및 갭 보정
    """

    # [튜닝 포인트] 장중 로그(avg_range)를 확인하며 이 테이블의 임계값을 조정하세요.
    LEVEL_TABLE = (
        (0.05, 1, "VERY_LOW"),
        (0.08, 2, "LOW"),
        (0.12, 3, "LOW"),
        (0.18, 4, "LOW_MID"),
        (0.25, 5, "MID"),
        (0.33, 6, "MID"),
        (0.42, 7, "MID_HIGH"),
        (0.55, 8, "HIGH"),
        (0.70, 9, "VERY_HIGH"),
        (float("inf"), 10, "EXTREME"),
    )

    def __init__(self, bucket_sec=5, history_size=120, range_window=20):
        # 유효성 및 논리적 관계 보호 (사장님 최종 권고 반영)
        self.bucket_sec = max(1, int(bucket_sec))
        self.range_window = max(1, int(range_window))
        # 히스토리는 최소한 윈도우 크기만큼은 확보되어야 warm-up이 가능함
        self.history = deque(maxlen=max(self.range_window, int(history_size)))
        
        self.current = None
        self._last_warm = False
        self._last_level = None
        self._last_label = None

    def on_event(self, event):
        """MultiBus로부터 가격 이벤트를 수신 (ms/sec 호환 처리)"""
        if not isinstance(event, dict) or event.get("type") != "price":
            return

        try:
            price = float(event.get("price"))
            raw_ts = float(event.get("ts") or time.time())

            # [보정] WS feed의 ms(13자리) 단위를 sec(10자리) 단위로 정규화
            ts = raw_ts / 1000.0 if raw_ts > 10_000_000_000 else raw_ts
        except (ValueError, TypeError):
            return

        if price <= 0:
            return

        self.add_tick(price, ts)

    def add_tick(self, price, ts):
        """틱 데이터를 버킷에 할당 (역순 틱 방어 포함)"""
        bucket_ts = int(ts // self.bucket_sec) * self.bucket_sec

        if self.current is None:
            self.current = Candle(bucket_ts, price, price, price, price)
            self._maybe_log_state_change()
            return

        # [핵심 방어] 과거 시점의 틱 무시 (시계열 오염 방지)
        if bucket_ts < self.current.bucket_ts:
            return

        # 동일 시간 버킷 내 업데이트
        if bucket_ts == self.current.bucket_ts:
            self.current.high = max(self.current.high, price)
            self.current.low = min(self.current.low, price)
            self.current.close = price
            return

        # 새 버킷 시작 시 이전 봉 확정
        self.history.append(self.current)

        # 갭(무체결 구간) 처리: 이전 종가로 Flat Candle 생성
        prev_close = self.current.close
        gap_ts = self.current.bucket_ts + self.bucket_sec
        while gap_ts < bucket_ts:
            flat = Candle(gap_ts, prev_close, prev_close, prev_close, prev_close)
            self.history.append(flat)
            gap_ts += self.bucket_sec

        # 현재 봉 교체
        self.current = Candle(bucket_ts, price, price, price, price)
        self._maybe_log_state_change()

    def get_avg_range(self) -> float:
        """최근 완료된 N봉의 평균 고저폭 반환"""
        h_len = len(self.history)
        if h_len <= 0:
            return 0.0

        start = max(0, h_len - self.range_window)
        candles = list(islice(self.history, start, h_len))
        if not candles:
            return 0.0

        return float(sum(c.range for c in candles)) / float(len(candles))

    def is_warm(self) -> bool:
        """데이터 충분 축적 여부 확인 (20봉 기준)"""
        return len(self.history) >= self.range_window

    def get_level(self) -> int:
        if not self.is_warm():
            return 0
        avg_range = self.get_avg_range()
        for limit, level, _ in self.LEVEL_TABLE:
            if avg_range <= limit:
                return int(level)
        return 10

    def get_label(self) -> str:
        if not self.is_warm():
            return "WARMING_UP"
        avg_range = self.get_avg_range()
        for limit, _, label in self.LEVEL_TABLE:
            if avg_range <= limit:
                return label
        return "EXTREME"

    def get_snapshot(self) -> dict:
        """API 응답용 데이터 요약"""
        return {
            "bucket_sec": self.bucket_sec,
            "range_window": self.range_window,
            "history_size": len(self.history),
            "warm": self.is_warm(),
            "avg_range": round(self.get_avg_range(), 6),
            "level": self.get_level(),
            "label": self.get_label(),
            "current_bucket_ts": int(self.current.bucket_ts) if self.current else None,
            "last_close": float(self.current.close) if self.current else None,
        }

    def _maybe_log_state_change(self):
        """중요 상태 변화 시에만 로그 기록"""
        warm = self.is_warm()
        level = self.get_level()
        label = self.get_label()

        if warm and not self._last_warm:
            logger.info(
                f"[VOL] Warm-up complete | history={len(self.history)} avg_range={self.get_avg_range():.4f} level={level} label={label}"
            )
        self._last_warm = warm

        if warm and (level != self._last_level or label != self._last_label):
            logger.info(
                f"[VOL] Level changed | {self._last_level or 0}->{level} ({label}) avg_range={self.get_avg_range():.4f}"
            )
            self._last_level = level
            self._last_label = label