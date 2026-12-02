"""클라우드(GitHub Actions)에서 한 번 실행되는 관심종목 알림 점검.

- data/zones.json   : 종목별 매수 범위(노란 블럭). 내 컴퓨터에서 '클라우드 동기화'로 올려요.
- data/state.json   : 알림을 이미 보낸 종목 기록 (실행마다 갱신해서 저장소에 저장)
- 카카오 키·토큰    : GitHub Secrets (KAKAO_REST_KEY / KAKAO_CLIENT_SECRET / KAKAO_REFRESH_TOKEN). 새 갱신 토큰은 data/rt.json 에 보관.
알림은 가격이 범위에 들어왔다는 사실만 알려주는 참고용이에요.
"""
import base64
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

DATA = Path(__file__).parent / "data"
KST = timezone(timedelta(hours=9))
BTC = "BTC-USD"
HDR = {"User-Agent": "Mozilla/5.0"}


def rj(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def wj(p, obj):
    Path(p).parent.mkdir(exist_ok=True)
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def log(m):
    print(f"{datetime.now(KST):%Y-%m-%d %H:%M:%S}  {m}", flush=True)


def stock_open(now):
    return now.weekday() < 5 and (9, 0) <= (now.hour, now.minute) <= (15, 30)


def price(code):
    try:
        if code == BTC:
            r = requests.get("https://api.binance.com/api/v3/ticker/price", params={"symbol": "BTCUSDT"}, timeout=15)
            return float(r.json()["price"])
        r = requests.get("https://polling.finance.naver.com/api/realtime", params={"query": f"SERVICE_ITEM:{code}"}, headers=HDR, timeout=15)
        r.encoding = "euc-kr"
        return float(r.json()["result"]["areas"][0]["datas"][0]["nv"])
    except Exception as e:
        log(f"시세 실패 {code}: {e}")
        return None


def _fernet():
    """갱신 토큰을 저장소 파일에 암호화해서 보관 (저장소가 공개여도 남이 못 읽게). 키는 비밀값(클라이언트 시크릿)에서 만들어요."""
    from cryptography.fernet import Fernet
    seed = (os.environ.get("KAKAO_CLIENT_SECRET", "") + os.environ.get("KAKAO_REST_KEY", "") + "stock-alert").encode()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(seed).digest()))


def load_rt():
    enc = (rj(DATA / "rt.json", {}) or {}).get("enc")
    if not enc:
        return ""
    try:
        return _fernet().decrypt(enc.encode()).decode()
    except Exception:
        return ""


def save_rt(rt):
    wj(DATA / "rt.json", {"enc": _fernet().encrypt(rt.encode()).decode(), "saved": datetime.now(KST).isoformat(timespec="seconds")})


def kakao_token():
    key, secret = os.environ.get("KAKAO_REST_KEY", ""), os.environ.get("KAKAO_CLIENT_SECRET", "")
    rt = load_rt() or os.environ.get("KAKAO_REFRESH_TOKEN", "")
    if not (key and rt):
        log("카카오 설정이 없어요 (Secrets 확인)")
        return None
    data = {"grant_type": "refresh_token", "client_id": key, "refresh_token": rt}
    if secret:
        data["client_secret"] = secret
    j = requests.post("https://kauth.kakao.com/oauth/token", data=data, timeout=20).json()
    if "access_token" not in j:
        log(f"카카오 토큰 갱신 실패: {j.get('error')} {j.get('error_description')}")
        return None
    if j.get("refresh_token"):                                    # 만료가 가까워지면 새 갱신 토큰이 오므로 저장
        save_rt(j["refresh_token"])
    return j["access_token"]


def send(text, tok):
    tpl = {"object_type": "text", "text": text[:1000], "link": {"web_url": "https://github.com", "mobile_web_url": "https://github.com"}}
    r = requests.post("https://kapi.kakao.com/v2/api/talk/memo/default/send", headers={"Authorization": f"Bearer {tok}"},
                      data={"template_object": json.dumps(tpl, ensure_ascii=False)}, timeout=20)
    j = r.json()
    ok = j.get("result_code") == 0
    log("카카오 전송 " + ("성공" if ok else f"실패 {j}"))
    return ok


def fmt(code, v):
    return f"{v:,.2f}달러" if code == BTC else f"{v:,.0f}원"


def main():
    now = datetime.now(KST)
    only = sys.argv[1] if len(sys.argv) > 1 else "auto"           # stock / btc / all
    wl = rj(DATA / "zones.json", {}).get("items", [])
    state = rj(DATA / "state.json", {})
    tok = None
    log(f"점검 시작 ({only}) · 관심종목 {len(wl)}개")
    if only == "check":                                            # 손으로 실행했을 때: 카카오 토큰이 클라우드에서 잘 갱신되는지 확인 (메시지는 안 보냄)
        log("카카오 토큰 점검: " + ("성공" if kakao_token() else "실패"))
    for it in wl:
        code, name, zones = it["code"], it["name"], it.get("zones", [])
        if not zones:
            continue
        if code != BTC and not stock_open(now):                    # 주식은 장이 열렸을 때만, 비트코인은 항상
            continue
        px = price(code)
        if px is None:
            continue
        hit = next((z for z in zones if z["lo"] <= px <= z["hi"]), None)
        st = state.setdefault(code, {"inside": False})
        zs_txt = ", ".join("{:,.0f}~{:,.0f}".format(z["lo"], z["hi"]) for z in zones)
        log(f"{name}: {fmt(code, px)} | 범위 {zs_txt} | {'안' if hit else '밖'}")
        if hit and not st["inside"]:
            tok = tok or kakao_token()
            msg = (f"[관심종목 알림] {name}\n현재가 {fmt(code, px)}이(가) 설정한 매수 범위(노란 블럭) 안으로 들어왔어요.\n"
                   f"범위: {fmt(code, hit['lo'])} ~ {fmt(code, hit['hi'])} ({hit['name']})\n"
                   f"※ 가격이 범위에 들어왔다는 알림이에요. 매매 판단은 직접 하세요.")
            if tok and send(msg, tok):
                st["inside"] = True
                st["last_alert"] = now.isoformat(timespec="seconds")
        elif not hit and st["inside"]:
            if all(px < z["lo"] * 0.99 or px > z["hi"] * 1.01 for z in zones):      # 1% 이상 벗어나야 다시 알림 준비
                st["inside"] = False
    wj(DATA / "state.json", state)
    wj(DATA / "heartbeat.json", {"time": now.isoformat(timespec="seconds"), "mode": only})


if __name__ == "__main__":
    main()
