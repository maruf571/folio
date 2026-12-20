"""Subsonic / OpenSubsonic API (the part phone apps use).

IDs are prefixed strings: d<n> folder, t<n> track, al<n> album, ar<n> artist.
Folder browsing (getIndexes / getMusicDirectory) returns the real folders on disk.
"""

import hashlib
import hmac
import json
import logging
import subprocess
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from . import __version__, db
from .artwork import extract_embedded, resized
from .config import settings
from .scanner import content_type, scanner

log = logging.getLogger("folio.subsonic")
router = APIRouter()

API_VERSION = "1.16.1"
IGNORED_ARTICLES = "The El La Los Las Le Les"


class SubsonicError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def not_found(what: str = "Data") -> SubsonicError:
    return SubsonicError(70, f"{what} not found")


class Params:
    def __init__(self, multi: dict[str, list[str]]) -> None:
        self.m = multi

    def get(self, key: str, default: str | None = None) -> str | None:
        v = self.m.get(key)
        return v[0] if v else default

    def all(self, key: str) -> list[str]:
        return self.m.get(key, [])

    def int(self, key: str, default: int | None = None) -> int | None:
        v = self.get(key)
        if v is None or v == "":
            return default
        try:
            return int(v)
        except ValueError:
            raise SubsonicError(0, f"Invalid integer for {key}")

    def bool(self, key: str, default: bool = False) -> bool:
        v = self.get(key)
        return default if v is None else v.lower() in ("true", "1", "yes")

    def req(self, key: str) -> str:
        v = self.get(key)
        if v is None or v == "":
            raise SubsonicError(10, f"Required parameter is missing: {key}")
        return v


# ---------------------------------------------------------------- rendering

def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def _xml_str(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _to_xml(el: ET.Element, d: dict) -> None:
    for k, v in d.items():
        if v is None:
            continue
        if isinstance(v, dict):
            _to_xml(ET.SubElement(el, k), v)
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    _to_xml(ET.SubElement(el, k), item)
                else:
                    ET.SubElement(el, k).text = _xml_str(item)
        elif k == "value":
            el.text = _xml_str(v)
        else:
            el.set(k, _xml_str(v))


def render(payload: dict, p: Params, status: str = "ok") -> Response:
    body = {
        "status": status, "version": API_VERSION, "type": "folio",
        "serverVersion": __version__, "openSubsonic": True, **payload,
    }
    fmt = (p.get("f") or "xml").lower()
    if fmt in ("json", "jsonp"):
        data = json.dumps({"subsonic-response": body}, ensure_ascii=False)
        callback = p.get("callback")
        if fmt == "jsonp" and callback:
            return Response(f"{callback}({data});", media_type="application/javascript")
        return Response(data, media_type="application/json")
    root = ET.Element("subsonic-response", xmlns="http://subsonic.org/restapi")
    _to_xml(root, body)
    xml = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")
    return Response(xml, media_type="text/xml; charset=utf-8")


# ---------------------------------------------------------------- auth

def check_auth(p: Params) -> None:
    if p.get("apiKey"):
        raise SubsonicError(42, "API key authentication is not supported; use username and password")
    user = p.get("u")
    if not user:
        raise SubsonicError(10, "Required parameter is missing: u")
    ok_user = hmac.compare_digest(user, settings.user)
    token, salt = p.get("t"), p.get("s")
    if token and salt:
        expected = hashlib.md5((settings.password + salt).encode()).hexdigest()
        ok_pw = hmac.compare_digest(expected, token.lower())
    else:
        pw = p.get("p")
        if pw is None:
            raise SubsonicError(10, "Required parameter is missing: p or t+s")
        if pw.startswith("enc:"):
            try:
                pw = bytes.fromhex(pw[4:]).decode()
            except ValueError:
                pw = ""
        ok_pw = hmac.compare_digest(pw.encode(), settings.password.encode())
    if not (ok_user and ok_pw):
        raise SubsonicError(40, "Wrong username or password")


# ---------------------------------------------------------------- ids & queries

def parse_id(raw: str | None, *prefixes: str) -> tuple[str, int]:
    if not raw:
        raise SubsonicError(10, "Required parameter is missing: id")
    for prefix in sorted(prefixes, key=len, reverse=True):
        if raw.startswith(prefix) and raw[len(prefix):].isdigit():
            return prefix, int(raw[len(prefix):])
    raise not_found()


TRACK_SQL = """
SELECT t.*, f.cover AS folder_cover, al.name AS album_name, ar.name AS artist_name, s.created AS starred
FROM tracks t
JOIN folders f ON f.id = t.folder_id
LEFT JOIN albums al ON al.id = t.album_id
LEFT JOIN artists ar ON ar.id = t.artist_id
LEFT JOIN stars s ON s.item = 't' || t.id
"""

TRACK_ORDER = "ORDER BY COALESCE(t.disc_no, 1), COALESCE(t.track_no, 99999), t.path COLLATE NOCASE"

ALBUM_SQL = """
SELECT al.*, ar.name AS artist_name, COUNT(t.id) AS song_count, COALESCE(SUM(t.duration), 0) AS duration,
       COALESCE(SUM(t.play_count), 0) AS play_count, MAX(t.last_played) AS last_played,
       (SELECT t2.id FROM tracks t2 WHERE t2.album_id = al.id AND t2.has_art = 1 LIMIT 1) AS art_track,
       s.created AS starred
FROM albums al
JOIN artists ar ON ar.id = al.artist_id
JOIN tracks t ON t.album_id = al.id
LEFT JOIN stars s ON s.item = 'al' || al.id
"""

ARTIST_SQL = """
SELECT ar.*, COUNT(DISTINCT al.id) AS album_count, s.created AS starred
FROM artists ar
JOIN albums al ON al.artist_id = ar.id
LEFT JOIN stars s ON s.item = 'ar' || ar.id
"""


def song(r) -> dict:
    if r["has_art"]:
        cover = f"t{r['id']}"
    else:
        cover = f"d{r['folder_id']}" if r["folder_cover"] else f"al{r['album_id']}" if r["album_id"] else None
    return _clean({
        "id": f"t{r['id']}",
        "parent": f"d{r['folder_id']}",
        "isDir": False,
        "title": r["title"],
        "album": r["album"] or r["album_name"],
        "artist": r["artist"] or r["artist_name"],
        "track": r["track_no"],
        "discNumber": r["disc_no"],
        "year": r["year"],
        "genre": r["genre"],
        "coverArt": cover,
        "size": r["size"],
        "contentType": content_type(r["suffix"]),
        "suffix": r["suffix"],
        "duration": r["duration"],
        "bitRate": r["bitrate"],
        "path": r["path"],
        "playCount": r["play_count"],
        "played": r["last_played"],
        "created": r["created"],
        "starred": r["starred"],
        "albumId": f"al{r['album_id']}" if r["album_id"] else None,
        "artistId": f"ar{r['artist_id']}" if r["artist_id"] else None,
        "type": "music",
        "mediaType": "song",
        "isVideo": False,
    })


def folder_child(r) -> dict:
    return _clean({
        "id": f"d{r['id']}",
        "parent": f"d{r['parent_id']}" if r["parent_id"] else None,
        "isDir": True,
        "title": r["name"],
        "name": r["name"],
        "coverArt": f"d{r['id']}",
        "created": r["created"],
        "starred": r["starred"],
    })


def album_dict(r, as_child: bool = False) -> dict:
    cover = f"al{r['id']}"
    d = {
        "id": f"al{r['id']}",
        "name": r["name"],
        "artist": r["artist_name"],
        "artistId": f"ar{r['artist_id']}",
        "coverArt": cover,
        "songCount": r["song_count"],
        "duration": r["duration"],
        "playCount": r["play_count"],
        "played": r["last_played"],
        "created": r["created"],
        "year": r["year"],
        "genre": r["genre"],
        "starred": r["starred"],
    }
    if as_child:  # Subsonic "Child" shape for non-ID3 calls (getAlbumList, search2, getStarred)
        d.update(isDir=True, title=r["name"], album=r["name"], parent=f"ar{r['artist_id']}")
    return _clean(d)


def artist_dict(r) -> dict:
    return _clean({
        "id": f"ar{r['id']}",
        "name": r["name"],
        "albumCount": r["album_count"],
        "coverArt": f"ar{r['id']}",
        "starred": r["starred"],
    })


def index_letter(name: str) -> str:
    n = name.strip()
    for art in IGNORED_ARTICLES.split():
        if n.lower().startswith(art.lower() + " "):
            n = n[len(art) + 1:]
            break
    ch = n[:1].upper()
    return ch if ch.isalpha() else "#"


def root_folder_id(c) -> int:
    r = c.execute("SELECT id FROM folders WHERE path=''").fetchone()
    if r is None:
        raise not_found("Music folder")
    return r["id"]


def tracks_where(c, where: str, args: tuple = (), order: str = TRACK_ORDER, limit: str = "") -> list[dict]:
    return [song(r) for r in c.execute(f"{TRACK_SQL} WHERE {where} {order} {limit}", args)]


def track_row(c, raw_id: str):
    _, tid = parse_id(raw_id, "t")
    r = c.execute(f"{TRACK_SQL} WHERE t.id=?", (tid,)).fetchone()
    if r is None:
        raise not_found("Song")
    return r


def track_file(c, raw_id: str) -> tuple[Path, object]:
    r = track_row(c, raw_id)
    path = settings.music_dir / r["path"]
    if not path.is_file():
        raise not_found("Song file")
    return path, r


# ---------------------------------------------------------------- handlers

def h_ping(p, c):
    return {}


def h_get_license(p, c):
    return {"license": {"valid": True, "email": "", "licenseExpires": "2099-12-31T00:00:00.000Z"}}


def h_get_music_folders(p, c):
    return {"musicFolders": {"musicFolder": [{"id": 1, "name": "Music"}]}}


def h_get_indexes(p, c):
    root = root_folder_id(c)
    groups: dict[str, list] = OrderedDict()
    rows = c.execute(
        """SELECT f.*, s.created AS starred FROM folders f LEFT JOIN stars s ON s.item = 'd' || f.id
           WHERE f.parent_id=? ORDER BY f.name COLLATE NOCASE""",
        (root,),
    )
    for r in rows:
        groups.setdefault(index_letter(r["name"]), []).append(
            _clean({"id": f"d{r['id']}", "name": r["name"], "starred": r["starred"], "coverArt": f"d{r['id']}"})
        )
    last = c.execute("SELECT MAX(mtime) AS m FROM tracks").fetchone()["m"] or 0
    return {"indexes": {
        "lastModified": int(last * 1000),
        "ignoredArticles": IGNORED_ARTICLES,
        "index": [{"name": k, "artist": v} for k, v in sorted(groups.items(), key=lambda kv: (kv[0] == "#", kv[0]))],
        "child": tracks_where(c, "t.folder_id=?", (root,)),
    }}


def h_get_music_directory(p, c):
    prefix, n = parse_id(p.req("id"), "d", "al", "ar")
    if prefix == "d":
        f = c.execute(
            "SELECT f.*, s.created AS starred FROM folders f LEFT JOIN stars s ON s.item='d'||f.id WHERE f.id=?", (n,)
        ).fetchone()
        if f is None:
            raise not_found("Directory")
        subs = c.execute(
            """SELECT f.*, s.created AS starred FROM folders f LEFT JOIN stars s ON s.item='d'||f.id
               WHERE f.parent_id=? ORDER BY f.name COLLATE NOCASE""",
            (n,),
        )
        children = [folder_child(r) for r in subs] + tracks_where(c, "t.folder_id=?", (n,))
        return {"directory": _clean({
            "id": f"d{n}",
            "parent": f"d{f['parent_id']}" if f["parent_id"] else None,
            "name": f["name"],
            "starred": f["starred"],
            "child": children,
        })}
    if prefix == "al":
        a = c.execute(f"{ALBUM_SQL} WHERE al.id=? GROUP BY al.id", (n,)).fetchone()
        if a is None:
            raise not_found("Album")
        return {"directory": _clean({
            "id": f"al{n}", "parent": f"ar{a['artist_id']}", "name": a["name"], "starred": a["starred"],
            "child": tracks_where(c, "t.album_id=?", (n,)),
        })}
    ar = c.execute("SELECT * FROM artists WHERE id=?", (n,)).fetchone()
    if ar is None:
        raise not_found("Artist")
    albums = c.execute(f"{ALBUM_SQL} WHERE al.artist_id=? GROUP BY al.id ORDER BY al.year, al.name", (n,))
    return {"directory": {"id": f"ar{n}", "name": ar["name"], "child": [album_dict(r, True) for r in albums]}}


def h_get_artists(p, c):
    groups: dict[str, list] = OrderedDict()
    for r in c.execute(f"{ARTIST_SQL} GROUP BY ar.id ORDER BY ar.name COLLATE NOCASE"):
        groups.setdefault(index_letter(r["name"]), []).append(artist_dict(r))
    return {"artists": {
        "ignoredArticles": IGNORED_ARTICLES,
        "index": [{"name": k, "artist": v} for k, v in sorted(groups.items(), key=lambda kv: (kv[0] == "#", kv[0]))],
    }}


def h_get_artist(p, c):
    _, n = parse_id(p.req("id"), "ar")
    r = c.execute(f"{ARTIST_SQL} WHERE ar.id=? GROUP BY ar.id", (n,)).fetchone()
    if r is None:
        raise not_found("Artist")
    albums = c.execute(f"{ALBUM_SQL} WHERE al.artist_id=? GROUP BY al.id ORDER BY al.year, al.name", (n,))
    return {"artist": {**artist_dict(r), "album": [album_dict(a) for a in albums]}}


def h_get_album(p, c):
    _, n = parse_id(p.req("id"), "al")
    a = c.execute(f"{ALBUM_SQL} WHERE al.id=? GROUP BY al.id", (n,)).fetchone()
    if a is None:
        raise not_found("Album")
    return {"album": {**album_dict(a), "song": tracks_where(c, "t.album_id=?", (n,))}}


def h_get_song(p, c):
    return {"song": song(track_row(c, p.req("id")))}


def _album_list(p, c) -> list:
    kind = p.req("type")
    size = min(p.int("size", 10), 500)
    offset = p.int("offset", 0)
    where, having, args = "1=1", "", []
    order = "al.name COLLATE NOCASE"
    if kind == "random":
        order = "RANDOM()"
    elif kind == "newest":
        order = "al.created DESC"
    elif kind in ("frequent", "highest"):
        order, having = "play_count DESC", "HAVING play_count > 0"
    elif kind == "recent":
        order, having = "last_played DESC", "HAVING last_played IS NOT NULL"
    elif kind == "starred":
        where, order = "s.created IS NOT NULL", "s.created DESC"
    elif kind == "alphabeticalByArtist":
        order = "ar.name COLLATE NOCASE, al.name COLLATE NOCASE"
    elif kind == "byYear":
        a, b = p.int("fromYear", 0), p.int("toYear", 9999)
        where = "al.year BETWEEN ? AND ?"
        args = [min(a, b), max(a, b)]
        order = "al.year" if a <= b else "al.year DESC"
    elif kind == "byGenre":
        where, args = "al.genre = ?", [p.req("genre")]
    elif kind != "alphabeticalByName":
        raise SubsonicError(0, f"Unknown list type: {kind}")
    return c.execute(
        f"{ALBUM_SQL} WHERE {where} GROUP BY al.id {having} ORDER BY {order} LIMIT ? OFFSET ?",
        (*args, size, offset),
    ).fetchall()


def h_get_album_list(p, c):
    return {"albumList": {"album": [album_dict(r, True) for r in _album_list(p, c)]}}


def h_get_album_list2(p, c):
    return {"albumList2": {"album": [album_dict(r) for r in _album_list(p, c)]}}


def h_get_random_songs(p, c):
    size = min(p.int("size", 10), 500)
    where, args = ["1=1"], []
    if p.get("genre"):
        where.append("t.genre = ?")
        args.append(p.get("genre"))
    if p.get("fromYear"):
        where.append("t.year >= ?")
        args.append(p.int("fromYear"))
    if p.get("toYear"):
        where.append("t.year <= ?")
        args.append(p.int("toYear"))
    songs = tracks_where(c, " AND ".join(where), tuple(args), "ORDER BY RANDOM()", f"LIMIT {size}")
    return {"randomSongs": {"song": songs}}


def h_get_songs_by_genre(p, c):
    count, offset = min(p.int("count", 10), 500), p.int("offset", 0)
    songs = tracks_where(c, "t.genre = ?", (p.req("genre"),), TRACK_ORDER, f"LIMIT {count} OFFSET {offset}")
    return {"songsByGenre": {"song": songs}}


def h_get_genres(p, c):
    rows = c.execute(
        """SELECT genre, COUNT(*) AS songs, COUNT(DISTINCT album_id) AS albums FROM tracks
           WHERE genre IS NOT NULL AND genre != '' GROUP BY genre ORDER BY genre COLLATE NOCASE"""
    )
    return {"genres": {"genre": [
        {"value": r["genre"], "songCount": r["songs"], "albumCount": r["albums"]} for r in rows
    ]}}


def _search(p, c):
    q = (p.get("query") or "").strip().strip('"').strip()
    terms = [t for t in q.split() if t not in ("*",)]

    def like(cols: list[str]) -> tuple[str, list]:
        if not terms:
            return "1=1", []
        parts, args = [], []
        for term in terms:
            parts.append("(" + " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for col in cols) + ")")
            args += [f"%{db.like_escape(term.strip('*'))}%"] * len(cols)
        return " AND ".join(parts), args

    def page(name: str, default: int) -> tuple[int, int]:
        return min(p.int(f"{name}Count", default), 1000), p.int(f"{name}Offset", 0)

    ac, ao = page("artist", 20)
    bc, bo = page("album", 20)
    sc, so = page("song", 20)
    w, a = like(["ar.name"])
    artists = c.execute(f"{ARTIST_SQL} WHERE {w} GROUP BY ar.id ORDER BY ar.name COLLATE NOCASE LIMIT ? OFFSET ?",
                        (*a, ac, ao)).fetchall()
    w, a = like(["al.name", "ar.name"])
    albums = c.execute(f"{ALBUM_SQL} WHERE {w} GROUP BY al.id ORDER BY al.name COLLATE NOCASE LIMIT ? OFFSET ?",
                       (*a, bc, bo)).fetchall()
    w, a = like(["t.title", "t.artist", "t.album", "t.path"])
    songs = tracks_where(c, w, tuple(a), "ORDER BY t.title COLLATE NOCASE", f"LIMIT {sc} OFFSET {so}")
    return artists, albums, songs


def h_search2(p, c):
    artists, albums, songs = _search(p, c)
    return {"searchResult2": {
        "artist": [artist_dict(r) for r in artists],
        "album": [album_dict(r, True) for r in albums],
        "song": songs,
    }}


def h_search3(p, c):
    artists, albums, songs = _search(p, c)
    return {"searchResult3": {
        "artist": [artist_dict(r) for r in artists],
        "album": [album_dict(r) for r in albums],
        "song": songs,
    }}


def h_search(p, c):  # legacy search (v1)
    q = p.get("any") or p.get("title") or p.get("artist") or p.get("album") or ""
    p.m["query"] = [q]
    _, _, songs = _search(p, c)
    return {"searchResult": {"offset": 0, "totalHits": len(songs), "match": songs}}


def _star_items(p: Params) -> list[str]:
    items = []
    for raw in p.all("id"):
        prefix, n = parse_id(raw, "t", "d", "al", "ar")
        items.append(f"{prefix}{n}")
    for raw in p.all("albumId"):
        items.append(raw if raw.startswith("al") else f"al{raw}")
    for raw in p.all("artistId"):
        items.append(raw if raw.startswith("ar") else f"ar{raw}")
    return items


def h_star(p, c):
    for item in _star_items(p):
        c.execute("INSERT OR IGNORE INTO stars(item, created) VALUES(?, ?)", (item, db.now()))
    c.commit()
    return {}


def h_unstar(p, c):
    for item in _star_items(p):
        c.execute("DELETE FROM stars WHERE item=?", (item,))
    c.commit()
    return {}


def _starred(c):
    artists = c.execute(f"{ARTIST_SQL} WHERE s.created IS NOT NULL GROUP BY ar.id ORDER BY s.created DESC").fetchall()
    albums = c.execute(f"{ALBUM_SQL} WHERE s.created IS NOT NULL GROUP BY al.id ORDER BY s.created DESC").fetchall()
    songs = tracks_where(c, "s.created IS NOT NULL", (), "ORDER BY s.created DESC")
    folders = c.execute(
        """SELECT f.*, s.created AS starred FROM folders f JOIN stars s ON s.item='d'||f.id ORDER BY s.created DESC"""
    ).fetchall()
    return artists, albums, songs, folders


def h_get_starred(p, c):
    artists, albums, songs, folders = _starred(c)
    return {"starred": {
        "artist": [artist_dict(r) for r in artists],
        "album": [folder_child(r) for r in folders] + [album_dict(r, True) for r in albums],
        "song": songs,
    }}


def h_get_starred2(p, c):
    artists, albums, songs, _ = _starred(c)
    return {"starred2": {
        "artist": [artist_dict(r) for r in artists],
        "album": [album_dict(r) for r in albums],
        "song": songs,
    }}


def h_scrobble(p, c):
    if p.bool("submission", True):
        for raw in p.all("id"):
            _, n = parse_id(raw, "t")
            c.execute("UPDATE tracks SET play_count = play_count + 1, last_played = ? WHERE id=?", (db.now(), n))
        c.commit()
    return {}


def _playlist(c, pid: int, with_entries: bool) -> dict:
    pl = c.execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone()
    if pl is None:
        raise not_found("Playlist")
    entries = [
        song(r) for r in c.execute(
            f"{TRACK_SQL} JOIN playlist_tracks pt ON pt.track_id = t.id WHERE pt.playlist_id=? ORDER BY pt.position",
            (pid,),
        )
    ]
    d = _clean({
        "id": str(pid),
        "name": pl["name"],
        "comment": pl["comment"],
        "owner": settings.user,
        "public": bool(pl["public"]),
        "songCount": len(entries),
        "duration": sum(e.get("duration", 0) for e in entries),
        "created": pl["created"],
        "changed": pl["changed"],
        "coverArt": next((e["coverArt"] for e in entries if e.get("coverArt")), None),
    })
    if with_entries:
        d["entry"] = entries
    return d


def h_get_playlists(p, c):
    ids = [r["id"] for r in c.execute("SELECT id FROM playlists ORDER BY name COLLATE NOCASE")]
    return {"playlists": {"playlist": [_playlist(c, i, False) for i in ids]}}


def h_get_playlist(p, c):
    pid = p.int("id")
    if pid is None:
        raise SubsonicError(10, "Required parameter is missing: id")
    return {"playlist": _playlist(c, pid, True)}


def _set_tracks(c, pid: int, song_ids: list[str]) -> None:
    c.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (pid,))
    for pos, raw in enumerate(song_ids):
        _, n = parse_id(raw, "t")
        c.execute("INSERT INTO playlist_tracks(playlist_id, position, track_id) VALUES(?,?,?)", (pid, pos, n))


def h_create_playlist(p, c):
    pid = p.int("playlistId")
    if pid is not None:
        if c.execute("SELECT 1 FROM playlists WHERE id=?", (pid,)).fetchone() is None:
            raise not_found("Playlist")
        if p.get("name"):
            c.execute("UPDATE playlists SET name=? WHERE id=?", (p.get("name"), pid))
    else:
        name = p.req("name")
        pid = c.execute("INSERT INTO playlists(name, created, changed) VALUES(?,?,?)",
                        (name, db.now(), db.now())).lastrowid
    _set_tracks(c, pid, p.all("songId"))
    c.execute("UPDATE playlists SET changed=? WHERE id=?", (db.now(), pid))
    c.commit()
    return {"playlist": _playlist(c, pid, True)}


def h_update_playlist(p, c):
    pid = p.int("playlistId")
    if pid is None:
        raise SubsonicError(10, "Required parameter is missing: playlistId")
    pl = c.execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone()
    if pl is None:
        raise not_found("Playlist")
    if p.get("name") is not None:
        c.execute("UPDATE playlists SET name=? WHERE id=?", (p.get("name"), pid))
    if p.get("comment") is not None:
        c.execute("UPDATE playlists SET comment=? WHERE id=?", (p.get("comment"), pid))
    if p.get("public") is not None:
        c.execute("UPDATE playlists SET public=? WHERE id=?", (int(p.bool("public")), pid))
    current = [f"t{r['track_id']}" for r in
               c.execute("SELECT track_id FROM playlist_tracks WHERE playlist_id=? ORDER BY position", (pid,))]
    remove = {int(i) for i in p.all("songIndexToRemove") if i.isdigit()}
    current = [s for i, s in enumerate(current) if i not in remove] + p.all("songIdToAdd")
    _set_tracks(c, pid, current)
    c.execute("UPDATE playlists SET changed=? WHERE id=?", (db.now(), pid))
    c.commit()
    return {}


def h_delete_playlist(p, c):
    pid = p.int("id")
    c.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (pid,))
    c.execute("DELETE FROM playlists WHERE id=?", (pid,))
    c.commit()
    return {}


def _user() -> dict:
    roles = ("scrobblingEnabled", "adminRole", "settingsRole", "downloadRole", "uploadRole",
             "playlistRole", "coverArtRole", "commentRole", "streamRole")
    return {"username": settings.user, **{r: True for r in roles},
            "podcastRole": False, "jukeboxRole": False, "shareRole": False, "folder": [1]}


def h_get_user(p, c):
    return {"user": _user()}


def h_get_users(p, c):
    return {"users": {"user": [_user()]}}


def h_get_scan_status(p, c):
    busy = scanner.scanning or scanner.tagging or scanner.pending_tags() > 0
    return {"scanStatus": {"scanning": busy, "count": scanner.count}}


def h_start_scan(p, c):
    scanner.request()
    return {"scanStatus": {"scanning": True, "count": scanner.count}}


def h_extensions(p, c):
    return {"openSubsonicExtensions": [{"name": "formPost", "versions": [1]}]}


def _empty(key: str):
    return lambda p, c: {key: {}} if key else {}


# --- binary responses

def h_stream(p, c, request: Request):
    path, r = track_file(c, p.req("id"))
    fmt = (p.get("format") or "").lower()
    max_br = p.int("maxBitRate", 0) or 0
    offset = p.int("timeOffset", 0) or 0
    transcode = False
    if fmt and fmt != "raw" and fmt != (r["suffix"] or "").lower():
        transcode = True
    if fmt != "raw" and max_br and r["bitrate"] and max_br < r["bitrate"]:
        transcode = True
    if offset and fmt != "raw":
        transcode = True
    if not transcode:
        return FileResponse(path, media_type=content_type(r["suffix"]))

    target = "opus" if fmt == "opus" else "mp3"
    bitrate = max_br or (128 if target == "opus" else 192)
    codec = ["-c:a", "libopus", "-f", "ogg"] if target == "opus" else ["-c:a", "libmp3lame", "-f", "mp3"]
    cmd = ["ffmpeg", "-v", "error", "-ss", str(offset), "-i", str(path), "-map", "0:a:0", "-vn",
           "-b:a", f"{bitrate}k", *codec, "-"]

    def gen():
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while chunk := proc.stdout.read(64 * 1024):
                yield chunk
        finally:
            proc.kill()
            proc.wait()

    media = "audio/ogg" if target == "opus" else "audio/mpeg"
    return StreamingResponse(gen(), media_type=media)


def h_download(p, c, request: Request):
    path, r = track_file(c, p.req("id"))
    return FileResponse(path, media_type=content_type(r["suffix"]), filename=path.name)


def h_get_cover_art(p, c, request: Request):
    raw = p.req("id")
    size = p.int("size")
    data, key = cover_bytes(c, raw)
    if data is None:
        raise not_found("Cover art")
    body, media = resized(data, key, size)
    return Response(body, media_type=media, headers={"Cache-Control": "public, max-age=86400"})


def cover_bytes(c, raw: str) -> tuple[bytes | None, str]:
    # Strip prefixes some apps add, e.g. "pl-" playlists; we only know our own ids.
    prefix, n = parse_id(raw, "t", "d", "al", "ar")
    if prefix == "t":
        r = c.execute("SELECT path, folder_id, mtime FROM tracks WHERE id=?", (n,)).fetchone()
        if r is None:
            return None, ""
        data = extract_embedded(settings.music_dir / r["path"])
        if data:
            return data, f"t{n}:{r['mtime']}"
        return cover_bytes(c, f"d{r['folder_id']}")
    if prefix == "d":
        f = c.execute("SELECT path, cover FROM folders WHERE id=?", (n,)).fetchone()
        if f is None:
            return None, ""
        if f["cover"]:
            img = settings.music_dir / f["path"] / f["cover"]
            if img.is_file():
                return img.read_bytes(), f"d{n}:{img.stat().st_mtime}"
        # No image file: use the first embedded picture in this folder or below.
        like = db.like_escape(f["path"]) + "/%"
        t = c.execute(
            """SELECT id FROM tracks WHERE has_art=1 AND (folder_id=? OR path LIKE ? ESCAPE '\\')
               ORDER BY path LIMIT 1""",
            (n, like if f["path"] else "%"),
        ).fetchone()
        return cover_bytes(c, f"t{t['id']}") if t else (None, "")
    if prefix == "al":
        t = c.execute(
            "SELECT id, has_art, folder_id FROM tracks WHERE album_id=? ORDER BY has_art DESC, path LIMIT 1", (n,)
        ).fetchone()
        if t is None:
            return None, ""
        return cover_bytes(c, f"t{t['id']}")
    t = c.execute(
        "SELECT id FROM tracks WHERE artist_id=? ORDER BY has_art DESC, path LIMIT 1", (n,)
    ).fetchone()
    return cover_bytes(c, f"t{t['id']}") if t else (None, "")


HANDLERS = {
    "ping": h_ping,
    "getLicense": h_get_license,
    "getMusicFolders": h_get_music_folders,
    "getIndexes": h_get_indexes,
    "getMusicDirectory": h_get_music_directory,
    "getArtists": h_get_artists,
    "getArtist": h_get_artist,
    "getAlbum": h_get_album,
    "getSong": h_get_song,
    "getAlbumList": h_get_album_list,
    "getAlbumList2": h_get_album_list2,
    "getRandomSongs": h_get_random_songs,
    "getSongsByGenre": h_get_songs_by_genre,
    "getGenres": h_get_genres,
    "search": h_search,
    "search2": h_search2,
    "search3": h_search3,
    "star": h_star,
    "unstar": h_unstar,
    "getStarred": h_get_starred,
    "getStarred2": h_get_starred2,
    "scrobble": h_scrobble,
    "getPlaylists": h_get_playlists,
    "getPlaylist": h_get_playlist,
    "createPlaylist": h_create_playlist,
    "updatePlaylist": h_update_playlist,
    "deletePlaylist": h_delete_playlist,
    "getUser": h_get_user,
    "getUsers": h_get_users,
    "getScanStatus": h_get_scan_status,
    "startScan": h_start_scan,
    "getOpenSubsonicExtensions": h_extensions,
    # Features we don't have: answer politely with empty results.
    "getNowPlaying": _empty("nowPlaying"),
    "getArtistInfo": _empty("artistInfo"),
    "getArtistInfo2": _empty("artistInfo2"),
    "getAlbumInfo": _empty("albumInfo"),
    "getAlbumInfo2": _empty("albumInfo"),
    "getSimilarSongs": _empty("similarSongs"),
    "getSimilarSongs2": _empty("similarSongs2"),
    "getTopSongs": _empty("topSongs"),
    "getLyrics": _empty("lyrics"),
    "getLyricsBySongId": _empty("lyricsList"),
    "getPodcasts": _empty("podcasts"),
    "getNewestPodcasts": _empty("newestPodcasts"),
    "getInternetRadioStations": _empty("internetRadioStations"),
    "getBookmarks": _empty("bookmarks"),
    "getPlayQueue": _empty(""),
    "savePlayQueue": _empty(""),
    "getShares": _empty("shares"),
    "getVideos": _empty("videos"),
    "getChatMessages": _empty("chatMessages"),
    "setRating": _empty(""),
}

BINARY = {"stream": h_stream, "download": h_download, "getCoverArt": h_get_cover_art}


@router.api_route("/rest/{method}", methods=["GET", "POST", "HEAD"])
async def subsonic(method: str, request: Request):
    method = method.removesuffix(".view")
    multi: dict[str, list[str]] = {}
    for k, v in request.query_params.multi_items():
        multi.setdefault(k, []).append(v)
    if request.method == "POST" and "form" in request.headers.get("content-type", ""):
        form = await request.form()
        for k, v in form.multi_items():
            if isinstance(v, str):
                multi.setdefault(k, []).append(v)
    p = Params(multi)

    def run():
        c = db.conn()
        check_auth(p)
        if method in BINARY:
            return BINARY[method](p, c, request)
        handler = HANDLERS.get(method)
        if handler is None:
            raise SubsonicError(0, f"Not implemented: {method}")
        return handler(p, c)

    try:
        result = await run_in_threadpool(run)
    except SubsonicError as e:
        return render({"error": {"code": e.code, "message": e.message}}, p, status="failed")
    except Exception as e:  # keep apps alive on unexpected errors
        log.exception("subsonic %s failed", method)
        return render({"error": {"code": 0, "message": str(e)}}, p, status="failed")
    if isinstance(result, Response):
        return result
    return render(result, p)
