"""Loose song-name matching, to spot songs that are already in the library.

Names only, no audio fingerprints: "Arijit Singh - Tum Hi Ho (Official Video)" matches a file
"Arijit Singh - Tum Hi Ho.mp3". Fast (the library database and a directory listing), and
good enough to avoid most duplicates; a remix or a differently spelled title won't match.
"""

import os
import re
import time
import unicodedata
from pathlib import Path

from . import db
from .scanner import AUDIO_EXT, guess_from_filename

# Bracketed noise in YouTube titles: "(Official Video)", "[HD]", "(Lyrics)", "(feat. X)" ...
_BRACKET_NOISE = re.compile(
    r"[\(\[][^\)\]]*\b(official|video|audio|lyrics?|lyrical|visuali[sz]er|hd|hq|4k|mv|m/v|clip|"
    r"full song|explicit|from|feat\.?|ft\.?|featuring)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
# Unbracketed "feat. X" / "ft. X" at the end of a title.
_FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)
_TRAILING_NOISE = re.compile(r"\s*[-|]\s*(official\s+)?(music\s+)?(video|audio|lyrics?|lyric video)\s*$", re.IGNORECASE)


def norm(text: str | None) -> str:
    """Lower case, no noise in brackets, no featured artists, no punctuation or symbols."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = _BRACKET_NOISE.sub(" ", s)
    s = _TRAILING_NOISE.sub("", s)
    s = _FEAT.sub("", s)
    s = s.casefold().replace("&", " and ")
    # drop punctuation and symbols, keep letters, digits and marks (Bengali vowel signs etc.)
    s = "".join(" " if unicodedata.category(ch)[0] in "PSZC" else ch for ch in s)
    return " ".join(s.split())


def _artists_match(a: str, b: str) -> bool:
    """Same artist, allowing for 'A' vs 'A, B' or 'A and B'."""
    return not a or not b or a == b or a in b or b in a


# ---------------------------------------------------------------- one folder

def folder_titles(folder: Path, rel: str) -> set[str]:
    """Normalised titles of the songs in one folder: from the library database and from the
    folder itself (a song saved moments ago isn't in the database yet)."""
    titles: set[str] = set()
    c = db.conn()
    for r in c.execute(
            "SELECT t.title, t.path FROM tracks t JOIN folders f ON f.id = t.folder_id WHERE f.path = ?", (rel,)):
        titles.add(norm(r["title"]))
        titles.add(norm(guess_from_filename(Path(r["path"]).stem)[1]))
    try:
        with os.scandir(folder) as it:
            for e in it:
                if not e.name.startswith(".") and Path(e.name).suffix.lower() in AUDIO_EXT:
                    titles.add(norm(guess_from_filename(Path(e.name).stem)[1]))
    except OSError:
        pass  # the folder doesn't exist yet: nothing in it
    titles.discard("")
    return titles


# ---------------------------------------------------------------- whole library

_index: dict[str, list[tuple[str, str]]] = {}
_index_key: tuple | None = None
_index_time = 0.0


def _library_index() -> dict[str, list[tuple[str, str]]]:
    """norm(title) -> [(norm(artist), path)], rebuilt when the library changes (at most every 20 s)."""
    global _index, _index_key, _index_time
    if time.monotonic() - _index_time < 20 and _index:
        return _index
    c = db.conn()
    key = tuple(c.execute("SELECT COUNT(*), MAX(id), SUM(tagged = 1) FROM tracks").fetchone())
    if key != _index_key:
        index: dict[str, list[tuple[str, str]]] = {}
        for r in c.execute("SELECT path, title, artist FROM tracks"):
            g_artist, g_title = guess_from_filename(Path(r["path"]).stem)
            entry = (norm(r["artist"] or g_artist), r["path"])
            for t in {norm(r["title"]), norm(g_title)}:
                if t:
                    index.setdefault(t, []).append(entry)
        _index, _index_key = index, key
    _index_time = time.monotonic()
    return _index


def find_in_library(title: str | None, artist: str | None) -> str | None:
    """Path of a library song with the same (loosely compared) title and artist, if any.
    Without an artist, the title alone decides."""
    t = norm(title)
    if not t:
        return None
    a = norm(artist)
    for song_artist, path in _library_index().get(t, ()):
        if _artists_match(a, song_artist):
            return path
    return None


def reset_cache() -> None:
    global _index, _index_key, _index_time
    _index, _index_key, _index_time = {}, None, 0.0
