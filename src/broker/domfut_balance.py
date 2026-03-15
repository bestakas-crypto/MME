# broker/domfut_balance.py
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import kis_auth as ka

log = logging.getLogger("koinvs.domfut_balance")

API_URL = "/uapi/domestic-futureoption/v1/trading/inquire-balance"


def _pick_trid(env: str) -> str:
    # v1_국내선물-004
    return "VTFO6118R" if (env or "").lower() == "paper" else "CTFO6118R"


def _to_rows(x: Any) -> List[Dict[str, Any]]:
    if x is None:
        return []
    if isinstance(x, list):
        return [r for r in x if isinstance(r, dict)]
    if isinstance(x, dict):
        return [x]
    return []


def _to_int(x: Any, default: int = 0) -> int:
    try:
        if x is None:
            return default
        s = str(x).strip()
        if not s:
            return default
        return int(float(s))
    except Exception:
        return default


def _to_float(x: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if x is None:
            return default
        s = str(x).strip()
        if not s:
            return default
        return float(s)
    except Exception:
        return default


def inquire_balance_raw(
    *,
    env: str,
    mgna_dvsn: str = "01",
    excc_stat_cd: str = "1",
    fk200: str = "",
    nk200: str = "",
    tr_cont: str = "",
    max_pages: int = 10,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], Dict[str, Any]]:
    """
    KIS v1_국내선물-004 잔고현황
    - output1: 포지션 리스트
    - output2: 계좌 요약
    - header: 응답 헤더 요약(tr_cont 등)
    연속조회 자동 처리 (최대 max_pages)

    주의:
    - output 필드명은 계정/상품/버전에 따라 바뀔 수 있어 "확실하지 않음".
    """
    trenv = ka.getTREnv()
    trid = _pick_trid(env)

    all_pos: List[Dict[str, Any]] = []
    last_summary: Dict[str, Any] = {}
    last_hdr: Dict[str, Any] = {}

    pages = 0
    while True:
        pages += 1
        if pages > max(1, int(max_pages)):
            log.warning("inquire_balance: max_pages reached (%s)", max_pages)
            break

        params = {
            "CANO": trenv.my_acct,
            "ACNT_PRDT_CD": trenv.my_prod,
            "MGNA_DVSN": mgna_dvsn,
            "EXCC_STAT_CD": excc_stat_cd,
            "CTX_AREA_FK200": fk200,
            "CTX_AREA_NK200": nk200,
        }

        res = ka._url_fetch(API_URL, trid, tr_cont, params)
        if not res.isOK():
            # 호출자에서 엔진 HALT 판단하도록 그대로 빈 값 반환
            try:
                res.printError(url=API_URL)
            except Exception:
                pass
            return [], {}, {"ok": False, "url": API_URL, "trid": trid}

        body = res.getBody()

        out1 = getattr(body, "output1", None)
        out2 = getattr(body, "output2", None)

        all_pos.extend(_to_rows(out1))
        if isinstance(out2, dict):
            last_summary = out2
        elif hasattr(out2, "__dict__"):
            last_summary = dict(out2.__dict__)
        else:
            last_summary = last_summary or {}

        hdr = res.getHeader()
        if hdr is not None and hasattr(hdr, "__dict__"):
            last_hdr = dict(hdr.__dict__)
        else:
            last_hdr = {"ok": True}

        # 연속조회
        trc = getattr(hdr, "tr_cont", "") if hdr is not None else ""
        fk200 = getattr(body, "ctx_area_fk200", "") if body is not None else ""
        nk200 = getattr(body, "ctx_area_nk200", "") if body is not None else ""

        if trc in ("M", "F"):
            tr_cont = "N"
            ka.smart_sleep()
            continue

        break

    return all_pos, last_summary, {"ok": True, **(last_hdr or {})}


# -----------------------------
# 대시보드/엔진용 정규화
# -----------------------------
def normalize_positions(positions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    output1을 대시보드용으로 정리

    - symbol: shtn_pdno (단축상품번호)
    - side: sll_buy_dvsn_name (BUY/SLL)
    - qty: cblc_qty
    - avg_price: ccld_avg_unpr1 (없으면 None)
    - upnl_krw_guess: evlu_pfls_amt (평가손익금액)  ※ 필드 존재는 "확실하지 않음"
    """
    out: List[Dict[str, Any]] = []
    for r in positions:
        sym = str(r.get("shtn_pdno") or r.get("pdno") or "").strip()

        side = str(r.get("sll_buy_dvsn_name") or r.get("sll_buy_dvsn_cd") or "").strip().upper()
        # 표준화: BUY / SLL
        if side in ("01", "SELL", "SLL", "매도"):
            side = "SLL"
        elif side in ("02", "BUY", "매수"):
            side = "BUY"

        qty = _to_int(r.get("cblc_qty"), 0)
        avg = _to_float(r.get("ccld_avg_unpr1"), None)

        # 평가손익(원화) 후보 키들
        upnl = None
        for k in ("evlu_pfls_amt", "evlu_pfls", "evlu_pfls_amt1", "pnl_amt", "pnl"):
            if k in r:
                upnl = _to_float(r.get(k), None)
                break

        out.append(
            {
                "symbol": sym,
                "side": side,  # BUY or SLL
                "qty": qty,
                "avg_price": avg,
                "upnl_krw_guess": upnl,
                "raw": r,
            }
        )
    return out


def extract_symbol_position_info(
    positions: List[Dict[str, Any]],
    *,
    symbol: str,
) -> Dict[str, Any]:
    """
    잔고(output1)에서 심볼 1개의 net_qty / avg_entry / upnl_krw(가능하면)를 뽑는다.

    반환:
      {
        "ok": True,
        "symbol": str,
        "net_qty": int,
        "avg_entry": float|None,
        "upnl_krw": float|None,   # 잔고 기반 (가능하면)
      }

    주의:
    - upnl_krw는 계좌/상품에 따라 필드가 없거나 의미가 달라질 수 있어 "확실하지 않음".
      (없으면 None → 엔진이 자체 틱계산 fallback)
    """
    rows = normalize_positions(positions)

    net_qty = 0
    avg_sum = 0.0
    qty_sum_for_avg = 0.0

    # upnl은 한 심볼에 여러 줄이 있을 수 있어서 합산 시도
    upnl_sum: Optional[float] = 0.0
    upnl_any = False

    for r in rows:
        if (r.get("symbol") or "") != symbol:
            continue

        qty = int(r.get("qty") or 0)
        if qty == 0:
            continue

        side = (r.get("side") or "").upper().strip()
        sign = 0
        if side == "BUY":
            sign = 1
        elif side == "SLL":
            sign = -1
        if sign == 0:
            continue

        signed = sign * qty
        net_qty += signed

        avg = r.get("avg_price")
        if avg is not None:
            avg_sum += float(avg) * abs(signed)
            qty_sum_for_avg += float(abs(signed))

        up = r.get("upnl_krw_guess")
        if up is not None:
            upnl_any = True
            upnl_sum = (upnl_sum or 0.0) + float(up)

    avg_entry = (avg_sum / qty_sum_for_avg) if qty_sum_for_avg > 0 else None
    upnl_krw = (upnl_sum if upnl_any else None)

    return {
        "ok": True,
        "symbol": symbol,
        "net_qty": int(net_qty),
        "avg_entry": avg_entry,
        "upnl_krw": upnl_krw,
    }