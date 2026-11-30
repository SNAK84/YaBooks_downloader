"""Persistent named presets for supported direct downloads."""
import json
import sqlite3
from contextlib import closing
from typing import Literal
from pydantic import BaseModel, Field, model_validator


class Profile(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    name: str = Field(min_length=1, max_length=100)
    format: Literal["epub", "cbz"]
    skip_completed: bool = True


class Settings(BaseModel):
    items: list[Profile] = Field(max_length=30)
    default_id: str | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def validate_items(self):
        ids = {p.id for p in self.items}
        names = {p.name.strip().casefold() for p in self.items}
        if len(ids) != len(self.items) or len(names) != len(self.items) or "" in names:
            raise ValueError("Duplicate or empty profile")
        if self.default_id is not None and self.default_id not in ids:
            raise ValueError("Unknown default profile")
        for p in self.items:
            p.name = p.name.strip()
        return self


def seed(db):
    default = Settings(items=[Profile(id="epub", name="Электронная книга (EPUB)", format="epub"),
                              Profile(id="cbz", name="Комикс (CBZ)", format="cbz")], default_id="epub")
    db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", ("download_profiles", default.model_dump_json()))


def load(path):
    with closing(sqlite3.connect(path, timeout=5)) as db:
        row = db.execute("SELECT value FROM metadata WHERE key='download_profiles'").fetchone()
    return Settings.model_validate_json(row[0])


def save(path, settings):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", ("download_profiles", settings.model_dump_json()))
    return settings


class AudioProfile(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    name: str = Field(min_length=1,max_length=100)
    format: Literal["m4a","mp3","m4b"] = "m4a"
    audio_quality: Literal["max","min"] = "max"
    audio_bitrate: Literal[0,64,96,128,160,192,256,320] = 0
    audio_vbr: Literal["off","highest","high","balanced","compact","smallest"] = "off"

    @model_validator(mode="after")
    def check_options(self):
        self.name=self.name.strip()
        if not self.name or (self.audio_bitrate and self.audio_vbr!="off"):
            raise ValueError("Invalid audio profile")
        return self


class AudioSettings(BaseModel):
    items: list[AudioProfile] = Field(max_length=30)
    default_id: str | None = Field(default=None,max_length=40)

    @model_validator(mode="after")
    def unique(self):
        if len({p.id for p in self.items})!=len(self.items) or len({p.name.casefold() for p in self.items})!=len(self.items):
            raise ValueError("Duplicate audio profile")
        if self.default_id is not None and self.default_id not in {p.id for p in self.items}:
            raise ValueError("Unknown default audio profile")
        return self


def load_audio(path):
    with closing(sqlite3.connect(path,timeout=5)) as db:
        row=db.execute("SELECT value FROM metadata WHERE key='audio_profiles'").fetchone()
    if row:
        return AudioSettings.model_validate_json(row[0])
    return AudioSettings(items=[AudioProfile(id="original",name="M4A — исходное качество"),
                                AudioProfile(id="mp3-vbr",name="MP3 — сбалансированный VBR",format="mp3",audio_vbr="balanced"),
                                AudioProfile(id="compact",name="M4A — компактный VBR",audio_vbr="compact")], default_id="original")


def save_audio(path,settings):
    with closing(sqlite3.connect(path,timeout=5)) as db,db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",("audio_profiles",settings.model_dump_json()))
    return settings
