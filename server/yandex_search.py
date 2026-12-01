"""Experimental anonymous catalogue metadata search.

Search document from stepan163s/yandex-book-api (MIT), client.py blob
65c06c453ca92bc36ff4f1dbba4ca449d588ad47; see LICENSE-yandex-book-api.txt.
No service credentials, private-account operations, redirects or retry on denial.
"""
import json
import re
import threading
from urllib.parse import urlsplit
import httpx
from server import metadata, yandex

URL = "https://api-gateway.bookmate.yandex.net/graphql"
MAX_RESPONSE = 2 * 1024 * 1024
LOCK = threading.BoundedSemaphore(2)
QUERY = """
query Search($query: SearchParamsInput!) {
    search(query: $query) {
        page {
            __typename
            ...searchSnippetAudioBookFragment
            ...searchSnippetTextBookFragment
            ...searchSnippetComicBookFragment
            ...searchSnippetTextSerialFragment
            ...bookshelfFragment
            ...personFragment
            ...publisherFragment
            ...seriesFragment
            ...topicFragment
            ...userFragment
        }
        cursor
        rankedFilter { filterType }
        misspell { correctedText correctionType }
    }
}
fragment coverFragment on Cover { url ratio backgroundColorHex }
fragment personFragment on Person { avatar { __typename ...coverFragment } name uuid worksCount roles }
fragment bookFragment on Book { annotation name cover { __typename ...coverFragment } uuid authors { __typename ...personFragment } ageRestriction editorAnnotation }
fragment publisherFragment on Publisher { avatar { __typename ...coverFragment } name uuid worksCount }
fragment publisherBookFragment on Book { publisher { __typename ...publisherFragment } }
fragment translatorsBookFragment on Book { translators { __typename ...personFragment } }
fragment topicsBookFragment on Book { topics { name totalBook uuid } }
fragment subscriptionLevelsFragment on Book { subscriptionLevels }
fragment snippetBookFragment on Book { __typename ...bookFragment ...publisherBookFragment ...translatorsBookFragment ...topicsBookFragment ...subscriptionLevelsFragment }
fragment bookTagFragment on Tag { name value }
fragment narratorsAudioBookFragment on AudioBook { narrators { __typename ...personFragment } }
fragment progressFragment on Progress { finished inLibrary progress isPublic }
fragment progressAudioBookFragment on AudioBook { progress { __typename ...progressFragment } }
fragment listenersCountAudioBookFragment on AudioBook { listenersCount }
fragment searchSnippetAudioBookFragment on AudioBook { __typename book { __typename ...snippetBookFragment tags { __typename ...bookTagFragment } } ...narratorsAudioBookFragment ...progressAudioBookFragment ...listenersCountAudioBookFragment }
fragment progressTextBookFragment on TextBook { progress { __typename ...progressFragment } }
fragment readersCountTextBookFragment on TextBook { readersCount }
fragment searchSnippetTextBookFragment on TextBook { __typename book { __typename ...snippetBookFragment tags { __typename ...bookTagFragment } } ...progressTextBookFragment ...readersCountTextBookFragment }
fragment progressComicBookFragment on ComicBook { progress { __typename ...progressFragment } }
fragment readersCountComicBookFragment on ComicBook { readersCount }
fragment searchSnippetComicBookFragment on ComicBook { __typename book { __typename ...snippetBookFragment tags { __typename ...bookTagFragment } } ...progressComicBookFragment ...readersCountComicBookFragment }
fragment textSerialFragment on TextSerial { book { __typename ...bookFragment } }
fragment episodesTextSerialFragment on TextSerial { episodes { total } }
fragment readersCountTextSerialFragment on TextSerial { readersCount }
fragment searchSnippetTextSerialFragment on TextSerial { __typename book { __typename ...snippetBookFragment tags { __typename ...bookTagFragment } } ...textSerialFragment ...episodesTextSerialFragment ...readersCountTextSerialFragment }
fragment userFragment on User { avatar { __typename ...coverFragment } name uuid followersCount login }
fragment bookshelfFragment on Bookshelf { cover { __typename ...coverFragment } name uuid user { __typename ...userFragment } posts { total } followersCount description }
fragment seriesFragment on Series { authors { __typename ...personFragment } cover { __typename ...coverFragment } name uuid items { followersCount total } }
fragment topicFragment on Topic { name slug totalBook uuid parent { name slug totalBook uuid } }
"""

TYPES = {
    "TextBook": ("books", "epub"),
    "TextSerial": ("serials", "serial"),
    "AudioBook": ("audiobooks", "audio"),
    "ComicBook": ("comicbooks", "cbz"),
    "Series": ("series", "series"),
}

# The anonymous catalogue already returns Cover.url in its approved query.
# Expose only ordinary public raster image links; do not fetch/proxy them.
COVER_HOSTS = frozenset(("api.bookmate.ru", "api.bookmate.yandex.net"))
COVER_PATH = re.compile(r"/assets/(?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_.-]+\.(?:png|jpe?g|webp|gif)", re.IGNORECASE)


def public_cover_url(cover):
    value=cover.get("url") if isinstance(cover,dict) else None
    if not isinstance(value,str) or not 1<=len(value)<=2048 or not value.isascii() or any(ord(c)<=32 or ord(c)==127 for c in value) or chr(92) in value:
        return None
    try:
        u=urlsplit(value)
        if (u.scheme!="https" or u.hostname not in COVER_HOSTS or u.port is not None
                or u.username or u.password or u.fragment or not COVER_PATH.fullmatch(u.path)
                or ".." in u.path.split("/")):
            return None
        # The observed public cover links use only an image version hash.
        if u.query and not re.fullmatch(r"image_hash=[a-fA-F0-9]{16,128}",u.query):
            return None
        return value
    except ValueError:
        return None


def normalize(payload):
    if not isinstance(payload,dict) or payload.get("errors"):
        raise yandex.AdapterError("yandex_search_unavailable")
    data=payload.get("data")
    result=data.get("search") if isinstance(data,dict) else None
    page=result.get("page") if isinstance(result,dict) else None
    if not isinstance(page,list):
        raise yandex.AdapterError("yandex_invalid_metadata")
    items=[]
    seen=set()
    for entry in page[:100]:
        if not isinstance(entry,dict):
            continue
        kind=entry.get("__typename")
        if not isinstance(kind,str) or kind not in TYPES:
            continue
        path,fmt=TYPES[kind]
        book=entry if kind=="Series" else entry.get("book")
        if not isinstance(book,dict):
            continue
        uid=book.get("uuid")
        title=metadata.clean(book.get("name") or book.get("title"))
        if not isinstance(uid,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}",uid) or not title:
            continue
        source_url="https://books.yandex.ru/"+path+"/"+uid
        if source_url in seen:
            continue
        seen.add(source_url)
        authors=book.get("authors")
        names=[metadata.clean(a.get("name")) for a in authors[:30] if isinstance(a,dict)] if isinstance(authors,list) else []
        item={"title":title,"authors":metadata.clean(", ".join(dict.fromkeys(n for n in names if n)),500),
              "format":fmt,"source_url":source_url}
        cover_url=public_cover_url(book.get("cover"))
        if cover_url:
            item["cover_url"]=cover_url
        if fmt=="audio" and isinstance(entry.get("narrators"),list):
            narrators=[metadata.clean(a.get("name")) for a in entry["narrators"][:30] if isinstance(a,dict)]
            item["narrators"]=metadata.clean(", ".join(dict.fromkeys(n for n in narrators if n)),500)
        counter=entry.get("episodes" if fmt=="serial" else "items" if fmt=="series" else "")
        if isinstance(counter,dict) and type(counter.get("total")) is int and 0<=counter["total"]<=100000:
            item["parts_count"]=counter["total"]
        items.append(item)
    cursor=result.get("cursor")
    return {"items":items,"next":cursor if isinstance(cursor,str) and len(cursor)<=4096 else "",
            "limited":len(page)>100}

def search(query,cursor="",transport=None):
    query=metadata.clean(query,200)
    if not query or not isinstance(cursor,str) or len(cursor)>4096:
        raise yandex.AdapterError("yandex_invalid_search")
    if not LOCK.acquire(blocking=False):
        raise yandex.AdapterError("yandex_rate_limit")
    try:
        # Anonymous request using only the ordinary JSON protocol. No token
        # or official application identifiers; do not retry an access denial.
        with httpx.Client(timeout=httpx.Timeout(15,connect=5),follow_redirects=False,
                          trust_env=False,transport=transport,
                          headers={"User-Agent":"YaBooks-Server/2","Accept":"application/json"}) as client:
            with client.stream("POST",URL,json={"operationName":"Search","query":QUERY,
                  "variables":{"query":{"query":query,"cursor":cursor,"noMisspell":False,"types":[]}}}) as response:
                if response.status_code in (401,403):
                    raise yandex.AdapterError("yandex_search_unavailable")
                if response.status_code==429:
                    raise yandex.AdapterError("yandex_rate_limit")
                if not 200<=response.status_code<300:
                    raise yandex.AdapterError("yandex_search_unavailable")
                if "application/json" not in response.headers.get("content-type","").lower():
                    raise yandex.AdapterError("yandex_search_unavailable")
                raw=bytearray()
                for chunk in response.iter_bytes(65536):
                    raw.extend(chunk)
                    if len(raw)>MAX_RESPONSE:
                        raise yandex.AdapterError("yandex_invalid_metadata")
        return normalize(json.loads(raw))
    except (httpx.HTTPError,OSError):
        raise yandex.AdapterError("yandex_network_error") from None
    except (ValueError,TypeError):
        raise yandex.AdapterError("yandex_invalid_metadata") from None
    finally:
        LOCK.release()
