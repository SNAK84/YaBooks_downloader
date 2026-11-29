"""Local audio formatting. No network access."""
import asyncio
import json
import shutil
import tempfile
from pathlib import Path


async def run_tool(*args):
    process = await asyncio.create_subprocess_exec(
        *map(str, args), stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode != 0:
        raise RuntimeError(stderr.decode(errors="replace")[-1500:])
    return stdout


async def probe_audio(path):
    data = json.loads(await run_tool(
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name:format=duration",
        "-of", "json", path,
    ))
    streams = data.get("streams", [])
    duration = float(data.get("format", {}).get("duration", 0))
    if not streams or not duration > 0:
        raise ValueError(f"Invalid audio: {path.name}")
    return streams[0]["codec_name"], duration


async def make_cover(data, directory):
    if not data:
        return None
    source = directory / "cover-source"
    target = directory / "cover.jpg"
    source.write_bytes(data)
    try:
        await run_tool(
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", source,
            "-vf", "scale=512:512:force_original_aspect_ratio=decrease,pad=512:512:(ow-iw)/2:(oh-ih)/2",
            "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2", target,
        )
        return target
    finally:
        source.unlink(missing_ok=True)


async def export_chapters(audio_files, chapters, output_dir, cover_data, metadata, mode):
    """Publish a complete directory atomically; never replace an existing book."""
    if mode not in ("m4a", "mp3") or not audio_files or len(audio_files) != len(chapters):
        raise ValueError("Invalid format or incomplete chapter list")
    output_dir = Path(output_dir)
    if output_dir.exists():
        raise FileExistsError(output_dir)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".chapters-", dir=output_dir.parent))
    try:
        cover = await make_cover(cover_data, staging)
        ordered = sorted(zip(audio_files, chapters), key=lambda pair: pair[1]["number"])
        numbers = [chapter["number"] for _, chapter in ordered]
        if len(set(numbers)) != len(numbers):
            raise ValueError("Duplicate chapter numbers")
        width = max(2, len(str(len(ordered))))
        author = ", ".join(metadata.get("authors") or [])
        narrator = ", ".join(metadata.get("narrators") or [])
        book = metadata.get("title") or output_dir.name
        date = metadata.get("publication_date")
        year = str(date)[:4] if isinstance(date, str) and date[:4].isdigit() else ""
        series_list = metadata.get("series_list") or []
        series = series_list[0] if series_list else {}
        for index, (source, chapter) in enumerate(ordered, 1):
            codec, duration = await probe_audio(source)
            if mode == "m4a" and codec != "aac":
                raise ValueError(f"M4A copy requires AAC; found {codec}")
            target = staging / f"{index:0{width}d}.{mode}"
            cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", source]
            if cover:
                cmd += ["-i", cover]
            cmd += ["-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1"]
            if cover:
                cmd += ["-map", "1:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
            cmd += ["-c:a", "copy"] if mode == "m4a" else ["-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3"]
            tags = {
                "title": chapter.get("title") or f"Глава {index}",
                "album": book, "artist": author, "album_artist": author,
                "composer": narrator, "date": year,
                "track": f"{index}/{len(ordered)}", "genre": "Audiobook",
                "grouping": series.get("title", ""),
                "comment": f"Серия: {series.get('title', '')}; номер: {series.get('position_label', '')}; чтец: {narrator}",
            }
            for key, value in tags.items():
                if value:
                    cmd += ["-metadata", f"{key}={value}"]
            await run_tool(*cmd, target)
            output_codec, output_duration = await probe_audio(target)
            if output_codec != ("aac" if mode == "m4a" else "mp3") or abs(duration - output_duration) > 1:
                raise ValueError(f"Invalid output: {target.name}")
        if output_dir.exists():
            raise FileExistsError(output_dir)
        staging.rename(output_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
