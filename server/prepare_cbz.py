"""Prepare an ordinary, authorized image archive; never extract protected content."""
import copy
import io
import os
import re
import shutil
import tempfile
import warnings
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from PIL import Image, ImageOps
from server import metadata
from server.covers import MAX_IMAGE, MAX_PIXELS

EXTENSIONS=(".jpg",".jpeg",".png",".webp",".gif")


def pages(z):
    def key(name):
        return tuple((0,int(s)) if s.isdigit() else (1,s.casefold()) for s in re.split(r"(\d+)",name))
    return sorted((n for n in z.namelist() if n.lower().endswith(EXTENSIONS) and not n.startswith("__MACOSX/")),key=key)


def image(z,name):
    info=z.getinfo(name)
    if not 0<info.file_size<=MAX_IMAGE or info.flag_bits&1:
        raise ValueError("invalid page")
    raw=z.read(info)
    with warnings.catch_warnings():
        warnings.simplefilter("error",Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw),formats=["JPEG","PNG","WEBP","GIF"]) as im:
            if not 0<im.width*im.height<=MAX_PIXELS:
                raise ValueError("page too large")
            im.load()
            return im.copy()


def thumbnail(path):
    try:
        with zipfile.ZipFile(path) as z:
            names=pages(z)
            if not names:
                return None
            im=ImageOps.exif_transpose(image(z,names[0])).convert("RGBA")
            im.thumbnail((512,512))
            bg=Image.new("RGB",im.size,"white")
            bg.paste(im,mask=im.getchannel("A"))
            out=io.BytesIO()
            bg.save(out,format="JPEG",quality=88)
            return out.getvalue()
    except Exception:
        return None


def prepare(path,details,source_url):
    from server import engine
    engine.validate(path,"cbz",lambda:None)
    temp=None
    try:
        with zipfile.ZipFile(path) as z:
            names=pages(z)
            if not names:
                raise ValueError("no pages")
            if any(n.lower().endswith(("encryption.xml","rights.xml","license.lcpl")) for n in z.namelist()):
                raise engine.ProviderError("encrypted_archive_unsupported")
            for n in names:
                image(z,n)
            root=metadata.xml(z,"ComicInfo.xml") if "ComicInfo.xml" in z.namelist() else ET.Element("ComicInfo")
            if root.tag!="ComicInfo":
                raise ValueError("invalid ComicInfo")
            def put(tag,val):
                val=metadata.clean(val,4000)
                if val:
                    node=root.find(tag)
                    if node is None:
                        node=ET.SubElement(root,tag)
                    node.text=val
            def joined(key):
                raw=details.get(key,[])
                return ", ".join(metadata.clean(x) for x in raw[:30] if metadata.clean(x)) if isinstance(raw,list) else ""
            put("Title",details.get("title"))
            put("Writer",joined("authors"))
            put("Summary",details.get("annotation"))
            put("Genre",joined("genres"))
            put("Publisher",joined("publishers"))
            put("LanguageISO",details.get("language"))
            put("Web",source_url)
            put("PageCount",str(len(names)))
            series=details.get("series_list")
            if isinstance(series,list):
                series=[s for s in series if isinstance(s,dict) and metadata.clean(s.get("title"))]
                if len(series)==1:
                    put("Series",series[0]["title"])
                    index=series[0].get("position_label")
                    if isinstance(index,(str,int,float)) and not isinstance(index,bool):
                        put("Number",str(index))
            with tempfile.NamedTemporaryFile(dir=Path(path).parent,prefix=".comic-",delete=False) as f:
                temp=Path(f.name)
            with zipfile.ZipFile(temp,"w") as dst:
                for info in z.infolist():
                    if info.filename=="ComicInfo.xml":
                        continue
                    with z.open(info) as src,dst.open(copy.copy(info),"w") as out:
                        shutil.copyfileobj(src,out,65536)
                dst.writestr("ComicInfo.xml",ET.tostring(root,encoding="utf-8",xml_declaration=True),compress_type=zipfile.ZIP_DEFLATED)
        if temp.stat().st_size>engine.MAX_BYTES:
            raise engine.ProviderError("file_too_large")
        engine.validate(temp,"cbz",lambda:None)
        os.replace(temp,path)
    except engine.ProviderError:
        raise
    except Exception:
        raise engine.ProviderError("invalid_cbz") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
