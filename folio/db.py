"""SQLite storage: one connection per thread."""

import sqlite3
import threading
from datetime import datetime, timezone

from .config import settings

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS folders(
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,          -- relative to MUSIC_DIR, '' for the root
    parent_id INTEGER,
    name TEXT NOT NULL,
    cover TEXT,                         -- image file name inside the folder
    created TEXT,
    seen INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS artists(
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS albums(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    artist_id INTEGER NOT NULL,
    year INTEGER,
    genre TEXT,
    created TEXT,
    UNIQUE(name, artist_id)
);
CREATE TABLE IF NOT EXISTS tracks(
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    folder_id INTEGER NOT NULL,
    title TEXT, artist TEXT, album TEXT, album_artist TEXT,
    track_no INTEGER, disc_no INTEGER, year INTEGER, genre TEXT,
    duration INTEGER, bitrate INTEGER, size INTEGER, suffix TEXT, mtime REAL,
    has_art INTEGER DEFAULT 0,
    artist_id INTEGER, album_id INTEGER,
    created TEXT,
    play_count INTEGER DEFAULT 0,
    last_played TEXT,
    seen INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS tracks_folder ON tracks(folder_id);
CREATE INDEX IF NOT EXISTS tracks_album ON tracks(album_id);
CREATE INDEX IF NOT EXISTS tracks_artist ON tracks(artist_id);
CREATE INDEX IF NOT EXISTS folders_parent ON folders(parent_id);
CREATE TABLE IF NOT EXISTS stars(item TEXT PRIMARY KEY, created TEXT NOT NULL);
-- favorites whose file is gone, by path, so restoring the file brings the favorite back
CREATE TABLE IF NOT EXISTS lost_stars(path TEXT PRIMARY KEY, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS playlists(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, comment TEXT,
    public INTEGER DEFAULT 0, created TEXT, changed TEXT
);
CREATE TABLE IF NOT EXISTS playlist_tracks(
    playlist_id INTEGER NOT NULL, position INTEGER NOT NULL, track_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS playlist_tracks_pl ON playlist_tracks(playlist_id, position);
-- places in playlists of songs whose file is gone, by path (see playlists.py)
CREATE TABLE IF NOT EXISTS lost_playlist_tracks(
    path TEXT NOT NULL, playlist_id INTEGER NOT NULL, position INTEGER NOT NULL
);
-- a folder linked to a YouTube playlist / album / channel, and the videos already handled for it
CREATE TABLE IF NOT EXISTS folder_links(
    id INTEGER PRIMARY KEY, folder TEXT UNIQUE NOT NULL, url TEXT NOT NULL,
    created TEXT, last_check TEXT, last_result TEXT
);
CREATE TABLE IF NOT EXISTS link_seen(
    link_id INTEGER NOT NULL, video_id TEXT NOT NULL, PRIMARY KEY(link_id, video_id)
);
"""

_local = threading.local()


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(settings.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        _local.conn = c
    return c


MIGRATIONS = [
    # (table, column, definition). 1 = tags read; 0 = waiting for the tag reader; 2 = file could not be read.
    ("tracks", "tagged", "INTEGER NOT NULL DEFAULT 1"),
]


def init() -> None:
    c = conn()
    c.executescript(SCHEMA)
    for table, column, definition in MIGRATIONS:
        columns = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    c.execute("CREATE INDEX IF NOT EXISTS tracks_tagged ON tracks(tagged) WHERE tagged != 1")
    c.commit()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
