"""Official device authorization for an operator-owned OAuth client."""
import hashlib
import hmac
import json
import os
import re
import threading
import time
import httpx
from server import yandex

BASE="https://oauth.yandex.ru"


def credentials():
    client=os.environ.get("YABOOKS_OAUTH_CLIENT_ID","").strip()
    secret=os.environ.get("YABOOKS_OAUTH_CLIENT_SECRET","").strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",client) or len(secret)>256 or any(ord(c)<33 or ord(c)>126 for c in secret):
        raise yandex.AdapterError("oauth_not_configured")
    return client,secret


def available():
    try:
        credentials()
        return yandex.enabled()
    except yandex.AdapterError:
        return False


def post(endpoint,data):
    if endpoint not in ("/device/code","/token"):
        raise ValueError("Invalid OAuth endpoint")
    try:
        with httpx.Client(timeout=httpx.Timeout(12,connect=5),follow_redirects=False,trust_env=False) as client:
            with client.stream("POST",BASE+endpoint,data=data,headers={"Accept":"application/json","Accept-Encoding":"identity"}) as response:
                raw=bytearray()
                for chunk in response.iter_bytes(4096):
                    raw.extend(chunk)
                    if len(raw)>16384:
                        raise yandex.AdapterError("oauth_invalid_response")
                value=json.loads(raw)
                if not isinstance(value,dict):
                    raise yandex.AdapterError("oauth_invalid_response")
                if response.status_code==200:
                    return value
                if response.status_code in (400,401,403) and isinstance(value.get("error"),str):
                    return {"error":value["error"]}
                if response.status_code==429:
                    return {"error":"slow_down"}
                raise yandex.AdapterError("oauth_network")
    except (httpx.HTTPError,ValueError,UnicodeError):
        raise yandex.AdapterError("oauth_network") from None


def error_code(value):
    return {"invalid_client":"oauth_client_rejected","unauthorized_client":"oauth_client_rejected",
            "invalid_grant":"oauth_expired","expired_token":"oauth_expired",
            "access_denied":"oauth_denied","invalid_scope":"oauth_scope","slow_down":"oauth_rate_limit"}.get(value,"oauth_rejected") if isinstance(value,str) else "oauth_invalid_response"


class DeviceFlow:
    """One bounded in-memory attempt, bound to the local admin session."""
    def __init__(self):
        self.lock=threading.RLock()
        self.pending=None
        self.last_start=-1e9

    @staticmethod
    def owner(session):
        return hashlib.sha256((session or "").encode()).digest()

    def cancel(self,session=None):
        with self.lock:
            if session is None or self.pending and hmac.compare_digest(self.pending["owner"],self.owner(session)):
                self.pending=None

    def start(self,session):
        if not available():
            raise yandex.AdapterError("oauth_not_configured")
        with self.lock:
            now=time.monotonic()
            if now-self.last_start<5:
                raise yandex.AdapterError("oauth_rate_limit")
            self.last_start=now
            self.pending=None
            client,_=credentials()
            d=post("/device/code",{"client_id":client})
            if "error" in d:
                raise yandex.AdapterError(error_code(d["error"]))
            device,user=d.get("device_code"),d.get("user_code")
            expires,interval=d.get("expires_in"),d.get("interval",5)
            if (not yandex.valid_token(device) or not isinstance(user,str) or not re.fullmatch(r"[a-zA-Z0-9 -]{1,32}",user)
                    or type(expires) is not int or not 1<=expires<=600 or type(interval) is not int or not 1<=interval<=120
                    or d.get("verification_url")!="https://oauth.yandex.ru/device"):
                raise yandex.AdapterError("oauth_invalid_response")
            now=time.monotonic()
            interval=max(5,interval)
            self.pending={"owner":self.owner(session),"device":device,"client":client,
                          "expires":now+expires,"next":now+interval,"interval":interval}
            return {"user_code":user,"verification_url":"https://oauth.yandex.ru/device","expires_in":expires,"interval":interval}

    def poll(self,session):
        with self.lock:
            p=self.pending
            if not p or not hmac.compare_digest(p["owner"],self.owner(session)):
                raise yandex.AdapterError("oauth_no_attempt")
            now=time.monotonic()
            if now>=p["expires"]:
                self.pending=None
                raise yandex.AdapterError("oauth_expired")
            if now<p["next"]:
                return {"status":"pending","interval":max(1,int(p["next"]-now)+1)}
            client,secret=credentials()
            if not yandex.enabled() or client!=p["client"]:
                self.pending=None
                raise yandex.AdapterError("oauth_not_configured")
            p["next"]=now+p["interval"]
            data={"grant_type":"device_code","code":p["device"],"client_id":client}
            if secret:
                data["client_secret"]=secret
            d=post("/token",data)
            if time.monotonic()>=p["expires"]:
                self.pending=None
                raise yandex.AdapterError("oauth_expired")
            err=d.get("error")
            if err=="authorization_pending" or err=="slow_down":
                if err=="slow_down":
                    p["interval"]=min(120,p["interval"]+5)
                p["next"]=time.monotonic()+p["interval"]
                return {"status":"pending","interval":p["interval"]}
            self.pending=None
            if err:
                raise yandex.AdapterError(error_code(err))
            token=d.get("access_token")
            if not yandex.valid_token(token) or str(d.get("token_type","")).lower()!="bearer":
                raise yandex.AdapterError("oauth_invalid_response")
            yandex.save_token(token)
            return {"status":"completed"}
