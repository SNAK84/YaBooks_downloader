"""Read-only OPDS 1/2 catalog adapter for operator-configured authorized sources."""
import json
import os
import re
from urllib.parse import urlsplit, urljoin, quote
from defusedxml import ElementTree
from server import engine

MAX_FEED = 2 * 1024 * 1024
MAX_ITEMS = 100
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


def catalogs():
    try:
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
            result[key]={"id":key,"name":name,"url":root,"search_template":template}
        return result
    except (ValueError,TypeError,KeyError,engine.ProviderError):
        raise engine.ProviderError("invalid_catalog_configuration") from None


def fetch_feed(url):
    u = catalog_url(url)
    conn = engine.PinnedHTTPS(u.hostname,timeout=engine.CONNECT_TIMEOUT)
    try:
        conn.request("GET",(u.path or "/")+("?" + u.query if u.query else ""),headers={"Accept":"application/atom+xml, application/opds+json, application/json","Accept-Encoding":"identity","User-Agent":"YaBooks-OPDS/1"})
        if conn.sock is not None:
            conn.sock.settimeout(20)
        with conn.getresponse() as response:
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
    except Exception:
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


def parse_feed(data, base, hosts):
    try:
        if data.lstrip().startswith((b"{",b"[")):
            root=json.loads(data)
            if not isinstance(root,dict):
                raise ValueError()
            pubs=root.get("publications",[])
            if not isinstance(pubs,list):
                raise ValueError()
            items=[]
            for p in pubs[:MAX_ITEMS]:
                m=p.get("metadata",{})
                authors=m.get("author",[])
                if isinstance(authors,(str,dict)):
                    authors=[authors]
                names=[plain(a.get("name") if isinstance(a,dict) else a) for a in authors]
                links=[acquisition(l.get("rel"),l.get("type"),l.get("href"),base,hosts) for l in p.get("links",[])]
                items.append({"title":plain(m.get("title")) or "Без названия","authors":", ".join(filter(None,names))[:500],"description":plain(m.get("description"),1000),"files":[l for l in links if l]})
            return {"protocol":"OPDS 2.0","items":items,"truncated":len(pubs)>MAX_ITEMS}
        root=ElementTree.fromstring(data)
        if root.tag!=ATOM+"feed":
            raise ValueError()
        entries=root.findall(ATOM+"entry")
        items=[]
        for e in entries[:MAX_ITEMS]:
            links=[acquisition(l.get("rel"),l.get("type"),l.get("href"),base,hosts) for l in e.findall(ATOM+"link")]
            names=[plain(a.findtext(ATOM+"name")) for a in e.findall(ATOM+"author")]
            items.append({"title":plain(e.findtext(ATOM+"title")) or "Без названия","authors":", ".join(filter(None,names))[:500],"description":plain(e.findtext(ATOM+"summary"),1000),"files":[l for l in links if l]})
        return {"protocol":"OPDS 1.x","items":items,"truncated":len(entries)>MAX_ITEMS}
    except Exception:
        raise engine.ProviderError("invalid_catalog_feed") from None


def browse(catalog, query, hosts, fetcher=fetch_feed):
    url=catalog["url"]
    if query:
        if not catalog["search_template"]:
            raise engine.ProviderError("catalog_search_not_configured")
        url=catalog["search_template"].replace("{searchTerms}",quote(query,safe=""))
    return parse_feed(fetcher(url),url,hosts)
