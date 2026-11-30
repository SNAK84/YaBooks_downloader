"""Bounded local formatting of ordinary, authorized audio files."""
import io
import hashlib
import os
import shutil
import json
import math
import subprocess
import tempfile
import warnings
import zipfile
import threading
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path
from PIL import Image, ImageOps
from server import metadata, audio_limits, resume_cache

FORMATS=("m4a","mp3","m4b")
VBR_QUALITY={"highest":("0","2"),"high":("2","1.5"),"balanced":("4","1"),"compact":("6","0.7"),"smallest":("8","0.5")}


class AudioError(Exception):
    pass


def run(args,timeout=300):
    try:
        return subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              check=True,timeout=timeout).stdout
    except (OSError,subprocess.SubprocessError):
        raise AudioError("audio_processing_failed") from None


def probe(path):
    try:
        data=json.loads(run(["ffprobe","-v","error","-protocol_whitelist","file,pipe",
            "-show_entries","stream=codec_type,codec_name,codec_tag_string,sample_rate,channels,bit_rate:format=duration:format_tags:chapter=start_time,end_time",
            "-of","json",str(path)],30))
        streams=[s for s in data.get("streams",[]) if s.get("codec_type")=="audio"]
        if len(streams)!=1 or streams[0].get("codec_name") not in ("aac","mp3") or streams[0].get("codec_tag_string")=="enca":
            raise ValueError()
        duration=float(data["format"]["duration"])
        if not math.isfinite(duration) or not 0<duration<=7*86400:
            raise ValueError()
        return streams[0],duration,data
    except (ValueError,KeyError,TypeError):
        raise AudioError("audio_invalid_input") from None


def text(value,limit=300):
    return metadata.clean(value,limit)


def book_tags(details,source):
    def joined(key):
        raw=details.get(key,[])
        return ", ".join(dict.fromkeys(text(x) for x in raw[:30] if text(x))) if isinstance(raw,list) else ""
    series=details.get("series_list")
    s=series[0] if isinstance(series,list) and len(series)==1 and isinstance(series[0],dict) else {}
    index=s.get("position_label","")
    return {"book_title":text(details.get("title")),"authors":joined("authors"),
            "narrator":joined("narrators"),"series":text(s.get("title")),
            "series_index":text(str(index),40) if isinstance(index,(str,int,float)) and not isinstance(index,bool) else "",
            "date":text(details.get("publication_date"),40),"description":text(details.get("annotation"),2000),
            "source":source}


def cover_jpeg(raw):
    if not raw or len(raw)>8*1024**2:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error",Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw),formats=["JPEG","PNG","WEBP"]) as im:
                if im.width*im.height>16_000_000:
                    return None
                im=ImageOps.exif_transpose(im).convert("RGBA")
                im.thumbnail((512,512),Image.Resampling.LANCZOS)
                bg=Image.new("RGB",(512,512),"white")
                bg.paste(im,((512-im.width)//2,(512-im.height)//2),im.getchannel("A"))
                out=io.BytesIO()
                bg.save(out,format="JPEG",quality=92)
                return out.getvalue()
    except Exception:
        return None


def ffmeta(value):
    return str(value).replace("\\","\\\\").replace("=","\\=").replace(";","\\;").replace("#","\\#").replace("\n"," ").replace("\r"," ")


def args_tags(tags,title,track=None):
    result=[]
    data={"title":title,"album":tags["book_title"],"artist":tags["authors"],"album_artist":tags["authors"],
          "composer":tags["narrator"],"grouping":tags["series"],"date":tags["date"],"genre":"Audiobook",
          "comment":"; ".join(x for x in ("Чтец: "+tags["narrator"] if tags["narrator"] else "",
              "Серия: "+tags["series"] if tags["series"] else "", "Номер: "+tags["series_index"] if tags["series_index"] else "",
              tags["source"]) if x)}
    if track:
        data["track"]=track
    for k,v in data.items():
        if v:
            result+=["-metadata",k+"="+v]
    return result


def encoding_args(mode,codec,bitrate=0,vbr="off"):
    if (mode not in FORMATS or bitrate not in (0,64,96,128,160,192,256,320)
            or vbr not in ("off",*VBR_QUALITY) or (bitrate and vbr!="off")):
        raise AudioError("audio_invalid_input")
    encoder="libmp3lame" if mode=="mp3" else "aac"
    compatible="mp3" if mode=="mp3" else "aac"
    if vbr!="off":
        args=["-c:a",encoder,"-q:a",VBR_QUALITY[vbr][0 if mode=="mp3" else 1]]
    elif mode!="m4b" and codec==compatible and not bitrate:
        args=["-c:a","copy"]
    else:
        args=["-c:a",encoder,"-b:a",str(bitrate or 128)+"k"]
    if mode=="m4b":
        args+=["-ar","44100","-ac","2"]
    if mode=="mp3":
        args+=["-id3v2_version","3"]
    return args


def stream_stats(streams):
    seconds=sum(duration for _,duration in streams)
    rates=[]
    for stream,duration in streams:
        try:
            rate=int(stream.get("bit_rate",0))
        except (ValueError,TypeError):
            rate=0
        if rate>0:
            rates.append((rate,duration))
    return {"codecs":sorted({s["codec_name"] for s,_ in streams}),
            "average_kbps":round(sum(rate*d for rate,d in rates)/seconds/1000,1)
                if seconds and len(rates)==len(streams) else None,
            "duration_seconds":round(seconds,2)}


def effective_workers(limits,path,count,chapter_sizes=None):
    """Estimate concurrent scratch space from chapters, not the entire book.

    The estimate is a scheduling heuristic, not a codec output guarantee.
    Retain the output limit, reserve checks and duration verification in render.
    """
    workers=max(1,min(limits.processing_workers,audio_limits.available_cpus(),count))
    if chapter_sizes is None:
        # A caller without the chapter list gets the configured per-chapter bound.
        budgets=[min(limits.output_bytes,limits.chapter_bytes+8*1024**2)]*workers
    else:
        budgets=sorted((min(limits.output_bytes,4*size+8*1024**2)
                        for size in chapter_sizes),reverse=True)[:workers]
    while workers>1 and not audio_limits.has_space(path,limits,2*sum(budgets[:workers])):
        workers-=1
    return workers


def render(chapters,details,source,mode,target,cover=None,report=lambda *a,**kw:None,bitrate=0,vbr="off",limits=None):
    """chapters: ordered (number, title, local path). No network access."""
    limits=limits or audio_limits.current()
    encoding_args(mode,"",bitrate,vbr)
    if mode not in FORMATS or not 0<len(chapters)<=limits.chapters:
        raise AudioError("audio_incomplete")
    chapters=sorted(chapters,key=lambda x:x[0])
    if [n for n,_,_ in chapters]!=list(range(1,len(chapters)+1)):
        raise AudioError("audio_incomplete")
    sizes=[p.stat().st_size for _,_,p in chapters]
    if any(n>limits.chapter_bytes for n in sizes):
        raise AudioError("audio_chapter_limit")
    if sum(sizes)>limits.source_bytes:
        raise AudioError("audio_source_limit")
    if not audio_limits.has_space(target.parent,limits):
        raise AudioError("audio_disk_space")
    tags=book_tags(details,source)
    cache_dir=os.environ.get(resume_cache.RENDER_ENV)
    try:
        cache=resume_cache.Cache(cache_dir) if cache_dir else None
        if cache:
            cache.record_total(len(chapters))
    except (OSError,ValueError):
        raise AudioError("audio_processing_failed") from None
    with tempfile.TemporaryDirectory(prefix=".audio-",dir=target.parent) as tmp:
        root=Path(tmp)
        jpg=cover_jpeg(cover)
        coverpath=root/"cover.jpg"
        if jpg:
            coverpath.write_bytes(jpg)
        outputs=[]
        cover_sha=hashlib.sha256(jpg or b'').hexdigest()
        output_bytes=0
        durations=[]
        input_streams=[]
        output_streams=[]
        width=max(2,len(str(len(chapters))))
        cpu_workers=min(limits.processing_workers,audio_limits.available_cpus(),len(chapters))
        workers=effective_workers(limits,root,len(chapters),sizes)
        worker_limit=1 if workers<cpu_workers else 2 if cpu_workers<min(limits.processing_workers,len(chapters)) else 3 if len(chapters)<limits.processing_workers else 0
        budget_lock=threading.Lock()
        # Each chapter uses its own files and cache marker. Only the aggregate
        # output budget is shared. Reporting and final ordering stay on the
        # coordinator thread.
        def process_chapter(chapter):
            nonlocal output_bytes
            number,title,path=chapter
            if not audio_limits.has_space(root,limits):
                raise AudioError("audio_disk_space")
            stream,duration,_=probe(path)
            ext="m4a" if mode=="m4b" else mode
            out=root/f"{number:0{width}d}.{ext}"
            cmd=["ffmpeg","-nostdin","-v","error","-y","-protocol_whitelist","file,pipe","-i",str(path)]
            if jpg and mode!="m4b":
                cmd+=["-i",str(coverpath)]
            cmd+=["-map","0:a:0","-map_metadata","-1","-map_chapters","-1"]
            if jpg and mode!="m4b":
                cmd+=["-map","1:v:0","-c:v","copy","-disposition:v:0","attached_pic"]
            encoding=encoding_args(mode,stream["codec_name"],bitrate,vbr)
            cmd+=encoding
            if workers>1:
                if "copy" not in encoding:
                    cmd+=["-threads:a","1"]
                cmd+=["-fs",str(limits.output_bytes)]
            cmd+=args_tags(tags,text(title) or f"Глава {number}",f"{number}/{len(chapters)}")
            hit=None
            if cache:
                try:
                    input_size,input_sha=resume_cache.digest(path)
                    # Bind to input bytes, selected output settings, tags and cover.
                    # Version the rendering recipe so future changes invalidate it.
                    identity=json.dumps(["render-v1",input_size,input_sha,number,len(chapters),
                        mode,bitrate,vbr,text(title),tags,cover_sha],sort_keys=True,ensure_ascii=True,separators=(",",":"))
                    key=hashlib.sha256(identity.encode()).hexdigest()
                    hit=cache.get(number,"."+ext,key)
                    if hit:
                        try:
                            result_stream,actual,_=probe(hit[0])
                            if abs(actual-duration)>1.0:
                                hit=None
                        except AudioError:
                            hit=None
                except (OSError,ValueError):
                    raise AudioError("audio_processing_failed") from None
            if not hit:
                if cache:
                    cache.begin(number,"."+ext)
                run(cmd+[str(out)])
                result_stream,actual,_=probe(out)
                if abs(actual-duration)>1.0:
                    raise AudioError("audio_duration_mismatch")
                size=out.stat().st_size
                with budget_lock:
                    if size+output_bytes>limits.output_bytes:
                        raise AudioError("audio_output_limit")
                    output_bytes+=size
                if cache:
                    saved=cache.commit(number,"."+ext,key,out,size)
                else:
                    saved=out
            else:
                saved=hit[0]
                with budget_lock:
                    size=saved.stat().st_size
                    if size+output_bytes>limits.output_bytes:
                        raise AudioError("audio_output_limit")
                    output_bytes+=size
            if saved!=out:
                try:
                    os.link(saved,out)
                except OSError:
                    if not audio_limits.has_space(root,limits,saved.stat().st_size):
                        raise AudioError("audio_disk_space")
                    shutil.copyfile(saved,out)
            if not audio_limits.has_space(root,limits):
                raise AudioError("audio_disk_space")
            return number,out,(stream,duration),(result_stream,actual),bool(hit)

        completed={}
        reused=0
        def emit(chapter=None):
            fields={"chapters_done":len(completed),"chapters_total":len(chapters),
                    "processing_workers":workers,"processing_requested":limits.processing_workers,
                    "processing_limit":worker_limit,"reused_chapters":reused}
            if chapter is not None:
                fields["chapter"]=chapter
            report("processing",**fields)

        def collect(result):
            nonlocal reused
            number,out,source_stream,result_stream,hit=result
            completed[number]=(out,source_stream,result_stream)
            reused+=int(hit)
            emit()

        if workers==1:
            for chapter in chapters:
                emit(chapter[0])
                collect(process_chapter(chapter))
        else:
            emit()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                remaining=iter(chapters)
                pending=set()
                def submit_one():
                    chapter=next(remaining,None)
                    if chapter is not None:
                        pending.add(pool.submit(process_chapter,chapter))
                for _ in range(workers):
                    submit_one()
                try:
                    while pending:
                        finished,pending=wait(pending,return_when=FIRST_COMPLETED)
                        for future in finished:
                            collect(future.result())
                        for _ in finished:
                            submit_one()
                except BaseException:
                    for future in pending:
                        future.cancel()
                    raise
        for number in sorted(completed):
            out,source_stream,result_stream=completed[number]
            outputs.append(out)
            input_streams.append(source_stream)
            output_streams.append(result_stream)
            durations.append(result_stream[1])
        report("packaging",chapters_done=len(outputs),chapters_total=len(chapters))
        if not audio_limits.has_space(root,limits,output_bytes+(len(outputs)+2)*4096+8*1024**2):
            raise AudioError("audio_disk_space")
        if mode=="m4b":
            listing=root/"concat.txt"
            listing.write_text("".join("file '"+p.name+"'\n" for p in outputs),encoding="utf-8")
            chapters_file=root/"chapters.txt"
            lines=[";FFMETADATA1"]
            pos=0
            for (number,title,_),duration in zip(chapters,durations):
                end=pos+round(duration*1000)
                lines+=["[CHAPTER]","TIMEBASE=1/1000",f"START={pos}",f"END={end}","title="+ffmeta(text(title) or f"Глава {number}")]
                pos=end
            chapters_file.write_text("\n".join(lines)+"\n",encoding="utf-8")
            cmd=["ffmpeg","-nostdin","-v","error","-y","-protocol_whitelist","file,pipe","-f","concat","-safe","1",
                 "-i",str(listing),"-f","ffmetadata","-i",str(chapters_file)]
            if jpg:
                cmd+=["-i",str(coverpath)]
            cmd+=["-map","0:a:0","-map_metadata","-1","-map_chapters","1","-c:a","copy"]
            if jpg:
                cmd+=["-map","2:v:0","-c:v","copy","-disposition:v:0","attached_pic"]
            cmd+=args_tags(tags,tags["book_title"])
            run(cmd+["-f","mp4",str(target)],600)
            result_stream,duration,data=probe(target)
            output_streams=[(result_stream,duration)]
            if len(data.get("chapters",[]))!=len(chapters) or abs(duration-sum(durations))>max(1.0,len(chapters)*.1):
                raise AudioError("audio_duration_mismatch")
        else:
            with zipfile.ZipFile(target,"x",compression=zipfile.ZIP_STORED,allowZip64=True) as z:
                for p in outputs:
                    z.write(p,p.name)
                if jpg:
                    z.write(coverpath,"cover.jpg")
                z.writestr("metadata.json",json.dumps(tags,ensure_ascii=False))
        if not 0<target.stat().st_size<=limits.output_bytes:
            raise AudioError("audio_output_limit")
        return {"source_audio_bytes":sum(sizes),"result_bytes":target.stat().st_size,
                "chapters":len(chapters),"source":stream_stats(input_streams),
                "result":stream_stats(output_streams)}


def read_tags(path,mode):
    blank={"book_title":"","authors":"","series":"","series_index":""}
    try:
        if mode=="m4b":
            _,_,data=probe(path)
            tags=data["format"].get("tags",{})
            blank.update(book_title=text(tags.get("album") or tags.get("title")),authors=text(tags.get("artist"),500),
                         series=text(tags.get("grouping")))
            comment=tags.get("comment","")
            for part in comment.split("; "):
                if part.startswith("Номер: "):
                    blank["series_index"]=text(part[7:],40)
        else:
            with zipfile.ZipFile(path) as z:
                if z.getinfo("metadata.json").file_size>65536:
                    return blank
                data=json.loads(z.read("metadata.json"))
                blank.update({k:text(data.get(k),500 if k=="authors" else 300) for k in blank})
    except Exception:
        pass
    return blank


def validate(path,mode,check,limits=None):
    limits=limits or audio_limits.current()
    if not 0<path.stat().st_size<=limits.output_bytes:
        raise AudioError("audio_output_limit")
    if mode=="m4b":
        probe(path)
    else:
        with zipfile.ZipFile(path) as z:
            names=z.namelist()
            chapters=[n for n in names if n.endswith("."+mode)]
            if not 0<len(chapters)<=limits.chapters or len(set(names))!=len(names) or any("/" in n or "\\" in n or n not in chapters+["cover.jpg","metadata.json"] for n in names):
                raise AudioError("audio_incomplete")
            if sum(i.file_size for i in z.infolist())>limits.output_bytes or any(i.flag_bits&1 for i in z.infolist()):
                raise AudioError("audio_invalid_input")
            for info in z.infolist():
                check()
                with z.open(info) as f:
                    while f.read(65536):
                        check()
