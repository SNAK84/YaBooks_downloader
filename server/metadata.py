"""Bounded, read-only EPUB metadata and safe attachment filenames."""
import re
import unicodedata
import zipfile
from pathlib import PurePosixPath
from defusedxml import ElementTree

DC = "{http://purl.org/dc/elements/1.1/}"
OPF = "{http://www.idpf.org/2007/opf}"
CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
MAX_XML = 512 * 1024


def clean(value, limit=300):
    if not isinstance(value, str):
        return ""
    value = "".join(" " if unicodedata.category(c).startswith("C") else c for c in value)
    return " ".join(value.split())[:limit]


def xml(z, name):
    p = PurePosixPath(name)
    if not name or p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name:
        raise ValueError("unsafe metadata path")
    info = z.getinfo(name)
    if info.file_size > MAX_XML or info.flag_bits & 1:
        raise ValueError("metadata too large or encrypted")
    with z.open(info) as stream:
        data = stream.read(MAX_XML + 1)
    if len(data) > MAX_XML:
        raise ValueError("metadata too large")
    return ElementTree.fromstring(data, forbid_dtd=True)


def read_epub(path):
    result = {"book_title": "", "authors": "", "series": "", "series_index": ""}
    try:
        with zipfile.ZipFile(path) as z:
            if "META-INF/encryption.xml" in z.namelist():
                return result
            root = xml(z, "META-INF/container.xml")
            rootfile = root.find(".//" + CONTAINER + "rootfile")
            if rootfile is None:
                return result
            package = xml(z, rootfile.get("full-path", ""))
            metadata = package.find(OPF + "metadata")
            if metadata is None:
                return result
            result["book_title"] = clean(metadata.findtext(DC + "title"))
            authors = [clean("".join(a.itertext())) for a in metadata.findall(DC + "creator")]
            result["authors"] = clean(", ".join(dict.fromkeys(a for a in authors if a)), 500)
            entries = metadata.findall(OPF + "meta")
            for m in entries:
                if m.get("name") == "calibre:series":
                    result["series"] = clean(m.get("content"))
                elif m.get("name") == "calibre:series_index":
                    result["series_index"] = clean(m.get("content"), 40)
            if not result["series"]:
                for m in entries:
                    if m.get("property") != "belongs-to-collection" or not m.get("id"):
                        continue
                    ref = "#" + m.get("id")
                    refinements = [x for x in entries if x.get("refines") == ref]
                    if not any(x.get("property") == "collection-type" and clean(x.text) == "series" for x in refinements):
                        continue
                    result["series"] = clean(m.text)
                    result["series_index"] = next((clean(x.text, 40) for x in refinements if x.get("property") == "group-position"), "")
                    break
    except Exception:
        # Metadata is optional. A damaged or unsupported metadata document must
        # not change the state of an otherwise validated download.
        return {"book_title": "", "authors": "", "series": "", "series_index": ""}
    return result


def read_cbz(path):
    result={"book_title":"","authors":"","series":"","series_index":""}
    try:
        with zipfile.ZipFile(path) as z:
            root=xml(z,"ComicInfo.xml")
            if root.tag=="ComicInfo":
                for key,tag in (("book_title","Title"),("authors","Writer"),("series","Series"),("series_index","Number")):
                    result[key]=clean(root.findtext(tag),500 if key=="authors" else 300)
    except Exception:
        pass
    return result


def artifact_suffix(fmt):
    return "zip" if fmt in ("m4a","mp3") else fmt


def attachment_name(job):
    fmt = artifact_suffix(job["format"])
    title = clean(job.get("book_title") or job.get("title"))
    author = clean(job.get("authors"))
    name = " - ".join(x for x in (author, title) if x)
    name = re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .")
    # Bound UTF-8 byte length for typical filesystems.
    name = name.encode("utf-8")[:180].decode("utf-8", "ignore").rstrip(" .")
    if not name or name.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *("COM"+str(i) for i in range(1,10)), *("LPT"+str(i) for i in range(1,10))}:
        name = job["id"]
    return name + "." + fmt
