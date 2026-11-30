"""Read-only OPDS 1/2 catalog adapter for operator-configured authorized sources."""
import json
import base64
import hashlib
import hmac
import secrets
import os
import re
import sqlite3
import logging
import time
import socket
import ssl
import http.client
from contextlib import closing
from urllib.parse import urlsplit, urljoin, quote
from defusedxml import ElementTree
from server import engine

MAX_FEED = 2 * 1024 * 1024
MAX_ITEMS = 100
LOG = logging.getLogger(__name__)
CATALOG_CONNECT_TIMEOUT = 20
CATALOG_READ_TIMEOUT = 45
TRANSIENT_ERRORS = frozenset({'connect_timeout','connection_failed','dns_failed','catalog_response_timeout','catalog_read_timeout','catalog_network_error','catalog_http_502','catalog_http_503','catalog_http_504'})
_NAV_KEY = secrets.token_bytes(32)
ATOM = "{http://www.w3.org/2005/Atom}"
TYPES = {"application/epub+zip": "epub", "application/vnd.comicbook+zip": "cbz", "application/x-cbz": "cbz"}


def catalog_url(value):
    try:
        u = urlsplit(value)
        if (len(value)>4096 or u.scheme!="https" or not u.hostname or u.username or u.password
                or u.fragment or u.port not in (None,443) or not value.isascii()
                or any(ord(c)<=32 or ord(c)==127 for c in value) or chr(92) in value):
            raise ValueError()
        return u
    except ValueError:
        raise engine.ProviderError("invalid_catalog_url") from None


def catalogs(raw=None):
    try:
        if raw is None:
            raw = json.loads(os.environ.get("YABOOKS_OPDS_CATALOGS", "[]"))
        if not isinstance(raw,list) or len(raw)>20:
            raise ValueError()
        result = {}
        for item in raw:
            key, name, root = item["id"], item["name"], item["url"]
            template = item.get("search_template", "")
            if not all(isinstance(v,str) for v in (key,name,root,template)) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}",key) or key in result or not 1<=len(name)<=100:
                raise ValueError()
            host = catalog_url(root).hostname
            if template:
                if template.count("{searchTerms}")!=1 or catalog_url(template.replace("{searchTerms}","test")).hostname!=host:
                    raise ValueError()
            config={"id":key,"name":name,"url":root,"search_template":template}
            mode=item.get("auth_type","none")
            if mode not in ("none","basic","bearer","api_key"):
                raise ValueError()
            if mode!="none":
                user=item.get("auth_user","") if mode=="basic" else ""
                secret=item.get("auth_secret","")
                if not isinstance(user,str) or not isinstance(secret,str) or not 1<=len(secret)<=2048:
                    raise ValueError()
                if mode=="basic":
                    if not 1<=len(user)<=256 or ":" in user or any(ord(c)<32 or ord(c)==127 for c in user+secret):
                        raise ValueError()
                elif not re.fullmatch(r"[!-~]{1,2048}",secret):
                    raise ValueError()
                config.update(auth_type=mode,auth_user=user,auth_secret=secret)
            result[key]=config
        return result
    except (ValueError,TypeError,KeyError,engine.ProviderError):
        raise engine.ProviderError("invalid_catalog_configuration") from None


def seed_catalogs(db):
    if db.execute("SELECT 1 FROM metadata WHERE key='opds_catalogs'").fetchone():
        return
    try:
        initial = list(catalogs().values())
    except engine.ProviderError:
        # Invalid bootstrap configuration is recoverable through settings.
        initial = []
    db.execute("INSERT INTO metadata VALUES (?,?)", ("opds_catalogs", json.dumps(initial, ensure_ascii=False)))


def saved_catalogs(path):
    with closing(sqlite3.connect(path, timeout=5)) as db:
        row = db.execute("SELECT value FROM metadata WHERE key='opds_catalogs'").fetchone()
    return catalogs(json.loads(row[0])) if row else catalogs()


def public_catalog(catalog):
    result={k:v for k,v in catalog.items() if k!="auth_secret"}
    if catalog.get("auth_type","none")!="none":
        result["auth_configured"]=bool(catalog.get("auth_secret"))
    return result


def authenticated(catalog):
    return catalog.get("auth_type","none")!="none"


def auth_headers(catalog,url):
    if not authenticated(catalog):
        return {}
    if catalog_url(url).hostname!=catalog_url(catalog["url"]).hostname:
        raise engine.ProviderError("catalog_auth_origin")
    mode=catalog["auth_type"]
    secret=catalog["auth_secret"]
    if mode=="basic":
        value=base64.b64encode((catalog["auth_user"]+":"+secret).encode("utf-8")).decode("ascii")
        return {"Authorization":"Basic "+value}
    if mode=="bearer":
        return {"Authorization":"Bearer "+secret}
    return {"X-API-Key":secret}


def save_catalogs(path, raw):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT value FROM metadata WHERE key='opds_catalogs'").fetchone()
        old=catalogs(json.loads(row[0])) if row else {}
        merged=[]
        for item in raw:
            item=dict(item)
            previous=old.get(item.get("id"),{})
            mode=item.get("auth_type","none")
            if mode!="none" and not item.get("auth_secret"):
                if (previous.get("auth_type")!=mode or
                    previous.get("auth_user","")!=(item.get("auth_user","") if mode=="basic" else "") or
                    catalog_url(previous.get("url","")).hostname!=catalog_url(item["url"]).hostname):
                    raise engine.ProviderError("invalid_catalog_configuration")
                item["auth_secret"]=previous.get("auth_secret","")
            merged.append(item)
        validated=list(catalogs(merged).values())
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", ("opds_catalogs", json.dumps(validated,ensure_ascii=False)))
    return [public_catalog(c) for c in validated]


def fetch_feed(url,headers=None):
    host = catalog_url(url).hostname
    for attempt in range(2):
        try:
            return fetch_feed_once(url,headers) if headers else fetch_feed_once(url)
        except engine.ProviderError as exc:
            LOG.warning("OPDS host=%s attempt=%s code=%s", host, attempt+1, str(exc))
            if attempt or str(exc) not in TRANSIENT_ERRORS:
                raise
            time.sleep(2)


def fetch_feed_once(url,auth=None):
    u = catalog_url(url)
    conn = engine.PinnedHTTPS(u.hostname,timeout=CATALOG_CONNECT_TIMEOUT)
    stage = "connect"
    try:
        conn.request("GET",(u.path or "/")+("?" + u.query if u.query else ""),headers={"Accept":"application/atom+xml, application/opds+json, application/json, application/opensearchdescription+xml","Accept-Encoding":"identity","User-Agent":"YaBooks-OPDS/1",**(auth or {})})
        stage = 'response'
        if conn.sock is not None:
            conn.sock.settimeout(CATALOG_READ_TIMEOUT)
        with conn.getresponse() as response:
            stage = 'read'
            if response.status!=200:
                raise engine.ProviderError("catalog_http_"+str(response.status))
            if response.getheader("Content-Encoding","identity").lower()!="identity":
                raise engine.ProviderError("catalog_encoding")
            data=response.read(MAX_FEED+1)
            if len(data)>MAX_FEED:
                raise engine.ProviderError("catalog_size_limit")
            return data
    except engine.ProviderError:
        raise
    except TimeoutError:
        raise engine.ProviderError("connect_timeout" if stage=="connect" else "catalog_"+stage+"_timeout") from None
    except ssl.SSLError:
        raise engine.ProviderError("tls_failed") from None
    except socket.gaierror:
        raise engine.ProviderError("dns_failed") from None
    except http.client.HTTPException:
        raise engine.ProviderError("http_protocol_error") from None
    except OSError:
        raise engine.ProviderError("catalog_network_error") from None
    finally:
        conn.close()


def plain(value, limit=300):
    return value.strip()[:limit] if isinstance(value,str) else ""


def acquisition(rel, media, href, base, hosts):
    if isinstance(rel,str):
        rel=rel.split()
    if not isinstance(rel,list) or not any(x in ("http://opds-spec.org/acquisition","http://opds-spec.org/acquisition/open-access") for x in rel):
        return None
    if not isinstance(media,str) or not isinstance(href,str):
        return None
    fmt=TYPES.get(media.split(";")[0].strip().lower())
    if not fmt:
        return None
    try:
        url=urljoin(base,href)
        engine.check_reference(url,hosts)
        if len(url)>2048:
            return None
        return {"format":fmt,"url":url}
    except (ValueError,engine.ProviderError):
        return None


def navigation(rel, media, href, base, title=None):
    if isinstance(rel,str):
        rel=rel.split()
    if not isinstance(rel,list) or not isinstance(media,str) or not isinstance(href,str):
        return None
    kind=media.split(";")[0].strip().lower()
    if kind not in ("application/atom+xml","application/opds+json"):
        return None
    if any(isinstance(x,str) and x.startswith("http://opds-spec.org/acquisition") for x in rel):
        return None
    try:
        url=urljoin(base,href)
        if catalog_url(url).hostname!=catalog_url(base).hostname:
            return None
        result = {"url":url,"rel":"next" if "next" in rel else "previous" if "previous" in rel or "prev" in rel else "section"}
        if plain(title):
            result["label"] = plain(title, 100)
        elif any(isinstance(x,str) and (x=="author" or x.endswith("/author")) for x in rel):
            result["label"] = "Автор"
        elif any(isinstance(x,str) and (x=="series" or x.endswith("/series")) for x in rel):
            result["label"] = "Серия"
        return result
    except (ValueError,engine.ProviderError):
        return None


def parse_feed(data, base, hosts):
    try:
        if data.lstrip().startswith((b"{",b"[")):
            root=json.loads(data)
            if not isinstance(root,dict):
                raise ValueError()
            pubs=root.get("publications",[])
            nav=root.get("navigation",[])
            if not isinstance(pubs,list) or not isinstance(nav,list):
                raise ValueError()
            items=[]
            for p in pubs[:MAX_ITEMS]:
                m=p.get("metadata",{})
                authors=m.get("author",[])
                if isinstance(authors,(str,dict)):
                    authors=[authors]
                names=[plain(a.get("name") if isinstance(a,dict) else a) for a in authors]
                links=[acquisition(l.get("rel"),l.get("type"),l.get("href"),base,hosts) for l in p.get("links",[])]
                items.append({"title":plain(m.get("title")) or "Без названия","authors":", ".join(filter(None,names))[:500],"description":plain(m.get("description"),1000),"files":[l for l in links if l],"navigation":[]})
            for l in nav[:max(0,MAX_ITEMS-len(items))]:
                n=navigation(l.get("rel",[]),l.get("type","application/opds+json"),l.get("href"),base)
                if n:
                    items.append({"title":plain(l.get("title")) or "Раздел","authors":"","description":"","files":[],"navigation":[n]})
            pages=[navigation(l.get("rel"),l.get("type","application/opds+json"),l.get("href"),base) for l in root.get("links",[])]
            return {"protocol":"OPDS 2.0","items":items,"pages":[n for n in pages if n and n["rel"]!="section"],"truncated":len(pubs)+len(nav)>MAX_ITEMS}
        root=ElementTree.fromstring(data)
        if root.tag!=ATOM+"feed":
            raise ValueError()
        entries=root.findall(ATOM+"entry")
        items=[]
        for e in entries[:MAX_ITEMS]:
            links=[acquisition(l.get("rel"),l.get("type"),l.get("href"),base,hosts) for l in e.findall(ATOM+"link")]
            nav=[navigation(l.get("rel",""),l.get("type",""),l.get("href"),base,l.get("title")) for l in e.findall(ATOM+"link")]
            names=[plain(a.findtext(ATOM+"name")) for a in e.findall(ATOM+"author")]
            items.append({"title":plain(e.findtext(ATOM+"title")) or "Без названия","authors":", ".join(filter(None,names))[:500],"description":plain(e.findtext(ATOM+"summary"),1000),"files":[l for l in links if l],"navigation":[n for n in nav if n]})
        pages=[navigation(l.get("rel",""),l.get("type","application/atom+xml"),l.get("href"),base) for l in root.findall(ATOM+"link")]
        return {"protocol":"OPDS 1.x","items":items,"pages":[n for n in pages if n and n["rel"]!="section"],"truncated":len(entries)>MAX_ITEMS}
    except Exception:
        raise engine.ProviderError("invalid_catalog_feed") from None


def make_token(catalog_id, url):
    payload=json.dumps([catalog_id,url],separators=(",",":")).encode()
    sig=hmac.new(_NAV_KEY,payload,hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig+payload).decode()


def read_token(catalog, token):
    try:
        raw=base64.b64decode(token,altchars=b"-_",validate=True)
        sig,payload=raw[:32],raw[32:]
        if not hmac.compare_digest(sig,hmac.new(_NAV_KEY,payload,hashlib.sha256).digest()):
            raise ValueError()
        key,url=json.loads(payload)
        if key!=catalog["id"] or catalog_url(url).hostname!=catalog_url(catalog["url"]).hostname:
            raise ValueError()
        return url
    except (ValueError,TypeError,engine.ProviderError):
        raise engine.ProviderError("invalid_navigation_token") from None


def search_target(href,base,query):
    """Expand only the supported search variable and optional OPDS variables."""
    if not isinstance(href,str) or len(href)>4096:
        return None
    if href.count("{searchTerms}")+href.count("{searchTerms?}")!=1:
        return None
    href=href.replace("{searchTerms}",quote(query,safe="")).replace("{searchTerms?}",quote(query,safe=""))
    href=re.sub(r"\{(?:count|startIndex|startPage|language|inputEncoding|outputEncoding)\?\}","",href)
    if "{" in href or "}" in href:
        return None
    try:
        url=urljoin(base,href)
        if catalog_url(url).hostname==catalog_url(base).hostname:
            return url
    except (ValueError,engine.ProviderError):
        pass
    return None


def search_links(data):
    try:
        if data.lstrip().startswith(b"{"):
            root=json.loads(data)
            links=root.get("links",[])
            return [(l.get("href"),l.get("type","")) for l in links if isinstance(l,dict)
                    and ("search" in (l["rel"].split() if isinstance(l.get("rel"),str) else l.get("rel") or []))]
        root=ElementTree.fromstring(data)
        if root.tag!=ATOM+"feed":
            raise ValueError()
        return [(l.get("href"),l.get("type","")) for l in root.findall(ATOM+"link")
                if "search" in l.get("rel","").split()]
    except Exception:
        raise engine.ProviderError("invalid_catalog_feed") from None


def discover_search(catalog,query,fetcher):
    base=catalog["url"]
    links=search_links(fetcher(base))
    supported=("application/atom+xml","application/opds+json","application/json")
    descriptions=[]
    for href,media in links[:20]:
        kind=media.split(";")[0].strip().lower() if isinstance(media,str) else ""
        if kind in supported or not kind:
            target=search_target(href,base,query)
            if target:
                return target
        if kind=="application/opensearchdescription+xml" and isinstance(href,str):
            try:
                url=urljoin(base,href)
                if catalog_url(url).hostname==catalog_url(base).hostname and "{" not in url and "}" not in url:
                    descriptions.append(url)
            except (ValueError,engine.ProviderError):
                continue
    for url in dict.fromkeys(descriptions[:3]):
        try:
            root=ElementTree.fromstring(fetcher(url))
            if root.tag not in ("{http://a9.com/-/spec/opensearch/1.1/}OpenSearchDescription",
                                "{http://a9.com/-/spec/opensearch/1.0/}OpenSearchDescription"):
                continue
            namespace=root.tag.split("}")[0]+"}"
            for item in root.findall(namespace+"Url")[:20]:
                if item.get("type","").split(";")[0].strip().lower() not in supported:
                    continue
                target=search_target(item.get("template"),url,query)
                if target:
                    return target
        except (ElementTree.ParseError,ValueError):
            continue
    raise engine.ProviderError("catalog_search_not_configured")


def browse(catalog, query, hosts, fetcher=fetch_feed, token=None):
    if authenticated(catalog):
        original_fetcher=fetcher
        def fetcher(url):
            return original_fetcher(url,auth_headers(catalog,url))
    url=catalog["url"]
    if token:
        if query:
            raise engine.ProviderError("invalid_navigation_token")
        url=read_token(catalog,token)
    elif query:
        if catalog["search_template"]:
            url=catalog["search_template"].replace("{searchTerms}",quote(query,safe=""))
        else:
            url=discover_search(catalog,query,fetcher)
    result=parse_feed(fetcher(url),url,hosts)
    if authenticated(catalog):
        # Credentials and authenticated acquisition remain on the configured origin.
        for item in result["items"]:
            item["files"]=[f for f in item["files"] if catalog_url(f["url"]).hostname==catalog_url(catalog["url"]).hostname]
            for f in item["files"]:
                f["catalog_id"]=catalog["id"]
    for n in result["pages"]+[n for item in result["items"] for n in item["navigation"]]:
        n["token"]=make_token(catalog["id"],n.pop("url"))
    return result


def check_connection(catalog,hosts):
    def fetch(url):
        return fetch_feed(url,auth_headers(catalog,url))
    raw=fetch(catalog["url"])
    result=parse_feed(raw,catalog["url"],hosts)
    search="manual" if catalog["search_template"] else "unavailable"
    if search!="manual":
        try:
            discover_search(catalog,"test",lambda url:raw if url==catalog["url"] else fetch(url))
            search="auto"
        except engine.ProviderError as exc:
            if str(exc)!="catalog_search_not_configured":
                raise
    return {"protocol":result["protocol"],"items":len(result["items"]),
            "search_mode":search,"authenticated":authenticated(catalog),
            "download_host_allowed":catalog_url(catalog["url"]).hostname in hosts}
