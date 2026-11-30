"""Official device authorization for an operator-owned OAuth client."""
import hashlib
import base64
import ipaddress
import hmac
import json
import os
import re
import secrets
from urllib.parse import urlsplit, urlencode, parse_qs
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


# Public OAuth application identifier used by the original CLI. Use only
# where the application owner permits this authorization flow.
LEGACY_CLIENT_ID="4483e97bab6e486a9822973109a14d05"
LEGACY_REDIRECT_HOST="yx"+LEGACY_CLIENT_ID+".oauth.yandex.ru"


def implicit_client():
    value=os.environ.get("YABOOKS_OAUTH_CLIENT_ID","").strip() or LEGACY_CLIENT_ID
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",value):
        raise yandex.AdapterError("oauth_not_configured")
    return value


def implicit_available():
    try:
        implicit_client()
        return yandex.enabled()
    except yandex.AdapterError:
        return False


class ImplicitFlow:
    """User-mediated import of the OAuth result, never browser interception."""
    def __init__(self):
        self.lock=threading.RLock()
        self.pending=None

    def cancel(self,session=None):
        with self.lock:
            if session is None or self.pending and hmac.compare_digest(self.pending["owner"],DeviceFlow.owner(session)):
                self.pending=None

    def start(self,session):
        if not implicit_available():
            raise yandex.AdapterError("oauth_not_configured")
        client=implicit_client()
        state=secrets.token_urlsafe(32)
        params={"response_type":"token","client_id":client,"state":state}
        if client!=LEGACY_CLIENT_ID:
            params["redirect_uri"]="https://oauth.yandex.ru/verification_code"
        with self.lock:
            self.pending={"owner":DeviceFlow.owner(session),"state":state,"expires":time.monotonic()+600,"client":client}
        return {"authorization_url":BASE+"/authorize?"+urlencode(params),"expires_in":600}

    def finish(self,session,result_url):
        with self.lock:
            p=self.pending
            if not p or not hmac.compare_digest(p["owner"],DeviceFlow.owner(session)):
                raise yandex.AdapterError("oauth_no_attempt")
            if time.monotonic()>=p["expires"]:
                self.pending=None
                raise yandex.AdapterError("oauth_expired")
            if not yandex.enabled() or implicit_client()!=p["client"]:
                self.pending=None
                raise yandex.AdapterError("oauth_not_configured")
            try:
                if not isinstance(result_url,str) or not 1<=len(result_url)<=8192 or not result_url.isascii() or any(ord(ch)<=32 or ord(ch)==127 for ch in result_url) or chr(92) in result_url:
                    raise ValueError()
                url=urlsplit(result_url)
                if url.scheme!="https" or url.port not in (None,443) or url.username is not None or url.password is not None:
                    raise ValueError()
                # The original CLI's registered mobile redirect includes a
                # platform selector in the query, while OAuth data is in
                # the fragment. Allow only the observed route and selector.
                legacy=p["client"]==LEGACY_CLIENT_ID and url.hostname==LEGACY_REDIRECT_HOST and (
                    (url.path in ("","/") and not url.query)
                    or (url.path=="/auth/finish" and url.query=="platform=ios")
                )
                verification=url.hostname=="oauth.yandex.ru" and url.path=="/verification_code" and not url.query
                if not (legacy or verification):
                    raise ValueError()
                fields=parse_qs(url.fragment,keep_blank_values=True,strict_parsing=True,max_num_fields=16)
                states=fields.get("state",[])
                if len(states)!=1 or not states[0].isascii() or not hmac.compare_digest(states[0],p["state"]):
                    raise ValueError()
                if "error" in fields:
                    self.pending=None
                    raise yandex.AdapterError("oauth_denied")
                tokens=fields.get("access_token",[])
                if len(tokens)!=1 or not yandex.valid_token(tokens[0]):
                    raise ValueError()
                types=fields.get("token_type",["bearer"])
                if len(types)!=1 or types[0].lower()!="bearer":
                    raise ValueError()
            except (ValueError,TypeError):
                raise yandex.AdapterError("oauth_invalid_response") from None
            yandex.save_token(tokens[0])
            self.pending=None
            return {"status":"completed"}


CALLBACK_PATH="/oauth/yandex/callback"


def callback_config():
    client,secret=credentials()
    # Do not assume the original third-party application permits our redirect.
    if client==LEGACY_CLIENT_ID:
        raise yandex.AdapterError("oauth_callback_not_configured")
    redirect=os.environ.get("YABOOKS_OAUTH_CALLBACK_URL","").strip()
    try:
        if not redirect or len(redirect)>2048 or not redirect.isascii() or any(ord(ch)<=32 or ord(ch)==127 for ch in redirect) or chr(92) in redirect:
            raise ValueError()
        url=urlsplit(redirect)
        if not url.hostname or url.username or url.password or url.path!=CALLBACK_PATH or url.query or url.fragment:
            raise ValueError()
        if url.scheme=="http":
            ip=ipaddress.ip_address(url.hostname)
            if ip.version!=4 or not any(ip in ipaddress.ip_network(net) for net in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","127.0.0.0/8")):
                raise ValueError()
        elif url.scheme!="https":
            raise ValueError()
        if url.port is not None and not 1<=url.port<=65535:
            raise ValueError()
    except ValueError:
        raise yandex.AdapterError("oauth_callback_not_configured") from None
    return client,secret,redirect


def callback_available():
    try:
        callback_config()
        return yandex.enabled()
    except yandex.AdapterError:
        return False


class CallbackFlow:
    """Single-use authorization code flow with S256 PKCE and local session binding."""
    def __init__(self):
        self.lock=threading.RLock()
        self.pending=None

    def cancel(self,session=None):
        with self.lock:
            if session is None or self.pending and hmac.compare_digest(self.pending["owner"],DeviceFlow.owner(session)):
                self.pending=None

    def start(self,session):
        if not yandex.enabled():
            raise yandex.AdapterError("oauth_callback_not_configured")
        client,_,redirect=callback_config()
        state=secrets.token_urlsafe(32)
        verifier=secrets.token_urlsafe(48)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        params={"response_type":"code","client_id":client,"redirect_uri":redirect,"state":state,
                "code_challenge":challenge,"code_challenge_method":"S256"}
        with self.lock:
            self.pending={"owner":DeviceFlow.owner(session),"state":state,"verifier":verifier,
                          "expires":time.monotonic()+600,"client":client,"redirect":redirect}
        return {"authorization_url":BASE+"/authorize?"+urlencode(params),"expires_in":600}

    def finish(self,session,data):
        with self.lock:
            p=self.pending
            if not p or not hmac.compare_digest(p["owner"],DeviceFlow.owner(session)):
                raise yandex.AdapterError("oauth_no_attempt")
            if time.monotonic()>=p["expires"]:
                self.pending=None
                raise yandex.AdapterError("oauth_expired")
            client,secret,redirect=callback_config()
            if not yandex.enabled() or (client,redirect)!=(p["client"],p["redirect"]):
                self.pending=None
                raise yandex.AdapterError("oauth_callback_not_configured")
            if not isinstance(data,dict) or set(data) not in ({"state","code"},{"state","error"}):
                raise yandex.AdapterError("oauth_invalid_response")
            state=data.get("state")
            if not isinstance(state,str) or not state.isascii() or not hmac.compare_digest(state,p["state"]):
                raise yandex.AdapterError("oauth_invalid_response")
            # Consume only after session and state match; never exchange twice.
            self.pending=None
            if "error" in data:
                raise yandex.AdapterError("oauth_denied")
            code=data.get("code")
            if not yandex.valid_token(code):
                raise yandex.AdapterError("oauth_invalid_response")
            params={"grant_type":"authorization_code","code":code,"client_id":client,"code_verifier":p["verifier"]}
            if secret:
                params["client_secret"]=secret
            d=post("/token",params)
            if "error" in d:
                raise yandex.AdapterError(error_code(d["error"]))
            token=d.get("access_token")
            if not yandex.valid_token(token) or str(d.get("token_type","")).lower()!="bearer":
                raise yandex.AdapterError("oauth_invalid_response")
            yandex.save_token(token)
            return {"status":"completed"}
