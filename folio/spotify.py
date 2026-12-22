"""Songs from Spotify links.

Spotify's audio is copy-protected, so nothing is downloaded from Spotify. Folio reads the song
names, artists and lengths from Spotify's public page and finds the same songs on YouTube Music.
A result only counts when its title and length agree; otherwise the download fails with a clear
message rather than saving the wrong song.
"""

import json
import re

from .names import norm
from .sources import fetch, parse_spotify_url

LIST_LIMIT = 100  # Spotify's public page shows at most this many songs of a list

# " - 2004 Remaster", " - Remastered 2011", " - Radio Edit", ' - From "Film"' at the end of a title
_SUFFIX = re.compile(r"\s+-\s+(\d{4}\s+)?(remaster(ed)?|radio edit|single version|album version|mono|stereo|from)\b.*$",
                     re.IGNORECASE)
# a version of the song that wasn't asked for
_OTHER_VERSION = re.compile(r"\b(live|cover|karaoke|remix|instrumental|parody|slowed|reverb|sped up|nightcore|8d|"
                            r"reaction|tutorial|unplugged|acoustic|mashup|teaser|1 hour|loop)\b", re.IGNORECASE)


def _entity(kind: str, sid: str) -> dict:
    _, page = fetch(f"https://open.spotify.com/embed/{kind}/{sid}")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    try:
        return json.loads(m[1])["props"]["pageProps"]["state"]["data"]["entity"]
    except (TypeError, KeyError, ValueError):
        raise ValueError("Spotify doesn't show this link. Private playlists can't be read: make it public first.")


def _song(sid: str, title: str, artists: list[str], ms: int | None) -> dict:
    return {"id": sid, "title": title, "artists": artists, "duration": ms / 1000 if ms else None}


def track(url: str) -> dict:
    kind, sid = parse_spotify_url(url)
    if kind != "track":
        raise ValueError("Not a link to a Spotify song")
    e = _entity(kind, sid)
    s = _song(sid, e.get("title") or e["name"], [a["name"] for a in e.get("artists") or []], e.get("duration"))
    s["year"] = ((e.get("releaseDate") or {}).get("isoString") or "")[:4] or None
    return s


def songs(url: str) -> list[dict]:
    """The songs behind a Spotify song, album, playlist or artist link."""
    kind, sid = parse_spotify_url(url)
    if not kind:
        raise ValueError("Paste a link to a Spotify song, album, playlist or artist")
    if kind == "track":
        return [track(url)]
    out = []
    for t in _entity(kind, sid).get("trackList") or []:
        tk, tid = (t.get("uri") or "::").split(":")[1:3]
        if tk == "track":  # not podcast episodes or files from someone's own computer
            artists = [a.strip() for a in (t.get("subtitle") or "").replace("\xa0", " ").split(", ") if a.strip()]
            out.append(_song(tid, t["title"], artists, t.get("duration")))
    return out


# ---------------------------------------------------------------- finding it on YouTube

def _title(text: str) -> str:
    return norm(_SUFFIX.sub("", text))


def _same_title(song: dict, title: str) -> bool:
    want = _title(song["title"])
    if not want or f" {want} " not in f" {_title(title)} ":
        return False
    extra = {m.lower() for m in _OTHER_VERSION.findall(title)}
    return extra <= {m.lower() for m in _OTHER_VERSION.findall(song["title"])}


def matches(song: dict, info: dict) -> bool:
    """Is this YouTube result (title, duration, artists or channel) the Spotify song?"""
    if not _same_title(song, info.get("track") or info.get("title") or ""):
        return False
    if not song["duration"] or not info.get("duration"):
        return False
    off = abs(song["duration"] - info["duration"])
    who = norm(" ".join([*(info.get("artists") or []), info.get("artist") or "", info.get("channel") or "",
                         info.get("uploader") or "", info.get("title") or ""]))
    artist = any(norm(a) and norm(a) in who for a in song["artists"])
    # the artist may be written in another script, so a near-equal length is enough without it
    return off <= (10 if artist else 2)


def find(song: dict, search, extract) -> dict:
    """yt-dlp info of the matching YouTube song. `search(query, source, limit)` lists results and
    `extract(url)` reads one in full; both are passed in by the downloader."""
    query = " ".join([*song["artists"][:2], _SUFFIX.sub("", song["title"])])
    # YouTube Music first (the album recordings). Its results have no length, so each likely
    # one is read in full before it's accepted; only two, as that takes a few seconds each.
    likely = [r for r in search(query, "music", 5) if _same_title(song, r["title"])]
    for r in likely[:2]:
        info = extract(r["url"])
        if matches(song, info):
            return info
    good = [r for r in search(query, "video", 10) if matches(song, r)]
    if good:
        return extract(min(good, key=lambda r: abs(r["duration"] - song["duration"]))["url"])
    raise ValueError("No matching song found on YouTube. Try searching for it by name.")
