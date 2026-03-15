# src/core/realtime/kis_ws_krx.py
from __future__ import annotations

import os
import json
import time
import asyncio
import threading
import logging
from typing import Optional, Any, Dict, Tuple

import requests
import websockets
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK

log = logging.getLogger("koinvst.krx_ws")


def _get_approval_key(appkey: str, appsecret: str, env: str) -> str:
    if env == "paper":
        base_url = "https://openapivts.koreainvestment.com:29443"
    else:
        base_url = "https://openapi.koreainvestment.com:9443"

    url = f"{base_url}/oauth2/Approval"
    payload = {
        "grant_type": "client_credentials",
        "appkey": appkey,
        "secretkey": appsecret,
    }
    r = requests.post(
        url,
        headers={"Content-Type": "application/json"},
        data=json.dumps(payload),
        timeout=10,
    )
    r.raise_for_status()
    j = r.json()
    if "approval_key" not in j:
        raise RuntimeError(f"approval_key not found: {j}")
    return j["approval_key"]


def _ws_url(env: str) -> str:
    return "ws://ops.koreainvestment.com:31000" if env == "paper" else "ws://ops.koreainvestment.com:21000"


def _make_subscribe_msg(approval_key: str, custtype: str, tr_id: str, tr_key: str) -> str:
    payload = {
        "header": {
            "approval_key": approval_key,
            "custtype": custtype,
            "tr_type": "1",  # 등록
            "content-type": "utf-8",
        },
        "body": {"input": {"tr_id": tr_id, "tr_key": tr_key}},
    }
    return json.dumps(payload, ensure_ascii=False)


def _parse_pipe_packet(raw: str) -> Optional[Tuple[str, str, str]]:
    # 기대: 0|TRID|CNT|DATA...
    parts = raw.split("|", 3)
    if len(parts) < 4:
        return None
    _, trid, cnt, data = parts
    return trid, cnt, data


class KisKrxfutPriceFeed:
    """
    KIS KRX 선물 WS PriceFeed (실전 최종 통합본)
    - 스레드 1개 + asyncio.run 1회
    - 내부에서 재연결 루프(지수 백오프)
    - recv timeout + ping/pong 하트비트(좀비 연결 제거)
    - stop.wait()로 백오프 대기 중 즉시 종료
    - KIS "PINGPONG" 텍스트 핑퐁 에코 지원
    - 실시간 데이터: 0|TRID|CNT|DATA, DATA는 ^ 구분
    """

    def __init__(self, settings: dict, bus=None):
        self.settings = settings
        self.bus = bus

        self.env = (settings.get("env") or os.getenv("KIS_ENV") or "paper").lower()
        self.appkey = (settings.get("kis_appkey") or os.getenv("KIS_APPKEY") or "").strip()
        self.appsecret = (settings.get("kis_appsecret") or os.getenv("KIS_APPSECRET") or "").strip()

        self.custtype = (os.getenv("KIS_CUSTTYPE", "P") or "P").strip().upper()

        self.tr_id = (
            (settings.get("krx_ws_tr_id") or "").strip()
            or (os.getenv("KRX_WS_TR_ID", "") or "").strip()
            or "H0IFCNT0"
        )

        self.tr_key = (
            (settings.get("krx_ws_tr_key") or "").strip()
            or (os.getenv("KRX_WS_TR_KEY", "") or "").strip()
            or "A05603"
        )

        # 엔진/로그/이벤트에서 쓰는 공통 심볼
        self.symbol = (
            (settings.get("default_symbol") or "").strip()
            or (settings.get("symbol") or "").strip()
            or self.tr_key
        )

        # DATA("^")에서 현재가가 있는 인덱스
        self.last_index = int(os.getenv("KRX_LAST_INDEX", str(settings.get("krx_last_index", 5))))

        # 로그 폭주 방지(초)
        self._print_interval = float(os.getenv("KRX_PRINT_INTERVAL_SEC", "0.10"))

        # 하트비트(초): recv가 이 시간 동안 안 오면 ping으로 연결 상태 확인
        self._recv_timeout = float(os.getenv("KRX_WS_RECV_TIMEOUT_SEC", "30.0"))
        self._ping_timeout = float(os.getenv("KRX_WS_PING_TIMEOUT_SEC", "5.0"))

        # 백오프
        self._backoff_initial = float(os.getenv("KRX_WS_BACKOFF_BASE_SEC", "1.0"))
        self._backoff_max = float(os.getenv("KRX_WS_BACKOFF_MAX_SEC", "30.0"))

        # 종료/스레드
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if not self.appkey or not self.appsecret:
            raise RuntimeError("KIS_APPKEY/KIS_APPSECRET 설정이 필요합니다.")

        if self._thread and self._thread.is_alive():
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run_thread,
            daemon=True,
            name="KisKrxfutPriceFeed",
        )
        self._thread.start()

        log.info(
            "✅ KRX WS PriceFeed started (env=%s tr_id=%s tr_key=%s symbol=%s last_index=%s)",
            self.env,
            self.tr_id,
            self.tr_key,
            self.symbol,
            self.last_index,
        )

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        log.info("🛑 KRX WS PriceFeed stopped")

    def _run_thread(self) -> None:
        asyncio.run(self._run_forever())

    async def _run_forever(self) -> None:
        """
        ✅ 절대 죽지 않는 외부 루프
        - _connect_and_consume()가 어떤 예외를 내든 여기서 잡고 백오프 후 재연결
        - 백오프 대기 중 stop 이벤트가 오면 즉시 종료
        """
        backoff = self._backoff_initial
        while not self._stop.is_set():
            try:
                await self._connect_and_consume()
                # 정상 종료 케이스(거의 없음): backoff 리셋 후 다음 루프
                backoff = self._backoff_initial
            except Exception as e:
                if self._stop.is_set():
                    break

                sleep_s = min(max(backoff, self._backoff_initial), self._backoff_max)
                log.warning("⚠️ KRX WS disconnected: %s (reconnect in %.1fs)", e, sleep_s, exc_info=True)

                # time.sleep 대신 stop.wait처럼: asyncio에서 stop 이벤트를 폴링
                # (스레드 이벤트라 직접 await 불가 → 짧게 쪼개서 대기)
                waited = 0.0
                step = 0.2
                while waited < sleep_s and not self._stop.is_set():
                    await asyncio.sleep(step)
                    waited += step

                backoff = min(self._backoff_max, max(self._backoff_initial, backoff * 2.0))

    async def _connect_and_consume(self) -> None:
        """
        한 번의 연결 세션을 책임진다.
        - approval_key는 재연결마다 새로 받는다(안전)
        - recv timeout 시 ping으로 확인, 실패하면 예외로 끊고 외부 루프에서 재연결
        """
        if self._stop.is_set():
            return

        approval_key = _get_approval_key(self.appkey, self.appsecret, self.env)
        url = _ws_url(self.env)
        sub_msg = _make_subscribe_msg(approval_key, self.custtype, self.tr_id, self.tr_key)

        ws = None
        last_print_t = 0.0

        try:
            # ping_interval=None: 우리가 직접 ping으로 “보초”를 설계
            ws = await asyncio.wait_for(
                websockets.connect(
                    url,
                    ping_interval=None,
                    close_timeout=5,
                    max_queue=1024,
                ),
                timeout=10.0,
            )

            await ws.send(sub_msg)
            log.info("📡 subscribed: tr_id=%s tr_key=%s", self.tr_id, self.tr_key)

            while not self._stop.is_set():
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=self._recv_timeout)
                except asyncio.TimeoutError:
                    # 조용하면 ping으로 생존 확인
                    try:
                        pong_waiter = ws.ping()
                        await asyncio.wait_for(pong_waiter, timeout=self._ping_timeout)
                        continue
                    except Exception as e:
                        raise RuntimeError(f"ping_failed:{e}") from e

                if not msg:
                    continue

                # KIS 텍스트 PINGPONG 에코
                if isinstance(msg, str) and "PINGPONG" in msg:
                    try:
                        await ws.send(msg)
                    except Exception:
                        raise
                    continue

                # bytes → str
                if isinstance(msg, (bytes, bytearray)):
                    msg = msg.decode("utf-8", errors="ignore")

                s = str(msg).strip()
                if not s:
                    continue

                # 실시간 데이터는 '0|'로 시작하는 케이스가 일반적
                if not s.startswith("0|"):
                    continue

                parsed = _parse_pipe_packet(s)
                if not parsed:
                    continue
                trid, _cnt, data = parsed
                if trid != self.tr_id:
                    continue

                fields = data.split("^")
                if self.last_index < 0 or self.last_index >= len(fields):
                    now = time.time()
                    if now - last_print_t >= self._print_interval:
                        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
                        log.warning(
                            "🟠 KRX FUT INDEX OOB | %s | tr_key=%s | last_index=%s | fields_len=%s | head=%s",
                            ts_str,
                            self.tr_key,
                            self.last_index,
                            len(fields),
                            fields[:20],
                        )
                        last_print_t = now
                    continue

                price_raw = fields[self.last_index].strip()
                try:
                    price_f = float(price_raw)
                except Exception:
                    now = time.time()
                    if now - last_print_t >= self._print_interval:
                        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
                        log.warning(
                            "🟠 KRX FUT PRICE PARSE FAIL | %s | tr_key=%s | price_raw=%r | head=%s",
                            ts_str,
                            self.tr_key,
                            price_raw,
                            fields[:20],
                        )
                        last_print_t = now
                    continue

                now = time.time()
                if now - last_print_t >= self._print_interval:
                    ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
                    log.info("🟢 KRX FUT PRICE | %s | tr_key=%s | price=%s", ts_str, self.tr_key, price_raw)
                    last_print_t = now

                if self.bus:
                    ts_ms = int(now * 1000)
                    event: Dict[str, Any] = {
                        "type": "price",
                        "symbol": self.symbol,
                        "price": price_f,
                        "ts": ts_ms,
                        "tr_id": self.tr_id,
                        "raw": None,
                    }
                    self.bus.enqueue(event)

        except (ConnectionClosedError, ConnectionClosedOK) as e:
            # no close frame 포함해서 대부분 여기/또는 상위 Exception으로 들어옴
            raise RuntimeError(f"ws_closed:{e}") from e
        finally:
            if ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass