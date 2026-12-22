"""YouTube and SoundCloud search, and audio-only download to MP3 (LAME V0).

Songs from Spotify links are found on YouTube Music, see spotify.py."""

import logging
import queue
import re
import shutil
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
import json
import urllib.request
from urllib.parse import parse_qs, quote_plus, urlparse

import yt_dlp
from yt_dlp.utils import DownloadCancelled
from mutagen.id3 import APIC, COMM, ID3, TALB, TDRC, TIT2, TPE1, TPE2, TRCK, ID3NoHeaderError

from . import spotify
from .artwork import square_jpeg
from .config import settings
from .scanner import scanner
from .sources import is_soundcloud, is_spotify, parse_spotify_url, ssl_context

log = logging.getLogger("folio.downloader")

# Noise often found in YouTube video titles.
_NOISE = re.compile(
    r"\s*[\(\[][^\)\]]*\b(official|video|audio|lyrics?|visuali[sz]er|hd|hq|4k|mv|m/v|clip)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def clean_title(title: str) -> str:
    return re.sub(r"\s{2,}", " ", _NOISE.sub("", title)).strip(" -–—")


def clean_channel(name: str | None) -> str | None:
    if not name:
        return None
    name = re.sub(r"\s*-\s*Topic$", "", name)
    name = re.sub(r"VEVO$", "", name)
    return name.strip() or None


def safe_name(name: str, limit: int = 180) -> str:
    name = _BAD_CHARS.sub("_", name).strip().strip(".")
    return (name[:limit].rstrip() or "untitled")


def dedupe_artists(names: list[str]) -> list[str]:
    """Drop duplicates and names that are a shorter form of another (['Kevin MacLeod', 'Kevin'] -> one)."""
    names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
    keep = []
    for n in names:
        low = n.lower()
        if any(o != n and (o.lower().startswith(low + " ") or o.lower() == low) for o in names):
            continue
        keep.append(n)
    return keep


def guess_artist_title(info: dict) -> tuple[str | None, str]:
    """Best guess at (artist, title) from yt-dlp metadata."""
    title = info.get("track") or ""
    if info.get("extractor_key") == "Soundcloud":
        title = ""  # only a copy of the full title there, often "Artist - Title"
    artists = info.get("artists") or ([info["artist"]] if info.get("artist") else [])
    artist = ", ".join(dedupe_artists(artists)) or None
    if title:
        return artist or clean_channel(info.get("channel") or info.get("uploader")), title
    raw = clean_title(info.get("title") or "untitled")
    for sep in (" - ", " – ", " — ", " | "):
        if sep in raw:
            left, right = raw.split(sep, 1)
            return (artist or left.strip().lstrip("@")), right.strip()
    return artist or clean_channel(info.get("channel") or info.get("uploader")), raw


def is_url(text: str) -> bool:
    return bool(re.match(r"https?://", text.strip()))


_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def parse_youtube_url(url: str) -> tuple[str | None, str | None]:
    """(video id, playlist id) from a YouTube / YouTube Music link.

    Auto-generated mixes (list=RD...) are endless radio, not playlists, so they're dropped.
    """
    u = urlparse(url.strip())
    host = u.netloc.lower().split(":")[0]
    q = parse_qs(u.query)
    vid = None
    if host == "youtu.be" or host.endswith(".youtu.be"):
        vid = u.path.strip("/").split("/")[0]
    elif host == "youtube.com" or host.endswith(".youtube.com"):
        if u.path == "/watch":
            vid = (q.get("v") or [None])[0]
        else:
            parts = u.path.strip("/").split("/")
            if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
                vid = parts[1]
    else:
        return None, None
    if vid and not _VIDEO_ID.match(vid):
        vid = None
    playlist = (q.get("list") or [None])[0]
    if playlist and playlist.startswith("RD"):
        playlist = None
    return vid, playlist


def _result(vid: str, title: str, channel: str | None, duration=None, thumbnail=None,
            artist: str | None = None, track: str | None = None, url: str | None = None) -> dict:
    g_artist, g_title = guess_artist_title({"title": title, "channel": channel, "track": track,
                                            "artist": artist})
    return {
        "id": vid,
        "url": url or f"https://www.youtube.com/watch?v={vid}",
        "title": title,
        "guess_title": g_title,
        "guess_artist": g_artist,
        "channel": channel,
        "duration": duration,
        "thumbnail": thumbnail or f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
    }


def lookup_video(vid: str) -> dict:
    """Title, channel and thumbnail of one video, from YouTube's oEmbed endpoint.

    A full yt-dlp extraction (player download + JavaScript challenge) takes minutes on a
    Raspberry Pi; this is one small request. The download itself still uses yt-dlp.
    """
    url = f"https://www.youtube.com/watch?v={vid}"
    try:
        api = "https://www.youtube.com/oembed?format=json&url=" + quote_plus(url)
        with urllib.request.urlopen(api, timeout=15, context=ssl_context()) as r:
            data = json.load(r)
        return _result(vid, data.get("title") or url, data.get("author_name"),
                       thumbnail=data.get("thumbnail_url"))
    except Exception as e:  # private, age-restricted, or no network: still offer the download
        log.info("oEmbed lookup failed for %s: %s", vid, e)
        return _result(vid, url, None)


def _soundcloud(target: str, limit: int) -> list[dict]:
    """Songs of a SoundCloud search, song, playlist or person."""
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist", "playlistend": limit}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)
        entries = [e for e in (info["entries"] if info.get("entries") is not None else [info])
                   if e and e.get("id") and (e.get("ie_key") or e.get("extractor_key")) == "Soundcloud"]
        # playlists give little more than ids: look the songs up, 50 at a time
        bare = [str(e["id"]) for e in entries if not e.get("title") or not e.get("duration")]
        full = {}
        try:
            ie = ydl.get_info_extractor("Soundcloud")
            for i in range(0, len(bare), 50):
                ie.initialize()
                for t in ie._call_api(ie._API_V2_BASE + "tracks", None, "Reading song names",
                                      query={"ids": ",".join(bare[i:i + 50])}, headers=ie._HEADERS):
                    full[str(t["id"])] = t
        except Exception as e:  # not a public part of yt-dlp, so it may change: names from the links will do
            log.warning("SoundCloud song names not read: %s", e)
    out = []
    for e in entries:
        t = full.get(str(e["id"]), {})
        url = t.get("permalink_url") or e.get("webpage_url") or e["url"]
        title = t.get("title") or e.get("title") or url.split("?")[0].rstrip("/").split("/")[-1].replace("-", " ").capitalize()
        thumbs = e.get("thumbnails") or []
        r = _result(str(e["id"]), title, (t.get("user") or {}).get("username") or e.get("uploader"),
                    duration=t["duration"] / 1000 if t.get("duration") else e.get("duration"),
                    thumbnail=t.get("artwork_url") or (thumbs[min(4, len(thumbs) - 1)].get("url") if thumbs else None),
                    url=url)
        if "ytimg" in r["thumbnail"]:
            r["thumbnail"] = ""
        out.append(r)
    return out


def _spotify(url: str) -> list[dict]:
    return [{"id": s["id"], "url": f"https://open.spotify.com/track/{s['id']}", "title": s["title"],
             "guess_title": s["title"], "guess_artist": ", ".join(s["artists"]) or None,
             "channel": ", ".join(s["artists"]) or None, "duration": s["duration"], "thumbnail": ""}
            for s in spotify.songs(url)]


def search(query: str, source: str = "music", limit: int = 20, url_limit: int = 200) -> list[dict]:
    """Search YouTube Music songs (source='music'), YouTube videos ('video') or SoundCloud
    ('soundcloud'), or list the songs behind a link."""
    query = query.strip()
    if is_url(query) and is_spotify(query):
        return _spotify(query)
    if is_url(query) and is_soundcloud(query):
        return _soundcloud(query, url_limit)
    if source == "soundcloud" and not is_url(query):
        return _soundcloud(f"scsearch{limit}:{query}", limit)
    first_vid = None
    if is_url(query):
        vid, playlist = parse_youtube_url(query)
        if vid and not playlist:
            return [lookup_video(vid)]
        if playlist:  # album or playlist: list it, with the linked song (if any) first
            target, first_vid = f"https://www.youtube.com/playlist?list={playlist}", vid
        else:
            target = query  # channels and other pages: let yt-dlp list them
    elif source == "video":
        target = f"ytsearch{limit}:{query}"
    else:
        target = f"https://music.youtube.com/search?q={quote_plus(query)}#songs"
    opts = {
        "quiet": True, "no_warnings": True, "skip_download": True,
        "extract_flat": "in_playlist", "playlistend": url_limit if is_url(query) else limit,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)
    entries = info.get("entries") if info.get("entries") is not None else [info]
    results = []
    for e in entries:
        if not e or not e.get("id") or not _VIDEO_ID.match(e["id"]):
            continue  # skip channels/playlists inside search results
        thumbs = e.get("thumbnails") or []
        r = _result(e["id"], e.get("title") or e["id"], e.get("channel") or e.get("uploader"),
                    duration=e.get("duration"), thumbnail=thumbs[-1].get("url") if thumbs else None)
        if source != "video" and not e.get("channel"):
            r["guess_artist"] = None  # YouTube Music search gives no artist until download
        results.append(r)
    if first_vid:
        results.sort(key=lambda r: r["id"] != first_vid)
    return results


@dataclass
class Job:
    url: str
    folder: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    label: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "queued"  # queued | downloading | converting | done | skipped | stopped | error
    force: bool = False  # download even if the folder already has a song with this name
    link_id: int | None = None  # set for downloads of a linked folder's new songs
    stop: bool = False  # asked to stop; the running download ends at its next piece of data
    video_id: str | None = None
    progress: float = 0.0
    error: str | None = None
    result: str | None = None
    created: float = field(default_factory=time.time)


FINISHED = ("done", "skipped", "stopped", "error")


class Downloader:
    def __init__(self) -> None:
        self.jobs: "OrderedDict[str, Job]" = OrderedDict()
        self.queue: "queue.Queue[Job]" = queue.Queue()
        self.lock = threading.Lock()
        # (folder, normalised title) of songs being downloaded right now, so two downloads of
        # the same song into one folder (a playlist with a song twice) don't both go ahead
        self.claims: set[tuple[str, str]] = set()
        self.on_finish = None  # callback(job), set by the linked-folders module

    def start(self) -> None:
        for i in range(max(1, settings.download_workers)):
            threading.Thread(target=self._worker, name=f"download-{i}", daemon=True).start()

    def enqueue(self, url: str, folder: str, title=None, artist=None, album=None, label=None,
                force: bool = False, link_id: int | None = None, video_id: str | None = None) -> Job:
        vid = video_id or parse_youtube_url(url)[0] or parse_spotify_url(url)[1]
        with self.lock:
            # the same song already waiting for, or going into, this folder: don't add it twice
            for j in self.jobs.values():
                if ((vid and j.video_id == vid or j.url == url) and j.folder == folder
                        and j.status in ("queued", "downloading", "converting")):
                    return j
        job = Job(url=url, folder=folder, title=title or None, artist=artist or None,
                  album=album or None, label=label or title or url, force=force, link_id=link_id,
                  video_id=vid)
        with self.lock:
            self.jobs[job.id] = job
            # forget the oldest finished ones; waiting and running jobs always stay in the list
            for old in [j.id for j in self.jobs.values() if j.status in FINISHED][:max(0, len(self.jobs) - 300)]:
                del self.jobs[old]
        self.queue.put(job)
        return job

    def list(self) -> list[dict]:
        with self.lock:
            return [asdict(j) for j in reversed(self.jobs.values())]

    def clear_finished(self) -> None:
        with self.lock:
            for jid in [j.id for j in self.jobs.values() if j.status in FINISHED]:
                del self.jobs[jid]

    def stop_all(self) -> int:
        """Cancel the waiting downloads and end the running ones. A song already being converted
        is finished, since it no longer uses the network. Returns how many were stopped."""
        n = 0
        with self.lock:
            for job in self.jobs.values():
                if job.status == "queued":
                    job.status = "stopped"
                elif job.status == "downloading" and not job.stop:
                    job.stop = True
                else:
                    continue
                n += 1
        return n

    def retry(self, job_id: str) -> Job | None:
        """Try a failed or stopped download again, or download a skipped one anyway."""
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None or job.status not in ("error", "skipped", "stopped"):
                return None
            if job.status == "skipped":
                job.force = True
            job.error, job.progress, job.result, job.stop = None, 0.0, None, False
            job.status = "queued"
        self.queue.put(job)
        return job

    def _worker(self) -> None:
        while True:
            job = self.queue.get()
            with self.lock:
                if job.status != "queued":  # stopped while it was waiting
                    continue
                job.status = "downloading"
            try:
                self._run(job)
            except Exception as e:
                if job.stop:
                    log.info("download stopped: %s", job.url)
                    job.status = "stopped"
                else:
                    log.exception("download failed: %s", job.url)
                    job.status = "error"
                    job.error = _short_error(e)
            finally:
                shutil.rmtree(settings.tmp_dir / job.id, ignore_errors=True)
            if self.on_finish is not None:
                try:
                    self.on_finish(job)
                except Exception:
                    log.exception("after-download step failed")

    def _run(self, job: Job) -> None:
        tmp = settings.tmp_dir / job.id
        tmp.mkdir(parents=True, exist_ok=True)
        job.status = "downloading"

        def hook(d: dict) -> None:
            if job.stop:
                raise DownloadCancelled("stopped")
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total:
                    job.progress = round(d.get("downloaded_bytes", 0) * 100 / total, 1)
            elif d.get("status") == "finished":
                job.status, job.progress = "converting", 100.0

        opts = {
            "format": "bestaudio/best",
            "outtmpl": str(tmp / "%(id)s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "writethumbnail": True,
            "progress_hooks": [hook],
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": settings.mp3_quality,  # "0" = LAME V0, the best VBR setting
            }],
        }
        claim = song = None
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                def extract(url: str) -> dict:
                    if job.stop:
                        raise DownloadCancelled("stopped")
                    info = ydl.extract_info(url, download=False)
                    if job.stop:
                        raise DownloadCancelled("stopped")
                    return info

                # metadata first (a few seconds), so a song the folder already has is skipped
                # before its audio is downloaded
                if is_spotify(job.url):
                    song = spotify.track(job.url)
                    g_artist, g_title = ", ".join(song["artists"]) or None, song["title"]
                else:
                    info = extract(job.url)
                    job.video_id = info.get("id") or job.video_id
                    g_artist, g_title = guess_artist_title(info)
                title = job.title or g_title
                artist = job.artist or g_artist
                job.label = f"{artist} - {title}" if artist else title
                if not job.force:
                    claim = self._claim(job, title)
                    if claim is None:
                        return
                if song:
                    info = spotify.find(song, search, extract)
                if is_soundcloud(job.url) and "preview" in (info.get("format_id") or ""):
                    raise RuntimeError("SoundCloud only gives a 30-second preview of this song (it needs SoundCloud Go+)")
                ydl.process_ie_result(info, download=True)
        finally:
            if claim is not None:
                with self.lock:
                    self.claims.discard(claim)

        mp3 = tmp / f"{info['id']}.mp3"
        if not mp3.exists():
            raise RuntimeError("conversion to MP3 failed")

        album = job.album or info.get("album")
        year = (song or {}).get("year") or info.get("release_year") or (info.get("upload_date") or "")[:4] or None
        self._tag(mp3, tmp, title=title, artist=artist, album=album, year=year,
                  track=info.get("track_number"), source=info.get("webpage_url") or job.url)

        dest_dir = resolve_folder(job.folder)
        dest_dir.mkdir(parents=True, exist_ok=True)
        base = safe_name(f"{artist} - {title}" if artist else title)
        dest = dest_dir / f"{base}.mp3"
        n = 2
        while dest.exists():
            dest = dest_dir / f"{base} ({n}).mp3"
            n += 1
        with scanner.lock:
            shutil.move(str(mp3), dest)
        job.result = dest.relative_to(settings.music_dir).as_posix()
        job.status = "done"
        scanner.request()

    def _claim(self, job: Job, title: str) -> tuple[str, str] | None:
        """Skip the job if its folder already has (or is getting) a song with this title;
        otherwise reserve the title until the download finishes."""
        from .names import folder_titles, norm

        key = (job.folder, norm(title))
        dest_dir = resolve_folder(job.folder)
        rel = dest_dir.relative_to(settings.music_dir).as_posix() if dest_dir != settings.music_dir else ""
        if key[1] and key[1] in folder_titles(dest_dir, rel):
            job.status, job.result = "skipped", "already in this folder"
            return None
        with self.lock:
            if key[1] and key in self.claims:
                job.status, job.result = "skipped", "already being downloaded into this folder"
                return None
            self.claims.add(key)
        return key

    @staticmethod
    def _tag(mp3: Path, tmp: Path, *, title, artist, album, year, track, source) -> None:
        try:
            tags = ID3(mp3)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(TIT2(encoding=3, text=title))
        if artist:
            tags.add(TPE1(encoding=3, text=artist))
            tags.add(TPE2(encoding=3, text=artist))
        if album:
            tags.add(TALB(encoding=3, text=album))
        if year:
            tags.add(TDRC(encoding=3, text=str(year)))
        if track:
            tags.add(TRCK(encoding=3, text=str(track)))
        tags.add(COMM(encoding=3, lang="eng", desc="source", text=source))
        thumb = next((p for p in tmp.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")), None)
        if thumb is not None:
            try:
                tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=square_jpeg(thumb)))
            except Exception as e:
                log.warning("could not embed cover: %s", e)
        tags.save(mp3, v2_version=3)  # ID3v2.3 is the most widely supported


def resolve_folder(rel: str) -> Path:
    root = settings.music_dir
    p = (root / (rel or "").strip("/")).resolve()
    if p != root and root not in p.parents:
        raise ValueError("folder is outside the music library")
    if any(part.startswith(".") for part in p.relative_to(root).parts):
        raise ValueError("hidden folders are not allowed")
    return p


def _short_error(e: Exception) -> str:
    msg = str(e).replace("ERROR: ", "")
    return msg[:300]


downloader = Downloader()
