# src/core/price_cache.py
from __future__ import annotations

import os
import threading
import time

from src.utils.logger import logger


class PriceCache:
    """
    REST 기반 가격 캐시
    - fetcher(symbol) -> snapshot(dict) 호출 결과를 저장
    - 현재 main.py에서 REST fallback/보조 계층으로 사용
    - 예전 _sync_price_cache() 스타일과도 호환되도록 set_poll_interval 제공
    - 향후 WS 직접 주입 대비 update_snapshot 제공
    """

    def __init__(
        self,
        fetcher,
        stale_after_sec=None,
        default_poll_interval=None,
        min_poll_interval=0.5,
        max_poll_interval=5.0,
    ):
        self.fetcher = fetcher

        self.stale_after_sec = float(
            stale_after_sec or os.getenv("PRICE_STALE_AFTER_SEC", "2.0")
        )
        self.default_poll_interval = float(
            default_poll_interval or os.getenv("POLL_INTERVAL", "0.7")
        )
        self.min_poll_interval = float(min_poll_interval)
        self.max_poll_interval = float(max_poll_interval)

        self._lock = threading.Lock()
        self._running = False
        self._symbols = set()
        self._snapshots = {}
        self._poll_interval = self.default_poll_interval
        self._thread = None

    def register_symbol(self, symbol: str):
        symbol = str(symbol or "").strip()
        if not symbol:
            return
        with self._lock:
            self._symbols.add(symbol)

    def set_poll_interval(self, sec: float):
        try:
            sec_f = float(sec)
        except Exception:
            logger.warning("[PRICE_CACHE] 잘못된 poll interval: %r", sec)
            return

        sec_f = max(self.min_poll_interval, min(self.max_poll_interval, sec_f))

        with self._lock:
            self._poll_interval = sec_f

    def start(self):
        if self._running:
            return

        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="PriceCache")
        self._thread.start()

        logger.info(
            "[PRICE_CACHE] started (stale_after=%.2fs poll=%.2fs)",
            self.stale_after_sec,
            self.default_poll_interval,
        )

    def stop(self):
        self._running = False
        logger.info("[PRICE_CACHE] stopped")

    def get_snapshot(self, symbol: str):
        symbol = str(symbol or "").strip()
        with self._lock:
            snap = self._snapshots.get(symbol)

        if snap is None:
            return {"ok": False, "stale": True, "symbol": symbol}

        return snap

    def update_snapshot(self, symbol: str, snapshot: dict):
        """
        향후 WS 가격 직접 주입 대비용
        """
        symbol = str(symbol or "").strip()
        if not symbol:
            return

        if not isinstance(snapshot, dict):
            return

        with self._lock:
            self._snapshots[symbol] = snapshot

    def _run(self):
        while self._running:
            with self._lock:
                symbols = list(self._symbols)
                interval = self._poll_interval

            if not symbols:
                time.sleep(0.5)
                continue

            for s in symbols:
                if not self._running:
                    break

                try:
                    snap = self.fetcher(s)
                    if isinstance(snap, dict):
                        with self._lock:
                            self._snapshots[s] = snap
                except Exception as e:
                    logger.debug("[PRICE_CACHE] fetch fail: symbol=%s err=%s", s, e, exc_info=True)

            time.sleep(interval)