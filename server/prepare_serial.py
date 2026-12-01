"""Combine explicitly authorized, unencrypted EPUB 2 episode files.

Preserve resource bytes and nested NCX navigation; fail closed on invalid
packages, protection, unsafe paths and size limits. No network operations.
"""
import os
import io
import warnings
import shutil
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote, urlsplit
from lxml import etree
from PIL import Image, ImageOps
from server.covers import MAX_IMAGE, MAX_PIXELS
from server import engine, metadata, prepare_epub

OPF, DC = metadata.OPF, metadata.DC
NCX = "{http://www.daisy.org/z3986/2005/ncx/}"
PROTECTED = {"meta-inf/encryption.xml", "meta-inf/rights.xml", "meta-inf/license.lcpl"}


def fail():
    raise prepare_epub.PreparationError("serial_merge_failed")


def cover_jpeg(path):
    """Bounded public raster cover; never interpret SVG or active content."""
    try:
        if not 0<Path(path).stat().st_size<=MAX_IMAGE:
            return None
        with warnings.catch_warnings():
            warnings.simplefilter("error",Image.DecompressionBombWarning)
            with Image.open(path,formats=["JPEG","PNG","WEBP","GIF"]) as image:
                if not 0<image.width*image.height<=MAX_PIXELS:
                    return None
                rgba=ImageOps.exif_transpose(image).convert("RGBA")
                canvas=Image.new("RGB",rgba.size,"white")
                canvas.paste(rgba,mask=rgba.getchannel("A"))
                data=io.BytesIO()
                canvas.save(data,format="JPEG",quality=95)
                return data.getvalue() if data.tell()<=MAX_IMAGE else None
    except (OSError,ValueError,Image.DecompressionBombError,Image.DecompressionBombWarning):
        return None


def merge(episodes, target, details, source_url, check=lambda:None, *, cover=None):
    """Merge ordered (title, Path) pairs, retaining all original text bytes."""
    if not 1<=len(episodes)<=200:
        fail()
    target=Path(target)
    if target.exists():
        fail()
    package=etree.Element(OPF+"package",nsmap={None:OPF[1:-1],"dc":DC[1:-1]},version="2.0",**{"unique-identifier":"serial-id"})
    md=etree.SubElement(package,OPF+"metadata")
    etree.SubElement(md,DC+"identifier",id="serial-id").text=source_url
    etree.SubElement(md,DC+"title").text=metadata.clean(details.get("title")) or "Serial"
    etree.SubElement(md,DC+"language").text=metadata.clean(details.get("language"),40) or "und"
    manifest=etree.SubElement(package,OPF+"manifest")
    etree.SubElement(manifest,OPF+"item",id="ncx",href="toc.ncx",**{"media-type":"application/x-dtbncx+xml"})
    spine=etree.SubElement(package,OPF+"spine",toc="ncx")
    ncx=etree.Element(NCX+"ncx",nsmap={None:NCX[1:-1]},version="2005-1")
    head=etree.SubElement(ncx,NCX+"head")
    etree.SubElement(head,NCX+"meta",name="dtb:uid",content=source_url)
    depth_meta=etree.SubElement(head,NCX+"meta",name="dtb:depth",content="1")
    for name in ("dtb:totalPageCount","dtb:maxPageNumber"):
        etree.SubElement(head,NCX+"meta",name=name,content="0")
    etree.SubElement(etree.SubElement(ncx,NCX+"docTitle"),NCX+"text").text=md.find(DC+"title").text
    nav=etree.SubElement(ncx,NCX+"navMap")
    play_orders={}
    depth=1
    nav_count=0
    expanded=0
    count=0
    rights=set()
    temp=None
    def add_nav(parent,label,src,level):
        nonlocal depth,nav_count
        nav_count+=1
        if level>20 or nav_count>10000:
            fail()
        depth=max(depth,level)
        index=play_orders.setdefault(src,len(play_orders)+1)
        node=etree.SubElement(parent,NCX+"navPoint",id="nav-"+str(nav_count),playOrder=str(index))
        etree.SubElement(etree.SubElement(node,NCX+"navLabel"),NCX+"text").text=label
        etree.SubElement(node,NCX+"content",src=src)
        return node
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent,prefix=".serial-",delete=False) as tmp:
            temp=Path(tmp.name)
        with zipfile.ZipFile(temp,"w",compression=zipfile.ZIP_DEFLATED) as out:
            out.writestr("mimetype",b"application/epub+zip",compress_type=zipfile.ZIP_STORED)
            out.writestr("META-INF/container.xml",b'<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
            for number,(title,path) in enumerate(episodes,1):
                check()
                engine.validate(path,"epub",check,repair_mimetype=True)
                prefix=f"e{number:03d}/"
                with zipfile.ZipFile(path) as src:
                    names={i.filename for i in src.infolist() if not i.is_dir()}
                    if any(n.lower() in PROTECTED for n in names):
                        raise prepare_epub.PreparationError("encrypted_epub_unsupported")
                    root=metadata.xml(src,"META-INF/container.xml").find(".//"+metadata.CONTAINER+"rootfile")
                    if root is None:
                        fail()
                    opf=root.get("full-path","")
                    old=metadata.xml(src,opf)
                    if old.tag!=OPF+"package" or not old.get("version","").startswith("2."):
                        fail()
                    old_md=old.find(OPF+"metadata")
                    old_manifest=old.find(OPF+"manifest")
                    old_spine=old.find(OPF+"spine")
                    if old_md is None or old_manifest is None or old_spine is None:
                        fail()
                    for value in old_md.findall(DC+"rights"):
                        notice="".join(value.itertext()).strip()
                        if notice and notice not in rights:
                            rights.add(notice)
                            etree.SubElement(md,DC+"rights").text=notice
                    items={}
                    for index,item in enumerate(old_manifest.findall(OPF+"item"),1):
                        ident=item.get("id")
                        href=prepare_epub.resource(opf,item.get("href",""))
                        media=item.get("media-type")
                        if not ident or ident in items or not href or href not in names or not media:
                            fail()
                        items[ident]=(href,media,"e"+str(number)+"_"+str(index),item)
                    toc_id=old_spine.get("toc")
                    if toc_id not in items:
                        fail()
                    toc_path,toc_media,_,_=items[toc_id]
                    if toc_media!="application/x-dtbncx+xml":
                        fail()
                    text_paths=set()
                    manifest_paths={x[0] for x in items.values()}
                    for ident,(href,media,new_id,item) in items.items():
                        if ident==toc_id:
                            continue
                        entry=etree.SubElement(manifest,OPF+"item",id=new_id,href=quote(prefix+href,safe="/"),**{"media-type":media})
                        for attr in ("fallback","fallback-style"):
                            if item.get(attr):
                                fallback=items.get(item.get(attr))
                                if fallback is None or item.get(attr)==toc_id:
                                    fail()
                                entry.set(attr,fallback[2])
                        if media in ("application/xhtml+xml","text/html"):
                            text_paths.add(href)
                    first=None
                    for item in old_spine.findall(OPF+"itemref"):
                        entry=items.get(item.get("idref"))
                        if entry is None or entry[0] not in text_paths:
                            fail()
                        if first is None:
                            first=entry[0]
                        new_ref=etree.SubElement(spine,OPF+"itemref",idref=entry[2])
                        if item.get("linear") in ("yes","no"):
                            new_ref.set("linear",item.get("linear"))
                    if first is None:
                        fail()
                    def href_for(base,href):
                        u=urlsplit(href)
                        if u.scheme or u.netloc or u.query:
                            fail()
                        resolved=prepare_epub.resource(base,u.path) if u.path else base
                        if resolved not in text_paths:
                            fail()
                        return quote(prefix+resolved,safe="/")+("#"+u.fragment if u.fragment else "")
                    parent=add_nav(nav,str(number)+". "+(metadata.clean(title) or "Episode"),quote(prefix+first,safe="/"),1)
                    toc=metadata.xml(src,toc_path)
                    old_nav=toc.find(NCX+"navMap")
                    if old_nav is None:
                        fail()
                    def copy_nav(src_parent,dst_parent,level):
                        for child in src_parent.findall(NCX+"navPoint"):
                            label=child.findtext(NCX+"navLabel/"+NCX+"text")
                            content=child.find(NCX+"content")
                            if content is None or not content.get("src"):
                                fail()
                            point=add_nav(dst_parent,metadata.clean(label) or "Section",href_for(toc_path,content.get("src")),level)
                            copy_nav(child,point,level+1)
                    copy_nav(old_nav,parent,2)
                    if cover is None:
                        old_items={ident:entry[3] for ident,entry in items.items()}
                        cover_id=next((x.get("content") for x in old_md.findall(OPF+"meta") if x.get("name")=="cover"),None)
                        cover=prepare_epub.raster(src,items[cover_id][0]) if cover_id in items else None
                        if cover is None:
                            cover=prepare_epub.first_cover(src,opf,old,old_items)
                    for info in src.infolist():
                        check()
                        name=info.filename
                        if info.is_dir() or name in ("mimetype","META-INF/container.xml",opf,toc_path):
                            continue
                        if name not in manifest_paths and name.rsplit("/",1)[-1] in ("meta.json","meta_encrypted.json"):
                            continue
                        expanded+=info.file_size
                        count+=1
                        if expanded>engine.MAX_EXPANDED or count>4990:
                            raise engine.ProviderError("archive_limit")
                        with src.open(info) as inp,out.open("OEBPS/"+prefix+name,"w") as dst:
                            shutil.copyfileobj(inp,dst,65536)
            if cover:
                out.writestr("OEBPS/cover.jpg",cover)
                etree.SubElement(manifest,OPF+"item",id="cover",href="cover.jpg",**{"media-type":"image/jpeg"})
                etree.SubElement(md,OPF+"meta",name="cover",content="cover")
            depth_meta.set("content",str(depth))
            prepare_epub.update_tags(md,details,source_url)
            out.writestr("OEBPS/content.opf",etree.tostring(package,encoding="UTF-8",xml_declaration=True))
            out.writestr("OEBPS/toc.ncx",etree.tostring(ncx,encoding="UTF-8",xml_declaration=True))
        if temp.stat().st_size>engine.MAX_BYTES:
            raise engine.ProviderError("file_too_large")
        engine.validate(temp,"epub",check)
        prepare_epub.prepare(temp,details,source_url,check)
        engine.validate(temp,"epub",check)
        os.replace(temp,target)
    except (OSError,ValueError,KeyError,etree.LxmlError,zipfile.BadZipFile):
        fail()
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
