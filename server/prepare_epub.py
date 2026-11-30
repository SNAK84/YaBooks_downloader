"""Non-destructive preparation of authorized, ordinary EPUB files."""
import copy
import io
import os
import posixpath
import shutil
import tempfile
import warnings
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit, quote

from lxml import etree
from PIL import Image, ImageOps
from server import metadata
from server.covers import MAX_IMAGE, MAX_PIXELS

OPF, DC = metadata.OPF, metadata.DC
MAX_PAGE = 512 * 1024


class PreparationError(Exception):
    pass


def resource(base, href):
    try:
        u=urlsplit(href)
        p=unquote(u.path,errors="strict")
        if u.scheme or u.netloc or u.query or u.fragment or not p or p.startswith("/") or "\\" in p or ":" in p:
            return None
        name=posixpath.normpath(posixpath.join(posixpath.dirname(base),p))
        if name==".." or name.startswith("../") or PurePosixPath(name).is_absolute():
            return None
        return name
    except (ValueError,UnicodeError):
        return None


def raster(z,name):
    if not name:
        return None
    try:
        info=z.getinfo(name)
        if not 0<info.file_size<=MAX_IMAGE or info.flag_bits & 1:
            return None
        raw=z.read(info)
        with warnings.catch_warnings():
            warnings.simplefilter("error",Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw),formats=["JPEG","PNG","WEBP","GIF"]) as image:
                if not 0<image.width*image.height<=MAX_PIXELS:
                    return None
                image.load()
                if image.format=="JPEG" and image.mode in ("RGB","L") and image.getexif().get(274,1)==1:
                    return raw
                image=ImageOps.exif_transpose(image).convert("RGBA")
                canvas=Image.new("RGB",image.size,"white")
                canvas.paste(image,mask=image.getchannel("A"))
                out=io.BytesIO()
                canvas.save(out,format="JPEG",quality=95)
                return out.getvalue() if out.tell()<=MAX_IMAGE else None
    except (OSError,ValueError,KeyError,Image.DecompressionBombError,Image.DecompressionBombWarning):
        return None


class CoverPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.body=False
        self.images=[]
        self.has_text=False
        self.ignored=0

    def handle_starttag(self,tag,attrs):
        if tag=="body":
            self.body=True
        if self.body and tag in ("script","style"):
            self.ignored+=1
        if self.body and tag=="img":
            src=dict(attrs).get("src")
            if src:
                self.images.append(src)

    def handle_endtag(self,tag):
        if tag=="body":
            self.body=False
        if self.body and tag in ("script","style") and self.ignored:
            self.ignored-=1

    def handle_data(self,data):
        if self.body and not self.ignored and data.strip():
            self.has_text=True


def first_cover(z,opf,package,items):
    spine=package.find(OPF+"spine")
    first=spine.find(OPF+"itemref") if spine is not None else None
    if first is None:
        return None
    page=items.get(first.get("idref"))
    if page is None or page.get("media-type") not in ("application/xhtml+xml","text/html"):
        return None
    name=resource(opf,page.get("href",""))
    try:
        if not name or z.getinfo(name).file_size>MAX_PAGE:
            return None
        parser=CoverPage()
        parser.feed(z.read(name).decode("utf-8"))
        if parser.has_text or len(parser.images)!=1:
            return None
        img=resource(name,parser.images[0])
        if img not in {resource(opf,i.get("href","")) for i in items.values() if i.get("media-type","").startswith("image/")}:
            return None
        return raster(z,img)
    except (KeyError,UnicodeError,ValueError):
        return None


def text(value,limit=300):
    return metadata.clean(value,limit)


def values(value,limit=300):
    if not isinstance(value,list):
        return []
    return list(dict.fromkeys(v for item in value[:30] if (v:=text(item,limit))))


def update_tags(md,source,source_url):
    # Preserve identifiers, rights notices, existing refinements and any
    # fields absent in the source. Never invent values.
    def scalar(key,value):
        value=text(value,4000)
        if not value or value.lower() in ("неизвестно","неизвестное название","unknown"):
            return
        node=md.find(DC+key)
        if node is None:
            node=etree.SubElement(md,DC+key)
        node.text=value

    scalar("title",source.get("title"))
    scalar("description",source.get("annotation"))
    scalar("language",source.get("language"))
    scalar("source",source_url)
    year=source.get("original_year")
    if isinstance(year,int) and 1<=year<=9999:
        year=str(year)
    date=text(source.get("publication_date"),40)
    if not date and isinstance(year,str) and year.isdigit() and len(year)==4:
        date=year
    # Keep existing dates rather than conflate first publication with edition.
    if md.find(DC+"date") is None:
        scalar("date",date)

    for tag,key in (("creator","authors"),("publisher","publishers"),("subject","genres")):
        incoming=values(source.get(key))
        if not incoming:
            continue
        existing=md.findall(DC+tag)
        if tag=="creator" and existing:
            # Match names without removing role-bearing authors or IDs.
            current={text("".join(n.itertext())) for n in existing}
        else:
            current={text("".join(n.itertext())) for n in existing}
        for value in incoming:
            if value not in current:
                etree.SubElement(md,DC+tag).text=value
                current.add(value)

    # Calibre metadata is widely read by EPUB 2/3 library managers.
    series=source.get("series_list")
    if isinstance(series,list):
        choices=[s for s in series if isinstance(s,dict) and text(s.get("title"))]
        if len(choices)==1:
            s=choices[0]
            title=text(s["title"])
            existing=next((n for n in md.findall(OPF+"meta") if n.get("name")=="calibre:series"),None)
            # Do not overwrite a different existing collection or its order.
            typed=[text(n.text) for n in md.findall(OPF+"meta") if n.get("property")=="belongs-to-collection"]
            if (existing is None or existing.get("content")==title) and (not typed or title in typed):
                if existing is None:
                    etree.SubElement(md,OPF+"meta",name="calibre:series",content=title)
                idx=s.get("position_label")
                if isinstance(idx,(int,float)) and not isinstance(idx,bool):
                    idx=str(idx)
                idx=text(idx,40)
                if idx and not any(n.get("name")=="calibre:series_index" for n in md.findall(OPF+"meta")):
                    etree.SubElement(md,OPF+"meta",name="calibre:series_index",content=idx)


def prepare(path,source,source_url,check=lambda:None):
    from server import engine
    engine.validate(path,"epub",check)
    temp=None
    try:
        with zipfile.ZipFile(path) as z:
            names=set(z.namelist())
            if any(n.lower() in ("meta-inf/encryption.xml","meta-inf/rights.xml","meta-inf/license.lcpl") for n in names):
                raise PreparationError("encrypted_epub_unsupported")
            container=metadata.xml(z,"META-INF/container.xml")
            rootfile=container.find(".//"+metadata.CONTAINER+"rootfile")
            if rootfile is None:
                raise PreparationError("epub_invalid_package")
            opf=rootfile.get("full-path","")
            metadata.xml(z,opf)  # bounded, no DTD/entities
            package=etree.fromstring(z.read(opf),parser=etree.XMLParser(resolve_entities=False,no_network=True,load_dtd=False))
            md=package.find(OPF+"metadata")
            manifest=package.find(OPF+"manifest")
            if md is None or manifest is None or package.tag!=OPF+"package":
                raise PreparationError("epub_invalid_package")
            items={i.get("id"):i for i in manifest.findall(OPF+"item") if i.get("id")}
            cover_meta=[m for m in md.findall(OPF+"meta") if m.get("name")=="cover"]
            marked=[i for i in items.values() if "cover-image" in i.get("properties","").split()]
            cover=marked[0] if marked else next((items.get(m.get("content")) for m in cover_meta if m.get("content") in items),None)
            name=resource(opf,cover.get("href","")) if cover is not None else None
            image=raster(z,name)
            if image is None:
                image=first_cover(z,opf,package,items)
            changes={}
            if image is not None:
                # Reuse existing JPEG cover slot only when it is uniquely declared.
                if name and name.lower().endswith((".jpg",".jpeg")) and sum(resource(opf,i.get("href",""))==name for i in items.values())==1:
                    new_name=name
                else:
                    new_name=posixpath.join(posixpath.dirname(opf),"yabooks-cover.jpg")
                    i=1
                    while new_name in names:
                        new_name=posixpath.join(posixpath.dirname(opf),f"yabooks-cover-{i}.jpg")
                        i+=1
                if cover is None or new_name!=name:
                    cid="yabooks-cover"
                    i=1
                    while cid in items:
                        cid=f"yabooks-cover-{i}"
                        i+=1
                    cover=etree.SubElement(manifest,OPF+"item",id=cid)
                cover.set("href",quote(posixpath.relpath(new_name,posixpath.dirname(opf) or "."),safe="/"))
                cover.set("media-type","image/jpeg")
                for item in manifest.findall(OPF+"item"):
                    props=[p for p in item.get("properties","").split() if p!="cover-image"]
                    if item is cover and package.get("version","").startswith("3"):
                        props.append("cover-image")
                    if props:
                        item.set("properties"," ".join(props))
                    elif "properties" in item.attrib:
                        del item.attrib["properties"]
                for m in cover_meta:
                    md.remove(m)
                etree.SubElement(md,OPF+"meta",name="cover",content=cover.get("id"))
                for guide in package.findall(OPF+"guide"):
                    for ref in guide.findall(OPF+"reference"):
                        if ref.get("type")=="cover" and resource(opf,ref.get("href",""))==name:
                            ref.set("href",cover.get("href"))
                if new_name not in names or z.read(new_name)!=image:
                    changes[new_name]=image
            elif cover is not None or cover_meta:
                raise PreparationError("epub_cover_unreadable")
            update_tags(md,source,source_url)
            changes[opf]=etree.tostring(package,encoding="UTF-8",xml_declaration=True)
            with tempfile.NamedTemporaryFile(dir=Path(path).parent,prefix=".prepare-",delete=False) as f:
                temp=Path(f.name)
            with zipfile.ZipFile(temp,"w") as dst:
                dst.writestr("mimetype",b"application/epub+zip",compress_type=zipfile.ZIP_STORED)
                for info in z.infolist():
                    check()
                    if info.filename=="mimetype":
                        continue
                    if info.filename in changes:
                        dst.writestr(copy.copy(info),changes.pop(info.filename))
                    else:
                        with z.open(info) as inp,dst.open(copy.copy(info),"w") as out:
                            shutil.copyfileobj(inp,out,65536)
                for name,data in changes.items():
                    dst.writestr(name,data,compress_type=zipfile.ZIP_DEFLATED)
        if temp.stat().st_size>engine.MAX_BYTES:
            raise PreparationError("file_too_large")
        engine.validate(temp,"epub",check)
        os.replace(temp,path)
    except PreparationError:
        raise
    except (OSError,ValueError,KeyError,etree.LxmlError,zipfile.BadZipFile):
        raise PreparationError("epub_preparation_failed") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
