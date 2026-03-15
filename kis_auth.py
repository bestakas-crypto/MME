# src/kis_auth.py
# -*- coding: utf-8 -*-
# KIS 인증/공통 호출 유틸
# - 기존: ~/KIS/config/kis_devlp.yaml 로드
# - 변경: config/config.py(load_settings) + config/secrets.<env>.env 로드 (TRADING_ENV=paper|live)

import copy
import json
import os
import time
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

import requests
import yaml  # token 저장/로드에 사용 (PyYAML)
from Crypto.Cipher import AES  # noqa: F401 (기존 호환)
from Crypto.Util.Padding import unpad  # noqa: F401 (기존 호환)

# ------------------------------------------------------------
# ENV/CONFIG LOADING (HARDCODED FOR MME)
# ------------------------------------------------------------

def _split_account(acct: str):
    acct = (acct or "").strip()
    if not acct:
        return "", ""
    if "-" in acct:
        a, b = acct.split("-", 1)
        return a.strip(), b.strip()
    if len(acct) >= 10 and acct[-2:].isdigit():
        return acct[:-2], acct[-2:]
    return acct, ""


# ★ 여기만 본인 계정/키로 채워서 사용 ★
#  - env나 config.config는 사용하지 않고, MME 전용으로 고정
_HARDCODE_TRADING_ENV = "paper"  # "paper" or "live"
_HARDCODE_KIS_API_KEY = "PS9EnICiZ3U3E1bAz3M7hMFoAnoFZLzz5KYc"
_HARDCODE_KIS_API_SECRET = (
    "MVhMQE/+IpJhBN7+gGmE7O1gOgmqd8nMjtBYBFPh/0pTbk4+EAy4OaFcvW4R04D0wCi7Pl/eZDwcVn1Mlepf5UBKYgcGZ5H3oiBmAdKPVoTwZkQf7tFIVCmxqX8DhT+KIh1i1o0IgYI63WLxMU6QiIN6GUZ8nscWK7iGPLRS8f/iKO4Y9Bo="
)
_HARDCODE_KIS_ACCOUNT = "60038900-03"  # CANO-ACNT_PRDT_CD

# trading env
_env_name = _HARDCODE_TRADING_ENV.lower().strip()

# 계좌 분리
_cano, _acnt_prdt_cd = _split_account(_HARDCODE_KIS_ACCOUNT)
_my_prod = _acnt_prdt_cd or "03"
if _my_prod.isdigit() and len(_my_prod) == 1:
    _my_prod = _my_prod.zfill(2)

# HTS ID (있으면 넣고, 없으면 빈값)
_my_htsid = os.getenv("KIS_HTS_ID") or os.getenv("KIS_VIRTUAL_HTS_ID") or ""

# User-Agent
_my_agent = os.getenv("KIS_USER_AGENT") or os.getenv("USER_AGENT") or "kofuture/1.0"

# REST base URL (기본값)
_prod_url = os.getenv("KIS_PROD_URL", "https://openapi.koreainvestment.com:9443")
_paper_url = os.getenv(
    "KIS_PAPER_URL", "https://openapivts.koreainvestment.com:29443"
)

# WS base URL (기본값)
_ops_url = os.getenv("KIS_WS_URL_PROD", "ws://ops.koreainvestment.com:21000")
_vops_url = os.getenv("KIS_WS_URL_PAPER", "ws://ops.koreainvestment.com:31000")

# 토큰 파일 저장 폴더 (기본: ~/KIS/config)
config_root = os.getenv("KIS_TOKEN_DIR") or os.path.join(
    os.path.expanduser("~"), "KIS", "config"
)
os.makedirs(config_root, exist_ok=True)

# env별 토큰 캐시 파일 분리
token_tmp = os.path.join(
    config_root, f"KIS_{_env_name}_{datetime.today().strftime('%Y%m%d')}"
)
if not os.path.exists(token_tmp):
    open(token_tmp, "a", encoding="utf-8").close()

# 최종 설정 딕셔너리
_cfg: Dict[str, Any] = {
    "my_agent": _my_agent,
    "my_htsid": _my_htsid,
    "my_prod": _my_prod,
    # 계좌(CANO)
    "my_acct_stock": _cano,
    "my_acct_future": _cano,
    "my_paper_stock": _cano,
    "my_paper_future": _cano,
    # 키/시크릿 (paper/live 모두 동일 키 사용)
    "my_app": _HARDCODE_KIS_API_KEY,
    "my_sec": _HARDCODE_KIS_API_SECRET,
    "paper_app": _HARDCODE_KIS_API_KEY,
    "paper_sec": _HARDCODE_KIS_API_SECRET,
    # REST URL
    "prod": _prod_url,
    "vps": _paper_url,
    # WS URL
    "ops": _ops_url,
    "vops": _vops_url,
}

# 키 체크
if (
    not _cfg["paper_app"]
    or not _cfg["paper_sec"]
    or not _cfg["my_app"]
    or not _cfg["my_sec"]
):
    raise RuntimeError(
        "KIS API 키/시크릿이 비어있습니다. kis_auth._HARDCODE_* 값을 확인하세요."
    )


# ------------------------------------------------------------
# Runtime state
# ------------------------------------------------------------
_TRENV = tuple()
_last_auth_time = datetime.now()
_autoReAuth = False
_DEBUG = False
_isPaper = False
_smartSleep = 0.1

# kis_domfut_order.py 호환용(있으면 쓰고, 없어도 무방)
access_token: str = ""
appkey: str = ""
appsecret: str = ""

_base_headers = {
    "Content-Type": "application/json",
    "Accept": "text/plain",
    "charset": "UTF-8",
    "User-Agent": _cfg["my_agent"],
}


def save_token(my_token: str, my_expired: str) -> None:
    valid_date = datetime.strptime(my_expired, "%Y-%m-%d %H:%M:%S")
    with open(token_tmp, "w", encoding="utf-8") as f:
        f.write(f"token: {my_token}\n")
        f.write(f"valid-date: {valid_date}\n")


def read_token() -> Optional[str]:
    try:
        with open(token_tmp, encoding="UTF-8") as f:
            tkg_tmp = yaml.load(f, Loader=yaml.FullLoader)

        if not tkg_tmp:
            return None

        exp_dt = datetime.strftime(tkg_tmp["valid-date"], "%Y-%m-%d %H:%M:%S")
        now_dt = datetime.today().strftime("%Y-%m-%d %H:%M:%S")

        if exp_dt > now_dt:
            return tkg_tmp["token"]
        return None
    except Exception:
        return None


def _getBaseHeader() -> Dict[str, str]:
    if _autoReAuth:
        reAuth()
    return copy.deepcopy(_base_headers)


def _setTRENV(cfg: Dict[str, Any]) -> None:
    nt1 = namedtuple(
        "KISEnv",
        [
            "my_app",
            "my_sec",
            "my_acct",
            "my_prod",
            "my_htsid",
            "my_token",
            "my_url",
            "my_url_ws",
        ],
    )
    d = {
        "my_app": cfg["my_app"],
        "my_sec": cfg["my_sec"],
        "my_acct": cfg["my_acct"],
        "my_prod": cfg["my_prod"],
        "my_htsid": cfg["my_htsid"],
        "my_token": cfg["my_token"],
        "my_url": cfg["my_url"],
        "my_url_ws": cfg["my_url_ws"],
    }

    global _TRENV
    _TRENV = nt1(**d)


def isPaperTrading() -> bool:
    return _isPaper


def changeTREnv(token_key: str, svr: str = "prod", product: str = _cfg["my_prod"]) -> None:
    cfg: Dict[str, Any] = {}

    global _isPaper
    global _smartSleep

    if svr == "prod":
        ak1 = "my_app"
        ak2 = "my_sec"
        _isPaper = False
        _smartSleep = 0.05
    elif svr == "vps":
        ak1 = "paper_app"
        ak2 = "paper_sec"
        _isPaper = True
        _smartSleep = 0.5
    else:
        raise ValueError(f"Unknown svr: {svr}")

    cfg["my_app"] = _cfg[ak1]
    cfg["my_sec"] = _cfg[ak2]

    # product별 계좌 선택 (프로젝트는 CANO 동일하게 둠)
    if svr == "prod" and product == "01":
        cfg["my_acct"] = _cfg["my_acct_stock"]
    elif svr == "prod" and product in ("03", "08"):
        cfg["my_acct"] = _cfg["my_acct_future"]
    elif svr == "prod" and product in ("22", "29"):
        cfg["my_acct"] = _cfg["my_acct_stock"]
    elif svr == "vps" and product == "01":
        cfg["my_acct"] = _cfg["my_paper_stock"]
    elif svr == "vps" and product == "03":
        cfg["my_acct"] = _cfg["my_paper_future"]
    else:
        # 기본
        cfg["my_acct"] = (
            _cfg["my_paper_future"] if svr == "vps" else _cfg["my_acct_future"]
        )

    cfg["my_prod"] = product
    cfg["my_htsid"] = _cfg["my_htsid"]
    cfg["my_url"] = _cfg[svr]
    cfg["my_token"] = token_key
    cfg["my_url_ws"] = _cfg["ops" if svr == "prod" else "vops"]

    _setTRENV(cfg)


def getEnv() -> Dict[str, Any]:
    return _cfg


def getTREnv():
    return _TRENV


def smart_sleep() -> None:
    time.sleep(_smartSleep)


def auth(svr: str = "prod", product: str = _cfg["my_prod"], url: Optional[str] = None) -> None:
    """
    접근 토큰 발급/로드 후 TRENV 세팅.
    실패 시 HTTP 코드/응답 바디 포함하여 RuntimeError 발생(원인 파악용).
    """
    p = {"grant_type": "client_credentials"}

    if svr == "prod":
        ak1, ak2 = "my_app", "my_sec"
    elif svr == "vps":
        ak1, ak2 = "paper_app", "paper_sec"
    else:
        raise ValueError(f"Unknown svr: {svr}")

    p["appkey"] = _cfg[ak1]
    p["appsecret"] = _cfg[ak2]

    saved_token = read_token()

    if saved_token is None:
        url = f"{_cfg[svr]}/oauth2/tokenP"
        try:
            res = requests.post(
                url, data=json.dumps(p), headers=_getBaseHeader(), timeout=10
            )
        except requests.RequestException as e:
            raise RuntimeError(f"[tokenP FAIL] request error: {e}") from e

        if res.status_code != 200:
            try:
                body = res.json()
            except Exception:
                body = res.text
            raise RuntimeError(
                f"[tokenP FAIL] svr={svr} url={url} http={res.status_code} body={body}"
            )

        j = res.json()
        my_token = j.get("access_token")
        if not my_token:
            raise RuntimeError(f"[tokenP FAIL] access_token missing: {j}")

        my_expired = j.get("access_token_token_expired")
        if not my_expired:
            expires_in = j.get("expires_in")
            if expires_in:
                try:
                    exp_dt = datetime.now() + timedelta(seconds=int(expires_in) - 30)
                    my_expired = exp_dt.strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    my_expired = (
                        datetime.now() + timedelta(hours=23, minutes=50)
                    ).strftime("%Y-%m-%d %H:%M:%S")
            else:
                my_expired = (
                    datetime.now() + timedelta(hours=23, minutes=50)
                ).strftime("%Y-%m-%d %H:%M:%S")

        save_token(my_token, my_expired)
    else:
        my_token = saved_token

    changeTREnv(my_token, svr, product)

    # 공통 헤더 세팅
    _base_headers["authorization"] = f"Bearer {my_token}"
    _base_headers["appkey"] = _TRENV.my_app
    _base_headers["appsecret"] = _TRENV.my_sec

    # kis_domfut_order.py 호환용
    global access_token, appkey, appsecret
    access_token = my_token
    appkey = _TRENV.my_app
    appsecret = _TRENV.my_sec

    global _last_auth_time
    _last_auth_time = datetime.now()


def reAuth(svr: str = "prod", product: str = _cfg["my_prod"]) -> None:
    n2 = datetime.now()
    if (n2 - _last_auth_time).seconds >= 86400:
        auth(svr, product)


def set_order_hash_key(h: Dict[str, Any], p: Dict[str, Any]) -> None:
    url = f"{getTREnv().my_url}/uapi/hashkey"
    res = requests.post(url, data=json.dumps(p), headers=h, timeout=10)
    if res.status_code == 200:
        h["hashkey"] = res.json().get("HASH", "")
    else:
        # hashkey 실패는 원인 파악이 중요
        raise RuntimeError(f"[hashkey FAIL] http={res.status_code} body={res.text}")


class APIResp:
    def __init__(self, resp):
        self._rescode = resp.status_code
        self._resp = resp
        self._header = self._setHeader()
        self._body = self._setBody()
        self._err_code = getattr(self._body, "msg_cd", "")
        self._err_message = getattr(self._body, "msg1", "")

    def getResCode(self):
        return self._rescode

    def _setHeader(self):
        fld = dict()
        for x in self._resp.headers.keys():
            if x.islower():
                fld[x] = self._resp.headers.get(x)
        _th_ = namedtuple("header", fld.keys())
        return _th_(**fld)

    def _setBody(self):
        _tb_ = namedtuple("body", self._resp.json().keys())
        return _tb_(**self._resp.json())

    def getHeader(self):
        return self._header

    def getBody(self):
        return self._body

    def getResponse(self):
        return self._resp

    def isOK(self):
        try:
            return self.getBody().rt_cd == "0"
        except Exception:
            return False

    def getErrorCode(self):
        return self._err_code

    def getErrorMessage(self):
        return self._err_message

    def printAll(self):
        print("<Header>")
        for x in self.getHeader()._fields:
            print(f"\t-{x}: {getattr(self.getHeader(), x)}")
        print("<Body>")
        for x in self.getBody()._fields:
            print(f"\t-{x}: {getattr(self.getBody(), x)}")

    def printError(self, url):
        print(
            "-------------------------------\nError in response: ",
            self.getResCode(),
            " url=",
            url,
        )
        print(
            "rt_cd : ",
            getattr(self.getBody(), "rt_cd", None),
            "/ msg_cd : ",
            self.getErrorCode(),
            "/ msg1 : ",
            self.getErrorMessage(),
        )
        print("-------------------------------")


class APIRespError(APIResp):
    def __init__(self, status_code, error_text):
        self.status_code = status_code
        self.error_text = error_text
        self._error_code = str(status_code)
        self._error_message = error_text

    def isOK(self):
        return False

    def getErrorCode(self):
        return self._error_code

    def getErrorMessage(self):
        return self._error_message

    def getBody(self):
        class EmptyBody:
            def __getattr__(self, name):
                return None

        return EmptyBody()

    def getHeader(self):
        class EmptyHeader:
            tr_cont = ""

            def __getattr__(self, name):
                return ""

        return EmptyHeader()

    def printAll(self):
        print("=== ERROR RESPONSE ===")
        print(f"Status Code: {self.status_code}")
        print(f"Error Message: {self.error_text}")
        print("======================")

    def printError(self, url=""):
        print(f"Error Code : {self.status_code} | {self.error_text}")
        if url:
            print(f"URL: {url}")


def _url_fetch(
    api_url,
    ptr_id,
    tr_cont,
    params,
    appendHeaders=None,
    postFlag=False,
    hashFlag=True,
):
    """
    프로젝트 내 주문/조회에서 사용.
    - ptr_id가 T/J/C로 시작하고 모의(vps)이면 자동으로 V로 치환.
    - postFlag True면 POST + hashkey 세팅.
    """
    trenv = getTREnv()
    if not hasattr(trenv, "my_url") or not getattr(trenv, "my_url", ""):
        raise RuntimeError("KIS TRENV 미설정: auth()가 성공했는지 확인하세요.")

    url = f"{trenv.my_url}{api_url}"

    headers = _getBaseHeader()

    tr_id = ptr_id
    if ptr_id and ptr_id[0] in ("T", "J", "C"):
        if isPaperTrading():
            tr_id = "V" + ptr_id[1:]

    headers["tr_id"] = tr_id
    headers["custtype"] = os.getenv("KIS_CUSTTYPE", "P")
    headers["tr_cont"] = tr_cont

    if appendHeaders is not None and len(appendHeaders) > 0:
        for x in appendHeaders.keys():
            headers[x] = appendHeaders.get(x)

    if postFlag:
        if hashFlag:
            set_order_hash_key(headers, params)
        res = requests.post(url, headers=headers, data=json.dumps(params), timeout=10)
    else:
        res = requests.get(url, headers=headers, params=params, timeout=10)

    if res.status_code == 200:
        return APIResp(res)

    # 실패 시 상세 출력
    return APIRespError(res.status_code, res.text)
