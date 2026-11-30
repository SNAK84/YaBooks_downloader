"""Live job progress and display-only saved audio cache statistics."""
import json
import os
import threading
import time
from pathlib import Path

STAGES=frozenset(("starting","metadata","chapters","downloading","cover","processing","packaging","validating"))
FIELDS=("chapters_done","chapters_total","chapter","bytes_done","file_bytes","file_total","rate","reused_chapters","network_done","network_total","processing_workers","processing_requested","processing_limit","resumed_bytes")
LOCK=threading.Lock()
ACTIVE={}
CLOCKS={}
RESULTS={}
RESULT_ENV="YABOOKS_AUDIO_RESULT_REPORT"


def is_active(path):
    with LOCK:
        return str(path) in ACTIVE


def clean(data):
    if not isinstance(data,dict) or data.get("stage") not in STAGES:
        return None
    result={"stage":data["stage"]}
    title=data.get("title")
    if isinstance(title,str) and title:
        result["title"]="".join(ch for ch in title if ch.isprintable())[:300]
    for key in FIELDS:
        value=data.get(key)
        if type(value) is int and 0<=value<=2**53-1:
            result[key]=value
    for done,total in (("chapters_done","chapters_total"),("chapter","chapters_total"),("file_bytes","file_total")):
        if result.get(total,0) and result.get(done,0)>result[total]:
            result.pop(total,None)
    return result


def begin(path):
    with LOCK:
        RESULTS.pop(str(path),None)
        ACTIVE[str(path)]={"stage":"starting"}
        CLOCKS[str(path)]={"started":time.monotonic(),"stage":"starting","base":0.0}


def update(path,data):
    data=clean(data)
    if data:
        with LOCK:
            if str(path) in ACTIVE:
                old=ACTIVE[str(path)]
                if old.get("title") and not data.get("title"):
                    data["title"]=old["title"]
                clock=CLOCKS[str(path)]
                if clock["stage"]!=data["stage"]:
                    CLOCKS[str(path)]={"started":time.monotonic(),"stage":data["stage"],"base":fraction(data)}
                ACTIVE[str(path)]=data


def end(path):
    with LOCK:
        ACTIVE.pop(str(path),None)
        CLOCKS.pop(str(path),None)
        RESULTS.pop(str(path),None)


def write_audio_result(target,data):
    if os.environ.get(RESULT_ENV)!="1" or not isinstance(data,dict):
        return
    path=Path(target).parent/"audio-result.json"
    try:
        path.write_text(json.dumps(data,allow_nan=False),encoding="utf-8")
    except (OSError,ValueError,TypeError):
        pass


def capture_audio_result(target,out,source_file_bytes=None):
    from server import resume_cache
    try:
        data=resume_cache.read_record(Path(out).parent/"audio-result.json")
        if data.get("result_bytes")!=Path(out).stat().st_size:
            return
        if source_file_bytes is not None:
            data["source_file_bytes"]=source_file_bytes
        if not all(type(data.get(k)) is int and data[k]>0 for k in ("source_audio_bytes","result_bytes","chapters")):
            return
        if not all(isinstance(data.get(k),dict) for k in ("source","result")):
            return
        with LOCK:
            if str(target) in ACTIVE:
                RESULTS[str(target)]=data
    except (OSError,ValueError,TypeError):
        pass


def audio_result(path):
    with LOCK:
        return RESULTS.get(str(path))


def fraction(data):
    stage=data["stage"]
    if stage=="downloading":
        if "network_total" in data:
            total=data["network_total"]
            done=data.get("network_done",0)
        else:
            total=data.get("chapters_total",0)
            done=data.get("chapters_done",0)
        if total:
            sub=0
            if data.get("file_total"):
                sub=min(1,data.get("file_bytes",0)/data["file_total"])
            return min(1,(done+sub)/total)
        if data.get("file_total"):
            return min(1,data.get("file_bytes",0)/data["file_total"])
    if stage=="processing" and data.get("chapters_total"):
        return min(1,data.get("chapters_done",0)/data["chapters_total"])
    return 0.0


def attach(db_path,job):
    try:
        job["audio_result"]=json.loads(job.get("audio_result") or "null")
    except (ValueError,TypeError):
        job["audio_result"]=None
    if job["status"] in ("paused","failed","queued"):
        from server import storage, resume_cache
        if resume_cache.persistent_job(job) and job.get("work_dir") and not job.get("restart_pending"):
            try:
                path=storage.work_file(db_path,job)
                saved=resume_cache.saved_progress(path,rendered=True)
                if (saved is None or "chapters_total" not in saved) and not job.get("source_job_id"):
                    saved=resume_cache.saved_progress(path)
                if saved is not None:
                    job["progress"]=saved
            except (OSError,ValueError,storage.StorageError):
                pass
    if job["status"]=="running":
        from server import storage
        try:
            path=storage.work_file(db_path,job)
        except storage.StorageError:
            job["progress"]={"stage":"starting"}
            return job
        with LOCK:
            data=dict(ACTIVE.get(str(path),{"stage":"starting"}))
            clock=CLOCKS.get(str(path))
            if clock:
                elapsed=max(0,time.monotonic()-clock["started"])
                data["stage_elapsed_seconds"]=int(elapsed)
                done=fraction(data)
                delta=done-clock["base"]
                if data["stage"] in ("downloading","processing") and elapsed>=3 and delta>=.005 and done<1:
                    eta=elapsed*(1-done)/delta
                    if 0<=eta<=7*86400:
                        data["stage_eta_seconds"]=int(eta+.5)
                elif done>=1:
                    data["stage_eta_seconds"]=0
            job["progress"]=data
    return job


def read_event(path):
    try:
        with path.open("rb") as f:
            raw=f.read(4097)
        if len(raw)<=4096:
            return clean(json.loads(raw))
    except (OSError,ValueError,TypeError):
        pass
    return None


class Reporter:
    """Atomic bounded snapshots from child process, at most once per second
    during byte transfer. Stage and chapter boundaries are immediate."""
    def __init__(self,path):
        self.path=Path(path)
        self.last=0
        self.title=""

    def __call__(self,stage,force=True,**fields):
        now=time.monotonic()
        if not force and now-self.last<1:
            return
        if fields.get("title"):
            self.title=fields["title"]
        if self.title:
            fields["title"]=self.title
        data=clean({"stage":stage,**fields})
        if data is None:
            return
        temp=self.path.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps(data),encoding="utf-8")
            os.replace(temp,self.path)
            self.last=now
        except OSError:
            pass


def noop(*args,**kwargs):
    pass
