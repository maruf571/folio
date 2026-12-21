"""Walks MUSIC_DIR and keeps the database in step with the real folder tree.

Folders in the database are the folders on disk, so Subsonic apps that browse
"by folder" see exactly the structure you build in the file manager.
"""

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import mutagen

from . import db
from .artwork import extract_embedded, find_folder_cover
from .config import settings

log = logging.getLogger("folio.scanner")

AUDIO_EXT = {
    ".mp3", ".flac", ".m4a", ".mp4", ".aac", ".ogg", ".oga", ".opus",
    ".wav", ".wma", ".aif", ".aiff", ".ape", ".wv", ".alac",
}

CONTENT_TYPES = {
    "mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "mp4": "audio/mp4",
    "aac": "audio/aac", "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg",
    "wav": "audio/x-wav", "wma": "audio/x-ms-wma", "aif": "audio/x-aiff",
    "aiff": "audio/x-aiff", "ape": "audio/x-ape", "wv": "audio/x-wavpack", "alac": "audio/mp4",
}


def content_type(suffix: str | None) -> str:
    return CONTENT_TYPES.get((suffix or "").lower(), "application/octet-stream")


def is_audio(name: str) -> bool:
    return Path(name).suffix.lower() in AUDIO_EXT


def _first_int(v: str | None) -> int | None:
    if not v:
        return None
    m = re.match(r"\s*(\d+)", v)
    return int(m.group(1)) if m else None


def guess_from_filename(stem: str) -> tuple[str | None, str]:
    """(artist, title) from names like 'Artist - Title' or '01 - Title', until real tags are read."""
    s = re.sub(r"^\s*\d{1,3}\s*[-._)]\s*", "", stem).strip() or stem
    if " - " in s:
        artist, title = s.split(" - ", 1)
        if artist.strip() and title.strip():
            return artist.strip(), title.strip()
    return None, s


def read_tags(path: Path) -> dict:
    """Tags, length and whether there is embedded art, opening the file only once.

    On network storage each open() is a round trip to the server, which can cost far
    more than reading the bytes; the second pass for cover art re-reads from the
    page cache of this same open file.
    """
    size = path.stat().st_size  # OSError (e.g. the file was moved meanwhile) goes to the caller
    with open(path, "rb") as fh:
        return _read_tags(path, fh, size)


def _read_tags(path: Path, fh, size: int) -> dict:
    meta: dict = {
        "title": None, "artist": None, "album": None, "album_artist": None,
        "track_no": None, "disc_no": None, "year": None, "genre": None,
        "duration": 0, "bitrate": 0, "has_art": 0,
    }
    audio = None
    if fh is not None:
        try:
            audio = mutagen.File(fh, easy=True)
        except Exception as e:  # unreadable file: still list it, by file name
            log.debug("cannot read tags of %s: %s", path, e)
    if audio is not None:
        tags = audio.tags or {}

        def g(key: str) -> str | None:
            try:
                v = tags.get(key)
            except Exception:
                return None
            if not v:
                return None
            s = str(v[0]).strip()
            return s or None

        meta.update(
            title=g("title"), artist=g("artist"), album=g("album"),
            album_artist=g("albumartist"), genre=g("genre"),
            track_no=_first_int(g("tracknumber")), disc_no=_first_int(g("discnumber")),
        )
        date = g("date") or g("year")
        if date:
            m = re.search(r"\d{4}", date)
            meta["year"] = int(m.group(0)) if m else None
        info = getattr(audio, "info", None)
        if info is not None:
            meta["duration"] = int(round(getattr(info, "length", 0) or 0))
            meta["bitrate"] = int((getattr(info, "bitrate", 0) or 0) / 1000)
    if not meta["title"]:
        meta["title"] = path.stem
    if not meta["bitrate"] and meta["duration"] and size:
        meta["bitrate"] = int(size * 8 / 1000 / meta["duration"])
    if fh is not None:
        fh.seek(0)
        meta["has_art"] = 1 if extract_embedded(fh) else 0
    return meta


def _safe_read(path: Path) -> dict | None:
    """Tags, or None if the file can't be opened (gone, moved, permissions)."""
    try:
        return read_tags(path)
    except Exception as e:  # never let one bad file stop the tag reader
        log.warning("cannot read %s: %s", path, e)
        return None


class Scanner:
    """Two parts, so the app is usable right away even on slow storage:

    - scan(): walks the folders and lists every audio file, comparing only size and
      modified time. New files are added at once with a title guessed from the file
      name. Holds `lock`, which file operations also take, but only for this quick part.
    - the tag reader thread: reads real tags of files marked tagged=0, several at a
      time, without the lock. That state is in the database, so it resumes after a restart.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.scanning = False      # listing files
        self.tagging = False       # reading tags in the background
        self.count = 0
        self.last_scan: str | None = None
        self._wake = threading.Event()
        self._tag_wake = threading.Event()
        self._tag_lock = threading.Lock()

    def request(self) -> None:
        """Ask for a rescan soon (debounced)."""
        self._wake.set()

    def start(self) -> None:
        threading.Thread(target=self._loop, name="scanner", daemon=True).start()
        threading.Thread(target=self._tag_loop, name="tag-reader", daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                self.scan()
            except Exception:
                log.exception("scan failed")
            triggered = self._wake.wait(settings.scan_interval)
            if triggered:
                time.sleep(1.5)  # gather bursts of changes into one scan
            self._wake.clear()

    def _tag_loop(self) -> None:
        while True:
            self._tag_wake.wait()
            self._tag_wake.clear()
            try:
                self.read_pending_tags()
            except Exception:
                log.exception("tag reader failed")

    # ------------------------------------------------------------ listing

    def scan(self) -> None:
        started = time.time()
        with self.lock:
            self.scanning = True
            try:
                waiting = self._list_files()
            finally:
                self.scanning = False
                self.last_scan = db.now()
        log.info("listed %d tracks in %.1fs (%d waiting for tags)", self.count, time.time() - started, waiting)
        if waiting:
            self._tag_wake.set()

    def _list_files(self) -> int:
        root = settings.music_dir
        c = db.conn()
        c.execute("UPDATE folders SET seen=0")
        c.execute("UPDATE tracks SET seen=0")
        known_tracks = {r["path"]: r for r in c.execute("SELECT id, path, mtime, size, tagged FROM tracks")}
        folder_ids: dict[str, int] = {r["path"]: r["id"] for r in c.execute("SELECT id, path FROM folders")}
        count = 0

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            rel = os.path.relpath(dirpath, root)
            rel = "" if rel == "." else Path(rel).as_posix()
            parent_id = None if rel == "" else folder_ids.get(Path(rel).parent.as_posix() if "/" in rel else "")
            name = Path(rel).name if rel else "Music"
            cover = find_folder_cover(filenames)

            fid = folder_ids.get(rel)
            if fid is None:
                cur = c.execute(
                    "INSERT INTO folders(path, parent_id, name, cover, created, seen) VALUES(?,?,?,?,?,1)",
                    (rel, parent_id, name, cover, _mtime_iso(dirpath)),
                )
                fid = cur.lastrowid
                folder_ids[rel] = fid
            else:
                c.execute(
                    "UPDATE folders SET seen=1, parent_id=?, name=?, cover=? WHERE id=?",
                    (parent_id, name, cover, fid),
                )

            for fname in filenames:
                if fname.startswith(".") or not is_audio(fname):
                    continue
                full = Path(dirpath) / fname
                rpath = f"{rel}/{fname}" if rel else fname
                try:
                    st = full.stat()
                except OSError:
                    continue
                count += 1
                suffix = full.suffix.lower().lstrip(".")
                prev = known_tracks.get(rpath)
                if prev is None:
                    artist, title = guess_from_filename(full.stem)
                    c.execute(
                        """INSERT INTO tracks(path, folder_id, title, artist, size, suffix, mtime,
                           duration, bitrate, has_art, created, seen, tagged)
                           VALUES(?,?,?,?,?,?,?,0,0,0,?,1,0)""",
                        (rpath, fid, title, artist, st.st_size, suffix, st.st_mtime, db.now()),
                    )
                elif prev["mtime"] != st.st_mtime or prev["size"] != st.st_size:
                    # Changed on disk: keep the old tags on show until the new ones are read.
                    c.execute(
                        "UPDATE tracks SET seen=1, folder_id=?, size=?, suffix=?, mtime=?, tagged=0 WHERE id=?",
                        (fid, st.st_size, suffix, st.st_mtime, prev["id"]),
                    )
                elif prev["tagged"] != 1:
                    # Unchanged but never tagged (or unreadable last time): try again.
                    c.execute("UPDATE tracks SET seen=1, folder_id=?, tagged=0 WHERE id=?", (fid, prev["id"]))
                else:
                    c.execute("UPDATE tracks SET seen=1, folder_id=? WHERE id=?", (fid, prev["id"]))
                if count % 500 == 0:
                    self.count = count

        c.execute("""INSERT OR REPLACE INTO lost_stars(path, created)
                     SELECT t.path, s.created FROM tracks t JOIN stars s ON s.item = 't' || t.id WHERE t.seen=0""")
        c.execute("DELETE FROM tracks WHERE seen=0")
        c.execute("DELETE FROM folders WHERE seen=0")
        # SQLite reuses ids: a star left behind would turn up on some later, unrelated song.
        for prefix, table in (("t", "tracks"), ("d", "folders")):
            c.execute(f"""DELETE FROM stars WHERE item GLOB '{prefix}[0-9]*'
                          AND CAST(substr(item, 2) AS INTEGER) NOT IN (SELECT id FROM {table})""")
        c.execute("""INSERT OR IGNORE INTO stars(item, created)
                     SELECT 't' || t.id, l.created FROM lost_stars l JOIN tracks t ON t.path = l.path""")
        c.execute("DELETE FROM lost_stars WHERE path IN (SELECT path FROM tracks)")
        self._rebuild_albums(c)
        c.execute("DELETE FROM playlist_tracks WHERE track_id NOT IN (SELECT id FROM tracks)")
        c.commit()
        self.count = count
        return c.execute("SELECT COUNT(*) FROM tracks WHERE tagged=0").fetchone()[0]

    # ------------------------------------------------------------ tags

    def pending_tags(self) -> int:
        return db.conn().execute("SELECT COUNT(*) FROM tracks WHERE tagged=0").fetchone()[0]

    def read_pending_tags(self) -> None:
        """Read tags of every track marked tagged=0. Safe to call from any thread."""
        with self._tag_lock:
            self.tagging = True
            started, done, since_rebuild = time.time(), 0, 0
            c = db.conn()
            root = settings.music_dir
            try:
                with ThreadPoolExecutor(max_workers=settings.scan_workers) as pool:
                    while True:
                        # Files changed in the last day first (downloads, uploads, tag edits),
                        # then folder by folder: files of one folder tend to sit together on
                        # disk, and jumping around costs a seek per file on spinning disks.
                        rows = c.execute(
                            """SELECT id, path FROM tracks WHERE tagged=0
                               ORDER BY CASE WHEN mtime > ? THEN 0 ELSE 1 END, path LIMIT ?""",
                            (time.time() - 86400, settings.scan_workers * 8),
                        ).fetchall()
                        if not rows:
                            break
                        metas = pool.map(_safe_read, [root / r["path"] for r in rows])
                        for r, meta in zip(rows, metas):
                            self._write_tags(c, r["id"], meta)
                        c.commit()
                        done += len(rows)
                        since_rebuild += len(rows)
                        if since_rebuild >= 1000:  # let artist/album views fill in as we go
                            self._rebuild_albums(c)
                            c.commit()
                            since_rebuild = 0
                if done:
                    self._rebuild_albums(c)
                    c.commit()
                    log.info("read tags of %d tracks in %.1fs", done, time.time() - started)
            finally:
                self.tagging = False

    @staticmethod
    def _write_tags(c, track_id: int, meta: dict | None) -> None:
        if meta is None:  # gone or unreadable: the next scan decides what to do with it
            c.execute("UPDATE tracks SET tagged=2 WHERE id=?", (track_id,))
            return
        c.execute(
            """UPDATE tracks SET title=?, artist=?, album=?, album_artist=?, track_no=?, disc_no=?,
               year=?, genre=?, duration=?, bitrate=?, has_art=?, tagged=1 WHERE id=?""",
            (meta["title"], meta["artist"], meta["album"], meta["album_artist"], meta["track_no"],
             meta["disc_no"], meta["year"], meta["genre"], meta["duration"], meta["bitrate"],
             meta["has_art"], track_id),
        )

    @staticmethod
    def _rebuild_albums(c) -> None:
        """Derive artists and albums from tags (for apps that use ID3 views)."""
        artist_expr = "COALESCE(NULLIF(TRIM(t.album_artist),''), NULLIF(TRIM(t.artist),''), 'Unknown Artist')"
        album_expr = "COALESCE(NULLIF(TRIM(t.album),''), f.name)"
        c.execute(f"INSERT OR IGNORE INTO artists(name) SELECT DISTINCT {artist_expr} FROM tracks t")
        c.execute(
            f"UPDATE tracks AS t SET artist_id=(SELECT id FROM artists WHERE name={artist_expr})"
        )
        c.execute(
            f"""INSERT OR IGNORE INTO albums(name, artist_id)
                SELECT DISTINCT {album_expr}, t.artist_id FROM tracks t JOIN folders f ON f.id=t.folder_id"""
        )
        c.execute(
            f"""UPDATE tracks AS t SET album_id=(
                    SELECT a.id FROM albums a JOIN folders f ON f.id=t.folder_id
                    WHERE a.artist_id=t.artist_id AND a.name={album_expr})"""
        )
        c.execute(
            """UPDATE albums SET
                 year=(SELECT MAX(year) FROM tracks WHERE album_id=albums.id),
                 genre=(SELECT genre FROM tracks WHERE album_id=albums.id AND genre IS NOT NULL LIMIT 1),
                 created=(SELECT MIN(created) FROM tracks WHERE album_id=albums.id)"""
        )
        c.execute("DELETE FROM albums WHERE id NOT IN (SELECT album_id FROM tracks WHERE album_id IS NOT NULL)")
        c.execute("DELETE FROM artists WHERE id NOT IN (SELECT artist_id FROM tracks WHERE artist_id IS NOT NULL)")


def _mtime_iso(path: str) -> str:
    try:
        ts = os.stat(path).st_mtime
    except OSError:
        return db.now()
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


scanner = Scanner()
