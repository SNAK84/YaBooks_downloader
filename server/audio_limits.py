"""Persistent audio limits and per-job snapshots for child processes."""
import os
import shutil
import sqlite3
from contextlib import closing
from pydantic import BaseModel, Field

MIB=1024**2
ENV="YABOOKS_JOB_AUDIO_LIMITS"


class AudioLimits(BaseModel):
    source_mib:int=Field(default=16384,ge=64,le=131072,strict=True)
    output_mib:int=Field(default=16384,ge=64,le=131072,strict=True)
    chapter_mib:int=Field(default=1024,ge=16,le=16384,strict=True)
    chapters:int=Field(default=2000,ge=1,le=10000,strict=True)
    timeout_minutes:int=Field(default=720,ge=5,le=4320,strict=True)
    reserve_mib:int=Field(default=1024,ge=256,le=1048576,strict=True)
    processing_workers:int=Field(default=1,ge=1,le=8,strict=True)

    @property
    def source_bytes(self): return self.source_mib*MIB
    @property
    def output_bytes(self): return self.output_mib*MIB
    @property
    def chapter_bytes(self): return self.chapter_mib*MIB


def load(path):
    with closing(sqlite3.connect(path,timeout=5)) as db:
        row=db.execute("SELECT value FROM metadata WHERE key='audio_limits'").fetchone()
    return AudioLimits.model_validate_json(row[0]) if row else AudioLimits()


def save(path,settings):
    with closing(sqlite3.connect(path,timeout=5)) as db,db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",("audio_limits",settings.model_dump_json()))
    return settings


def current():
    value=os.environ.get(ENV)
    return AudioLimits.model_validate_json(value) if value else AudioLimits()


def child_env(settings):
    return {**os.environ,ENV:settings.model_dump_json()}


def has_space(path,settings,extra=0):
    return shutil.disk_usage(path).free>=settings.reserve_mib*MIB+max(0,extra)


def available_cpus():
    try:
        return max(1,len(os.sched_getaffinity(0)))
    except (AttributeError,OSError):
        return max(1,os.cpu_count() or 1)


def inspection_limits(settings=None):
    settings=settings or current()
    return AudioLimits(source_mib=131072,output_mib=131072,chapter_mib=16384,chapters=10000,reserve_mib=settings.reserve_mib)
