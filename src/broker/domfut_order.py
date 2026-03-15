# src/broker/domfut_order.py
import os
import sys
import logging
from typing import Literal, Dict, Any

sys.path.extend(["../..", "."])
import kis_auth as ka

log = logging.getLogger("koinvs.domfut_order")

ORDER_API_URL = "/uapi/domestic-futureoption/v1/trading/order"
RVSECNCL_API_URL = os.getenv(
    "FUT_RVSECNCL_URL",
    "/uapi/domestic-futureoption/v1/trading/order-rvsecncl",
)


def order(
    env_dv: Literal["demo", "real"],
    ord_dv: Literal["day", "night"],
    ord_prcs_dvsn_cd: str,
    cano: str,
    acnt_prdt_cd: str,
    sll_buy_dvsn_cd: str,
    shtn_pdno: str,
    ord_qty: str,
    unit_price: str,
    nmpr_type_cd: str,
    krx_nmpr_cndt_cd: str,
    ord_dvsn_cd: str,
    ctac_tlno: str = "",
    fuop_item_dvsn_cd: str = "",
) -> Dict[str, Any]:
    if env_dv == "real":
        if ord_dv == "day":
            tr_id = "TTTO1101U"
        elif ord_dv == "night":
            tr_id = "STTN1101U"
        else:
            raise ValueError("ord_dv can only be 'day' or 'night'")
    elif env_dv == "demo":
        if ord_dv == "day":
            tr_id = "VTTO1101U"
        else:
            raise ValueError("ord_dv can only be 'day' for demo environment")
    else:
        raise ValueError("env_dv can only be 'real' or 'demo'")

    params = {
        "ORD_PRCS_DVSN_CD": ord_prcs_dvsn_cd,
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "SLL_BUY_DVSN_CD": sll_buy_dvsn_cd,
        "SHTN_PDNO": shtn_pdno,
        "ORD_QTY": ord_qty,
        "UNIT_PRICE": unit_price,
        "NMPR_TYPE_CD": nmpr_type_cd,
        "KRX_NMPR_CNDT_CD": krx_nmpr_cndt_cd,
        "ORD_DVSN_CD": ord_dvsn_cd,
        "CTAC_TLNO": ctac_tlno,
        "FUOP_ITEM_DVSN_CD": fuop_item_dvsn_cd,
    }

    res = ka._url_fetch(ORDER_API_URL, tr_id, "", params, postFlag=True)

    if res.isOK():
        body = res.getBody()
        out = getattr(body, "output", None)

        if isinstance(out, dict):
            return out
        if isinstance(out, list) and out:
            if isinstance(out[0], dict):
                return out[0]
        if hasattr(body, "__dict__") and isinstance(body.__dict__, dict):
            return dict(body.__dict__)

        return {"ok": True, "raw": str(body)}

    try:
        res.printError(url=ORDER_API_URL)
    except Exception:
        pass

    return {"ok": False, "error": "request_failed"}


def _resolve_rvsecncl_trid(
    env_dv: Literal["demo", "real"],
    day_dv: Literal["day", "night"],
) -> str:
    env_dv = (env_dv or "").strip().lower()
    day_dv = (day_dv or "").strip().lower()

    if env_dv == "demo":
        if day_dv != "day":
            raise ValueError("demo environment does not support night revise/cancel")
        tr_id = os.getenv("FUT_RVSECNCL_TRID_PAPER_DAY", "").strip()
        if not tr_id:
            raise RuntimeError("FUT_RVSECNCL_TRID_PAPER_DAY is empty")
        return tr_id

    if env_dv == "real":
        if day_dv == "day":
            tr_id = os.getenv("FUT_RVSECNCL_TRID_LIVE_DAY", "").strip()
            if not tr_id:
                raise RuntimeError("FUT_RVSECNCL_TRID_LIVE_DAY is empty")
            return tr_id

        if day_dv == "night":
            tr_id = os.getenv("FUT_RVSECNCL_TRID_LIVE_NIGHT", "").strip()
            if not tr_id:
                raise RuntimeError("FUT_RVSECNCL_TRID_LIVE_NIGHT is empty")
            return tr_id

        raise ValueError("day_dv can only be 'day' or 'night'")

    raise ValueError("env_dv can only be 'real' or 'demo'")


def order_rvsecncl(
    env_dv: Literal["demo", "real"],
    day_dv: Literal["day", "night"],
    ord_prcs_dvsn_cd: str,
    cano: str,
    acnt_prdt_cd: str,
    rvse_cncl_dvsn_cd: str,
    orgn_odno: str,
    ord_qty: str,
    unit_price: str,
    nmpr_type_cd: str,
    krx_nmpr_cndt_cd: str,
    rmn_qty_yn: str,
    ord_dvsn_cd: str,
    fuop_item_dvsn_cd: str = "",
) -> Dict[str, Any]:
    tr_id = _resolve_rvsecncl_trid(env_dv=env_dv, day_dv=day_dv)

    params = {
        "ORD_PRCS_DVSN_CD": str(ord_prcs_dvsn_cd).strip(),
        "CANO": str(cano).strip(),
        "ACNT_PRDT_CD": str(acnt_prdt_cd).strip(),
        "RVSE_CNCL_DVSN_CD": str(rvse_cncl_dvsn_cd).strip(),
        "ORGN_ODNO": str(orgn_odno).strip(),
        "ORD_QTY": str(ord_qty).strip(),
        "UNIT_PRICE": str(unit_price).strip(),
        "NMPR_TYPE_CD": str(nmpr_type_cd).strip(),
        "KRX_NMPR_CNDT_CD": str(krx_nmpr_cndt_cd).strip(),
        "RMN_QTY_YN": str(rmn_qty_yn).strip(),
        "ORD_DVSN_CD": str(ord_dvsn_cd).strip(),
        "FUOP_ITEM_DVSN_CD": str(fuop_item_dvsn_cd).strip(),
    }

    res = ka._url_fetch(RVSECNCL_API_URL, tr_id, "", params, postFlag=True)

    if res.isOK():
        body = res.getBody()
        out = getattr(body, "output", None)

        if isinstance(out, dict):
            return out
        if isinstance(out, list) and out:
            if isinstance(out[0], dict):
                return out[0]
        if hasattr(body, "__dict__") and isinstance(body.__dict__, dict):
            return dict(body.__dict__)

        return {"ok": True, "raw": str(body)}

    try:
        res.printError(url=RVSECNCL_API_URL)
    except Exception:
        pass

    return {"ok": False, "error": "request_failed"}
