"""Read-only embedded raster covers, normalized to bounded JPEG thumbnails."""
import io
import os
import posixpath
import tempfile
import warnings
import zipfile
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit
from PIL import Image, ImageOps
from server.metadata import xml, CONTAINER, OPF

MAX_IMAGE = 8 * 1024 * 1024
MAX_PIXELS = 16_000_000
MAX_SIDE = 512


def extract(path):
    try:
        with zipfile.ZipFile(path) as z:
            if "META-INF/encryption.xml" in z.namelist():
                return None
            root = xml(z, "META-INF/container.xml")
            rootfile = root.find(".//" + CONTAINER + "rootfile")
            if rootfile is None:
                return None
            opf = rootfile.get("full-path", "")
            package = xml(z, opf)
            metadata = package.find(OPF + "metadata")
            manifest = package.find(OPF + "manifest")
            if manifest is None:
                return None
            items = manifest.findall(OPF + "item")
            cover_id = next((m.get("content") for m in metadata.findall(OPF + "meta") if m.get("name") == "cover"), None) if metadata is not None else None
            item = next((i for i in items if "cover-image" in i.get("properties", "").split()), None)
            if item is None and cover_id:
                item = next((i for i in items if i.get("id") == cover_id), None)
            if item is None:
                return None
            u = urlsplit(item.get("href", ""))
            href = unquote(u.path, errors="strict")
            if u.scheme or u.netloc or u.query or u.fragment or not href or href.startswith("/") or "\\" in href or ":" in href:
                return None
            name = posixpath.normpath(posixpath.join(posixpath.dirname(opf), href))
            p = PurePosixPath(name)
            if p.is_absolute() or ".." in p.parts:
                return None
            info = z.getinfo(name)
            if not 0 < info.file_size <= MAX_IMAGE or info.flag_bits & 1:
                return None
            with z.open(info) as stream:
                raw = stream.read(MAX_IMAGE + 1)
            if len(raw) > MAX_IMAGE:
                return None
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP", "GIF"]) as image:
                if image.width * image.height > MAX_PIXELS:
                    return None
                image = ImageOps.exif_transpose(image)
                image.thumbnail((MAX_SIDE, MAX_SIDE))
                rgba = image.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, "white")
                canvas.paste(rgba, mask=rgba.getchannel("A"))
                result = io.BytesIO()
                canvas.save(result, format="JPEG", quality=88)
                return result.getvalue()
    except (Exception,):
        return None


def cached(path, directory):
    # Input files are immutable downloads; include file stat in the cache key.
    st = path.stat()
    key = f"{path.stem}-{st.st_size}-{st.st_mtime_ns}.jpg"
    directory.mkdir(mode=0o700, exist_ok=True)
    target = directory / key
    if target.is_file():
        return target
    if path.suffix.lower()==".cbz":
        from server.prepare_cbz import thumbnail
        data = thumbnail(path)
    elif path.suffix.lower() in (".zip",".m4b"):
        from server.audio_assets import cover
        data = cover(path)
    else:
        data = extract(path)
    if data is None:
        return None
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
            temp = f.name
            f.write(data)
        os.replace(temp, target)
    finally:
        if temp is not None:
            try:
                os.unlink(temp)
            except FileNotFoundError:
                pass
    return target
