"""Read technical information and covers from saved audio files."""
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from server import prepare_audio as audio


def chapter_entries(z,mode):
    if mode not in ("mp3","m4a"):
        raise audio.AudioError("audio_invalid_input")
    infos=z.infolist()
    if len(infos)>audio.MAX_CHAPTERS+2 or len({i.filename for i in infos})!=len(infos):
        raise audio.AudioError("audio_invalid_input")
    entries=[]
    for i in infos:
        if i.flag_bits&1 or i.file_size>audio.MAX_CHAPTER:
            raise audio.AudioError("audio_invalid_input")
        if i.filename in ("cover.jpg","metadata.json"):
            continue
        m=re.fullmatch(r"([0-9]{1,6})\."+mode,i.filename)
        if not m or not i.file_size:
            raise audio.AudioError("audio_invalid_input")
        entries.append((int(m.group(1)),i))
    entries.sort(key=lambda x:x[0])
    if not entries or [n for n,_ in entries]!=list(range(1,len(entries)+1)) or sum(i.file_size for i in infos)>audio.MAX_BOOK:
        raise audio.AudioError("audio_incomplete")
    return entries


def zip_field(z,name,limit):
    try:
        info=z.getinfo(name)
        if info.flag_bits&1 or not 0<info.file_size<=limit:
            return None
        return z.read(info)
    except KeyError:
        return None


def cover(path):
    try:
        if path.suffix==".zip":
            with zipfile.ZipFile(path) as z:
                return audio.cover_jpeg(zip_field(z,"cover.jpg",8*1024**2))
        if path.suffix==".m4b":
            data=json.loads(audio.run(["ffprobe","-v","error","-protocol_whitelist","file,pipe","-select_streams","v",
                "-show_entries","stream=index:stream_disposition=attached_pic","-of","json",str(path)],30))
            idx=next((s["index"] for s in data.get("streams",[]) if s.get("disposition",{}).get("attached_pic")==1),None)
            if type(idx) is not int:
                return None
            with tempfile.TemporaryDirectory() as tmp:
                out=Path(tmp)/"cover.jpg"
                audio.run(["ffmpeg","-nostdin","-v","error","-protocol_whitelist","file,pipe","-i",str(path),"-map",f"0:{idx}",
                           "-frames:v","1","-c:v","copy","-fs","8388608","-f","image2",str(out)],30)
                if out.is_file() and out.stat().st_size<=8*1024**2:
                    return audio.cover_jpeg(out.read_bytes())
    except Exception:
        return None
    return None


def copy_chapter(z,info,path):
    with z.open(info) as src,path.open("xb") as out:
        shutil.copyfileobj(src,out,65536)


def inspect(path,mode):
    if mode=="m4b":
        stream,duration,data=audio.probe(path)
        streams=[(stream,duration)]
        count=len(data.get("chapters",[]))
    elif mode in ("mp3","m4a"):
        streams=[]
        with zipfile.ZipFile(path) as z,tempfile.TemporaryDirectory(prefix=".inspect-",dir=path.parent) as tmp:
            entries=chapter_entries(z,mode)
            count=len(entries)
            for n,info in entries:
                p=Path(tmp)/f"{n}.{mode}"
                copy_chapter(z,info,p)
                stream,duration,_=audio.probe(p)
                streams.append((stream,duration))
                p.unlink()
    else:
        raise audio.AudioError("audio_invalid_input")
    seconds=sum(d for _,d in streams)
    rates=[]
    for stream,d in streams:
        try:
            rate=int(stream.get("bit_rate",0))
        except (ValueError,TypeError):
            rate=0
        if rate>0:
            rates.append((rate,d))
    return {"duration_seconds":round(seconds),"chapters":count,"codecs":sorted({s["codec_name"] for s,_ in streams}),
            "average_kbps":round(sum(rate*d for rate,d in rates)/seconds/1000,1) if len(rates)==len(streams) else None,
            "sample_rates":sorted({int(s["sample_rate"]) for s,_ in streams if str(s.get("sample_rate","")).isdigit()}),
            "channels":sorted({s["channels"] for s,_ in streams if type(s.get("channels")) is int})}
