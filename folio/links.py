"""Folders linked to a YouTube, SoundCloud or Spotify list of songs; "check" lists what's new.

A check downloads nothing: it returns the new songs, and download() queues the chosen ones.
There is no timer; a check runs only when it's asked for.

What counts as new: a video this folder's link has never downloaded (or skipped) before, and
whose title isn't already in the folder. Remembering the videos means a song you delete from
the folder isn't offered again on the next check.
"""

import json
import logging
from urllib.parse import urlparse

from . import db
from .downloader import Job, downloader, parse_youtube_url, resolve_folder, search
from .names import folder_titles, norm
from .sources import is_youtube, parse_spotify_url, soundcloud_list

log = logging.getLogger("folio.links")

MAX_ENTRIES = 1000  # songs read from one link per check


def get(folder: str) -> dict | None:
    r = db.conn().execute("SELECT * FROM folder_links WHERE folder = ?", (folder,)).fetchone()
    return _row(r) if r else None


def all_links() -> list[dict]:
    return [_row(r) for r in db.conn().execute("SELECT * FROM folder_links ORDER BY folder")]


def _row(r) -> dict:
    return {"id": r["id"], "folder": r["folder"], "url": r["url"], "last_check": r["last_check"],
            "last_result": json.loads(r["last_result"]) if r["last_result"] else None}


def set_link(folder: str, url: str) -> dict:
    c = db.conn()
    old = get(folder)
    if old and old["url"] != url:  # a different playlist: start its memory afresh
        c.execute("DELETE FROM link_seen WHERE link_id = ?", (old["id"],))
    c.execute("""INSERT INTO folder_links(folder, url, created) VALUES (?, ?, ?)
                 ON CONFLICT(folder) DO UPDATE SET url = excluded.url""", (folder, url, db.now()))
    c.commit()
    return get(folder)


def list_url(url: str) -> str | None:
    """The link to keep for a folder: a playlist, album, channel or artist. None for anything
    else (a single song, an endless mix, another site)."""
    url = url.strip()
    kind, sid = parse_spotify_url(url)
    if kind:
        return f"https://open.spotify.com/{kind}/{sid}" if kind != "track" else None
    if soundcloud_list(url):
        return soundcloud_list(url)
    if not is_youtube(url):
        return None
    vid, playlist = parse_youtube_url(url)
    if playlist:
        return f"https://www.youtube.com/playlist?list={playlist}"
    path = urlparse(url).path
    return url if not vid and path.startswith(("/@", "/channel/", "/c/", "/user/", "/browse/")) else None


def attach(folder: str, url: str) -> tuple[dict | None, bool]:
    """Link the folder to the list its songs are downloaded from, unless it has a link already.

    Returns (link, True if just made); the link is None when the folder keeps a different one."""
    target = list_url(url)
    if not target:
        return None, False
    old = get(folder)
    if old:
        return (old if (list_url(old["url"]) or old["url"]) == target else None), False
    resolve_folder(folder).mkdir(parents=True, exist_ok=True)  # may be a new folder
    return set_link(folder, target), True


def remove(folder: str) -> None:
    c = db.conn()
    link = get(folder)
    if link:
        c.execute("DELETE FROM link_seen WHERE link_id = ?", (link["id"],))
        c.execute("DELETE FROM folder_links WHERE id = ?", (link["id"],))
        c.commit()


def relocate(old: str, new: str) -> None:
    """A linked folder (or one above it) was renamed or moved: its link goes with it."""
    c = db.conn()
    like = db.like_escape(old) + "/%"
    c.execute("""UPDATE folder_links SET folder = CASE WHEN folder = ? THEN ? ELSE ? || substr(folder, ?) END
                 WHERE folder = ? OR folder LIKE ? ESCAPE '\\'""",
              (old, new, new + "/", len(old) + 2, old, like))
    c.commit()


def check(folder: str) -> dict:
    """Read the link's song list and return the songs the folder doesn't have yet."""
    link = get(folder)
    if not link:
        raise ValueError("this folder has no link")
    dest = resolve_folder(folder)
    if not dest.is_dir():  # deleted or moved outside Folio: don't recreate it
        raise ValueError("the folder no longer exists")
    entries = search(link["url"], source="video", url_limit=MAX_ENTRIES)
    c = db.conn()
    seen = {r["video_id"] for r in c.execute("SELECT video_id FROM link_seen WHERE link_id = ?", (link["id"],))}
    have = folder_titles(dest, folder)
    active = {j["video_id"] for j in downloader.list()
              if j["folder"] == folder and j["status"] in ("queued", "downloading", "converting")}
    new, already = [], 0
    for e in entries:
        if e["id"] in seen or e["id"] in active:
            already += 1
            continue
        if norm(e["guess_title"]) in have:
            already += 1
            _remember(link["id"], e["id"])  # matched by name: no need to look at it again
            continue
        new.append({"id": e["id"], "url": e["url"], "title": e["title"], "channel": e.get("channel"), "duration": e.get("duration")})
    result = {"found": len(entries), "new": len(new), "already": already}
    c.execute("UPDATE folder_links SET last_check = ?, last_result = ? WHERE id = ?",
              (db.now(), json.dumps(result), link["id"]))
    c.commit()
    log.info("checked %s: %s", folder or "(top level)", result)
    return {**result, "songs": new}


def download(folder: str, songs: list[dict]) -> int:
    """Queue the songs chosen from a check. Returns how many."""
    link = get(folder)
    if not link:
        raise ValueError("this folder has no link")
    if not resolve_folder(folder).is_dir():
        raise ValueError("the folder no longer exists")
    for s in songs:
        downloader.enqueue(s["url"], folder, label=s["title"], link_id=link["id"], video_id=s["id"])
    return len(songs)


def _remember(link_id: int, video_id: str) -> None:
    c = db.conn()
    c.execute("INSERT OR IGNORE INTO link_seen(link_id, video_id) VALUES (?, ?)", (link_id, video_id))
    c.commit()


def _after_download(job: Job) -> None:
    """A linked folder's download is saved, or skipped as already there: don't fetch it again."""
    if job.link_id and job.video_id and job.status in ("done", "skipped"):
        if db.conn().execute("SELECT 1 FROM folder_links WHERE id = ?", (job.link_id,)).fetchone():
            _remember(job.link_id, job.video_id)


downloader.on_finish = _after_download
