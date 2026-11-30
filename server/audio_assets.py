"""Read technical information and covers from saved audio files."""
import json
import re
import shutil
import os
import signal
import subprocess
import sys
import time
import tempfile
import zipfile
from pathlib import Path
from contextlib import nullcontext
from server import prepare_audio as audio,progress,audio_limits,resume_cache


def chapter_entries(z,mode,limits=None):
    limits=limits or audio_limits.current()
    if mode not in ("mp3","m4a"):
        raise audio.AudioError("audio_invalid_input")
    infos=z.infolist()
    if len(infos)>limits.chapters+2 or len({i.filename for i in infos})!=len(infos):
        raise audio.AudioError("audio_invalid_input")
    entries=[]
    for i in infos:
        if i.flag_bits&1:
            raise audio.AudioError("audio_invalid_input")
        if i.file_size>limits.chapter_bytes:
            raise audio.AudioError("audio_chapter_limit")
        if i.filename in ("cover.jpg","metadata.json"):
            continue
        m=re.fullmatch(r"([0-9]{1,6})\."+mode,i.filename)
        if not m or not i.file_size:
            raise audio.AudioError("audio_invalid_input")
        entries.append((int(m.group(1)),i))
    entries.sort(key=lambda x:x[0])
    if not entries or [n for n,_ in entries]!=list(range(1,len(entries)+1)) :
        raise audio.AudioError("audio_incomplete")
    if sum(i.file_size for i in infos)>limits.source_bytes:
        raise audio.AudioError("audio_source_limit")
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


def inspect(path,mode,limits=None):
    limits=audio_limits.inspection_limits(limits)
    if mode=="m4b":
        stream,duration,data=audio.probe(path)
        streams=[(stream,duration)]
        count=len(data.get("chapters",[]))
    elif mode in ("mp3","m4a"):
        streams=[]
        with zipfile.ZipFile(path) as z,tempfile.TemporaryDirectory(prefix=".inspect-",dir=path.parent) as tmp:
            entries=chapter_entries(z,mode,limits)
            count=len(entries)
            for n,info in entries:
                p=Path(tmp)/f"{n}.{mode}"
                if not audio_limits.has_space(p.parent,limits,info.file_size):
                    raise audio.AudioError("audio_disk_space")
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


def convert(path,source_mode,target,mode,bitrate,vbr,report=progress.noop,limits=None):
    limits=limits or audio_limits.current()
    with zipfile.ZipFile(path) as z,tempfile.TemporaryDirectory(prefix=".local-chapters-",dir=target.parent) as tmp:
        entries=chapter_entries(z,source_mode,limits)
        raw=zip_field(z,"metadata.json",65536)
        tags=json.loads(raw) if raw else {}
        if not isinstance(tags,dict):
            raise audio.AudioError("audio_invalid_input")
        details={"title":audio.text(tags.get("book_title")),"authors":[audio.text(tags.get("authors"),500)],
                 "narrators":[audio.text(tags.get("narrator"))],"publication_date":audio.text(tags.get("date"),40),
                 "annotation":audio.text(tags.get("description"),2000)}
        if tags.get("series"):
            details["series_list"]=[{"title":audio.text(tags["series"]),"position_label":audio.text(tags.get("series_index"),40)}]
        chapters=[]
        report("starting")
        for n,info in entries:
            p=Path(tmp)/f"{n}.{source_mode}"
            if not audio_limits.has_space(p.parent,limits,info.file_size):
                raise audio.AudioError("audio_disk_space")
            copy_chapter(z,info,p)
            _,_,data=audio.probe(p)
            title=audio.text(data.get("format",{}).get("tags",{}).get("title"))
            chapters.append((n,title,p))
        result=audio.render(chapters,details,audio.text(tags.get("source"),2048),mode,target,zip_field(z,"cover.jpg",8*1024**2),
                     report=report,bitrate=bitrate,vbr=vbr,limits=limits)
        progress.write_audio_result(target,result)


def process(path,source_mode,target,mode,bitrate,vbr,check,limits=None):
    limits=limits or audio_limits.current()
    persistent=None
    try:
        resume_cache.cache_path(target)
    except ValueError:
        pass
    else:
        try:
            persistent,attempt=resume_cache.prepare(target)
        except OSError:
            raise audio.AudioError("audio_processing_failed") from None
    context=nullcontext(str(attempt)) if persistent is not None else tempfile.TemporaryDirectory(prefix=".local-audio-",dir=target.parent)
    with context as tmp:
        root=Path(tmp)
        out=root/("result.m4b" if mode=="m4b" else "result.zip")
        event=root/"progress.json"
        env=audio_limits.child_env(limits)
        env[progress.RESULT_ENV]="1"
        env.pop(resume_cache.RENDER_ENV,None)
        if persistent is not None:
            env[resume_cache.RENDER_ENV]=str(resume_cache.private_dir(persistent/"rendered",True))
        proc=subprocess.Popen([sys.executable,"-m","server.audio_assets",str(path),source_mode,str(out),mode,str(bitrate),vbr],
                              start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env)
        deadline=time.monotonic()+limits.timeout_minutes*60
        try:
            while proc.poll() is None:
                check()
                data=progress.read_event(event)
                if data:
                    progress.update(target,data)
                if time.monotonic()>=deadline:
                    raise audio.AudioError("audio_processing_failed")
                time.sleep(.25)
            if proc.returncode:
                raise audio.AudioError({43:"audio_disk_space",44:"audio_chapter_limit",45:"audio_output_limit",46:"audio_source_limit"}.get(proc.returncode,"audio_processing_failed"))
            if not out.is_file() or not 0<out.stat().st_size<=limits.output_bytes:
                raise audio.AudioError("audio_output_limit")
            check()
            size=out.stat().st_size
            progress.capture_audio_result(target,out,Path(path).stat().st_size)
            out.replace(target)
            return size
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid,signal.SIGTERM)
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid,signal.SIGKILL)
                    proc.wait()
                except ProcessLookupError:
                    proc.wait()
            if persistent is not None:
                shutil.rmtree(attempt,ignore_errors=True)


if __name__=="__main__":
    try:
        src,source_mode,dst,mode,bitrate,vbr=sys.argv[1:]
        target=Path(dst)
        convert(Path(src),source_mode,target,mode,int(bitrate),vbr,progress.Reporter(target.parent/"progress.json"))
    except audio.AudioError as exc:
        raise SystemExit({"audio_source_limit":46,"audio_disk_space":43,"audio_chapter_limit":44,"audio_output_limit":45}.get(str(exc),1))
    except Exception:
        raise SystemExit(1)
