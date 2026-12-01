"""Small, safe relative-path templates for manual exports."""
import re
from server import metadata

TOKENS = ("author","series","number","title","book")
PRESETS = {
    "epub": {"flat":"{author} - {title}", "author_book":"{author}/{title}/{title}",
             "author_series_book":"{author}/{series}/{book}/{book}"},
    "audio": {"flat":"{title}", "author_book":"{author}/{title}",
              "author_series_book":"{author}/{series}/{book}"},
}
TOKEN_RE = re.compile(r"\{([a-z]+)\}")


def validate(template):
    if not isinstance(template,str) or not 1<=len(template)<=512 or template!=template.strip():
        raise ValueError("Invalid export template")
    parts=template.split("/")
    if not 1<=len(parts)<=8:
        raise ValueError("Invalid export template depth")
    for part in parts:
        if not part or part.startswith(".") or part!=part.strip():
            raise ValueError("Invalid export template component")
        literal=TOKEN_RE.sub("",part)
        if any(c in '<>:"\\|?*{}' or ord(c)<32 or ord(c)==127 for c in literal):
            raise ValueError("Invalid export template character")
        if any(token not in TOKENS for token in TOKEN_RE.findall(part)):
            raise ValueError("Unknown export token")
    if not any(t in ("title","book") for t in TOKEN_RE.findall(parts[-1])):
        raise ValueError("Last component must contain title or book")
    return template


def component(value, fallback=""):
    name=metadata.clean(value)
    name=re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .")
    name=name.encode("utf-8")[:180].decode("utf-8","ignore").rstrip(" .")
    if not name or name.split(".")[0].upper() in {
        "CON","PRN","AUX","NUL",*("COM"+str(i) for i in range(1,10)),
        *("LPT"+str(i) for i in range(1,10))
    }:
        return fallback
    return name


def values(job):
    title=component(job.get("book_title") or job.get("title"),"Без названия")
    author=component(job.get("authors"))
    series=component(job.get("series"))
    number=metadata.clean(job.get("series_index"),20)
    if not series or not re.fullmatch(r"[0-9]{1,6}(?:[.,][0-9]{1,4})?",number):
        number=""
    else:
        whole,dot,fraction=number.replace(",",".").partition(".")
        number=whole.zfill(2)+dot+fraction
    return {"author":author,"series":series,"number":number,"title":title,
            "book":(number+". " if number else "")+title}


def render(template,job,kind):
    validate(template)
    if kind not in PRESETS:
        raise ValueError("Invalid export kind")
    data=values(job)
    parts=[]
    for raw in template.split("/"):
        tokens=TOKEN_RE.findall(raw)
        if tokens and not any(data[t] for t in tokens):
            continue
        value=TOKEN_RE.sub(lambda m:data[m[1]],raw).strip(" .-_")
        name=component(value,"Без названия" if raw==template.split("/")[-1] else "")
        if name:
            parts.append(name)
    if not parts:
        raise ValueError("Empty export path")
    if kind=="epub":
        parts[-1]+=".epub"
    return tuple(parts)


def preview(template,kind):
    sample={"authors":"Дмитрий Рус","series":"Играть, чтобы жить",
            "series_index":"1","book_title":"Срыв"}
    def path(job):
        parts=render(template,job,kind)
        return "/".join(parts)
    return {"path":path(sample),"without_series":path({**sample,"series":"","series_index":""}),
            "without_author":path({**sample,"authors":""})}
