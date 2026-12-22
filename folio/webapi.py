"""JSON API for the web UI: file manager, tag editor, downloads, status."""

import hmac
import os
import shutil
import time
from pathlib import Path

import mutagen
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import db
from .artwork import IMAGE_EXT
from .config import settings
from . import links, playlists
from .downloader import downloader, resolve_folder, search
from .names import find_in_library
from .scanner import content_type, is_audio, scanner
from .sources import expand, is_supported

_basic = HTTPBasic(realm="Folio")


def require_user(creds: HTTPBasicCredentials = Depends(_basic)) -> str:
    ok = hmac.compare_digest(creds.username.encode(), settings.user.encode()) and hmac.compare_digest(
        creds.password.encode(), settings.password.encode()
    )
    if not ok:
        raise HTTPException(401, "Wrong username or password", headers={"WWW-Authenticate": 'Basic realm="Folio"'})
    return creds.username


router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


# ---------------------------------------------------------------- paths

def resolve(rel: str | None, must_exist: bool = True) -> Path:
    root = settings.music_dir
    rel = (rel or "").strip().strip("/")
    p = (root / rel).resolve()
    if p != root and root not in p.parents:
        raise HTTPException(400, "Path is outside the music library")
    if any(part.startswith(".") for part in p.relative_to(root).parts):
        raise HTTPException(400, "Hidden paths are not allowed")
    if must_exist and not p.exists():
        raise HTTPException(404, f"Not found: {rel}")
    return p


def rel_of(p: Path) -> str:
    r = p.relative_to(settings.music_dir).as_posix()
    return "" if r == "." else r


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(400, "Invalid name")
    return name


def relocate_in_db(old: str, new: str, is_dir: bool) -> None:
    """Keep ids (stars, play counts, playlists) when files move."""
    c = db.conn()
    if is_dir:
        n = len(old) + 2
        like = db.like_escape(old) + "/%"
        c.execute("UPDATE tracks SET path = ? || substr(path, ?) WHERE path LIKE ? ESCAPE '\\'", (new + "/", n, like))
        c.execute(
            """UPDATE folders SET path = CASE WHEN path = ? THEN ? ELSE ? || substr(path, ?) END
               WHERE path = ? OR path LIKE ? ESCAPE '\\'""",
            (old, new, new + "/", n, old, like),
        )
    else:
        c.execute("UPDATE tracks SET path=? WHERE path=?", (new, old))
    c.commit()
    if is_dir:
        links.relocate(old, new)


# ---------------------------------------------------------------- browse

IS_FAVORITE = "EXISTS (SELECT 1 FROM stars WHERE item = 't' || tracks.id) AS favorite"


@router.get("/list")
def list_dir(path: str = ""):
    d = resolve(path)
    if not d.is_dir():
        raise HTTPException(400, "Not a folder")
    rel = rel_of(d)
    c = db.conn()
    tracks = {r["path"]: r for r in c.execute(
        "SELECT id, path, title, artist, album, album_artist, year, track_no, disc_no, duration, bitrate, has_art, "
        f"{IS_FAVORITE} "
        "FROM tracks WHERE folder_id = "
        "(SELECT id FROM folders WHERE path=?)", (rel,))}
    # Subfolder sizes come from the library database: opening every subfolder on network
    # storage made big folders take a minute to list. A folder created since the last scan
    # has no count yet.
    counts = {r["path"]: r["n"] for r in c.execute(
        """SELECT f.path, (SELECT COUNT(*) FROM folders s WHERE s.parent_id = f.id)
                        + (SELECT COUNT(*) FROM tracks t WHERE t.folder_id = f.id) AS n
           FROM folders f WHERE f.parent_id = (SELECT id FROM folders WHERE path=?)""", (rel,))}
    here = c.execute("""SELECT cover IS NOT NULL OR EXISTS (SELECT 1 FROM tracks t WHERE t.folder_id = f.id AND t.has_art = 1)
                        AS art FROM folders f WHERE path=?""", (rel,)).fetchone()
    entries = []
    with os.scandir(d) as it:
        for e in it:
            if e.name.startswith("."):
                continue
            erel = f"{rel}/{e.name}" if rel else e.name
            try:
                is_dir = e.is_dir()  # from the directory listing itself, no extra request
            except OSError:
                continue
            if is_dir:
                entries.append({"name": e.name, "path": erel, "type": "dir", "count": counts.get(erel)})
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            item = {"name": e.name, "path": erel, "type": "file", "size": st.st_size, "mtime": st.st_mtime}
            item["audio"] = is_audio(e.name)
            t = tracks.get(erel)
            if t is not None:
                item["track"] = {k: t[k] for k in ("id", "title", "artist", "album", "album_artist", "year",
                                                   "track_no", "disc_no", "duration", "bitrate", "has_art")}
                item["track"]["favorite"] = bool(t["favorite"])
            entries.append(item)
    entries.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    parent = None if rel == "" else rel.rsplit("/", 1)[0] if "/" in rel else ""
    return {"path": rel, "parent": parent, "entries": entries, "art": bool(here and here["art"]),
            "link": links.get(rel)}


@router.get("/find")
def find(q: str, limit: int = 300):
    """Folders whose name, and songs whose title, artist, album or file name, contain every
    word of q (any case). Uses the library database, so it never touches the disk."""
    words = [w for w in q.split() if w][:8]
    if not words:
        return {"q": q, "entries": [], "more": False}
    c = db.conn()
    like = lambda w: f"%{db.like_escape(w)}%"
    entries = []
    f_where = " AND ".join("f.name LIKE ? ESCAPE '\\'" for _ in words)
    for r in c.execute(
            f"""SELECT f.path, f.name,
                       (SELECT COUNT(*) FROM folders s WHERE s.parent_id = f.id)
                     + (SELECT COUNT(*) FROM tracks t WHERE t.folder_id = f.id) AS n
                FROM folders f WHERE f.path != '' AND {f_where}
                ORDER BY lower(f.name), f.path LIMIT ?""", [like(w) for w in words] + [limit + 1]):
        entries.append({"name": r["name"], "path": r["path"], "type": "dir", "count": r["n"],
                        "dir": r["path"].rsplit("/", 1)[0] if "/" in r["path"] else ""})
    more = len(entries) > limit
    entries = entries[:limit]
    t_where = " AND ".join(
        "(coalesce(title,'') || ' ' || coalesce(artist,'') || ' ' || coalesce(album,'') || ' ' || "
        # the file name only: matching the whole path would list every song inside a matching folder
        "substr(path, length(rtrim(path, replace(path, '/', ''))) + 1))"
        " LIKE ? ESCAPE '\\'" for _ in words)
    rows = c.execute(
        f"""SELECT id, path, title, artist, album, duration, bitrate, has_art, size, mtime, {IS_FAVORITE} FROM tracks
            WHERE {t_where} ORDER BY lower(coalesce(title, path)), path LIMIT ?""",
        [like(w) for w in words] + [limit + 1]).fetchall()
    more = more or len(rows) > limit
    entries += [_song_entry(t) for t in rows[:limit]]
    return {"q": q, "entries": entries, "more": more}


@router.get("/random")
def random_songs(limit: int = 50):
    """Random songs from the whole library. Songs whose tags were read but that have no
    length are left out: they are broken, or not really audio a browser can play."""
    rows = db.conn().execute(
        f"""SELECT id, path, title, artist, album, duration, bitrate, has_art, size, mtime, {IS_FAVORITE} FROM tracks
            WHERE NOT (tagged AND coalesce(duration, 0) = 0) ORDER BY RANDOM() LIMIT ?""",
        [max(1, min(limit, 200))])
    return {"entries": [_song_entry(t) for t in rows]}


@router.get("/songs")
def songs_inside(path: str, limit: int = 1000):
    """Every song in a folder and the folders inside it, in album order, to play them all."""
    c = db.conn()
    ids = playlists.expand(c, [rel_of(resolve(path))])[:max(1, min(limit, 1000))]
    rows = {t["id"]: t for t in c.execute(
        f"""SELECT id, path, title, artist, album, duration, bitrate, has_art, size, mtime, {IS_FAVORITE}
            FROM tracks WHERE id IN ({",".join("?" * len(ids))})""", ids)}
    return {"entries": [_song_entry(rows[i]) for i in ids if i in rows]}


def _song_entry(t) -> dict:
    """A song as the file list shows it, plus the folder it is in."""
    name = t["path"].rsplit("/", 1)[-1]
    track = {k: t[k] for k in ("id", "title", "artist", "album", "duration", "bitrate", "has_art")}
    return {
        "name": name, "path": t["path"], "type": "file", "size": t["size"], "mtime": t["mtime"],
        "audio": is_audio(name), "dir": t["path"].rsplit("/", 1)[0] if "/" in t["path"] else "",
        "track": {**track, "favorite": bool(t["favorite"])},
    }


class PathsBody(BaseModel):
    paths: list[str]


class FavoriteBody(BaseModel):
    id: int
    on: bool


@router.get("/favorites")
def favorites():
    """Favorite songs, newest first. The same list as "starred" songs in Subsonic apps."""
    rows = db.conn().execute(
        """SELECT t.id, t.path, t.title, t.artist, t.album, t.duration, t.bitrate, t.has_art, t.size, t.mtime,
                  1 AS favorite
           FROM stars s JOIN tracks t ON s.item = 't' || t.id ORDER BY s.created DESC, s.rowid DESC""")
    return {"entries": [_song_entry(t) for t in rows]}


@router.post("/favorites")
def set_favorite(body: FavoriteBody):
    c = db.conn()
    if not c.execute("SELECT 1 FROM tracks WHERE id=?", (body.id,)).fetchone():
        raise HTTPException(404, "That song is no longer in the library")
    if body.on:
        c.execute("INSERT OR IGNORE INTO stars(item, created) VALUES(?, ?)", (f"t{body.id}", db.now()))
    else:
        c.execute("DELETE FROM stars WHERE item=?", (f"t{body.id}",))
    c.commit()
    return {"id": body.id, "favorite": body.on}


SONG_COLUMNS = "t.id, t.path, t.title, t.artist, t.album, t.duration, t.bitrate, t.has_art, t.size, t.mtime"
SONG_FAVORITE = "EXISTS (SELECT 1 FROM stars WHERE item = 't' || t.id) AS favorite"


@router.get("/recent")
def recent():
    """The songs added to the library last, newest first."""
    rows = db.conn().execute(
        f"""SELECT {SONG_COLUMNS}, {SONG_FAVORITE} FROM tracks t
            ORDER BY t.created DESC, t.mtime DESC, t.path LIMIT 100""")
    return {"entries": [_song_entry(t) for t in rows]}


@router.get("/most-played")
def most_played():
    """The songs played most, here and in Subsonic apps."""
    rows = db.conn().execute(
        f"""SELECT {SONG_COLUMNS}, t.play_count, {SONG_FAVORITE} FROM tracks t
            WHERE t.play_count > 0 ORDER BY t.play_count DESC, t.last_played DESC LIMIT 100""")
    return {"entries": [{**_song_entry(t), "plays": t["play_count"]} for t in rows]}


class PlayedBody(BaseModel):
    id: int


@router.post("/played")
def played(body: PlayedBody):
    """The web player calls this once a song has been listened to, like a phone app's scrobble."""
    c = db.conn()
    c.execute("UPDATE tracks SET play_count = play_count + 1, last_played = ? WHERE id=?", (db.now(), body.id))
    c.commit()
    return {}


# ---------------------------------------------------------------- playlists

class PlaylistBody(BaseModel):
    name: str
    paths: list[str] = []


class IdsBody(BaseModel):
    ids: list[int]


def _playlist_name(name: str) -> str:
    name = " ".join((name or "").split())[:200]
    if not name:
        raise HTTPException(400, "Name required")
    return name


def _playlist(c, pid: int):
    pl = c.execute("SELECT id, name FROM playlists WHERE id=?", (pid,)).fetchone()
    if pl is None:
        raise HTTPException(404, "That playlist no longer exists")
    return pl


def _add_songs(c, pid: int, paths: list[str]) -> dict:
    """Adds songs, and all songs inside folders, at the end. Songs already there aren't added twice."""
    current = playlists.track_ids(c, pid)
    ids, have = playlists.expand(c, paths), set(current)
    new = [i for i in ids if i not in have]
    if new:
        playlists.set_tracks(c, pid, current + new)
    return {"added": len(new), "already": len(ids) - len(new)}


@router.get("/playlists")
def list_playlists():
    rows = db.conn().execute(
        """SELECT p.id, p.name, COUNT(t.id) AS n, COALESCE(SUM(t.duration), 0) AS duration
           FROM playlists p LEFT JOIN playlist_tracks pt ON pt.playlist_id = p.id
           LEFT JOIN tracks t ON t.id = pt.track_id
           GROUP BY p.id ORDER BY p.name COLLATE NOCASE""")
    return {"entries": [{"type": "playlist", "id": r["id"], "name": r["name"], "path": f"playlist/{r['id']}",
                         "count": r["n"], "duration": r["duration"]} for r in rows]}


@router.post("/playlists")
def create_playlist(body: PlaylistBody):
    c = db.conn()
    name = _playlist_name(body.name)
    pid = playlists.create(c, name)
    added = _add_songs(c, pid, body.paths)
    c.commit()
    return {"id": pid, "name": name, **added}


@router.get("/playlists/{pid}")
def get_playlist(pid: int):
    c = db.conn()
    pl = _playlist(c, pid)
    rows = c.execute(
        f"""SELECT {SONG_COLUMNS}, {SONG_FAVORITE} FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
            WHERE pt.playlist_id=? ORDER BY pt.position, pt.rowid""", (pid,))
    return {"id": pid, "name": pl["name"], "entries": [_song_entry(t) for t in rows]}


@router.post("/playlists/{pid}/rename")
def rename_playlist(pid: int, body: PlaylistBody):
    c = db.conn()
    _playlist(c, pid)
    name = _playlist_name(body.name)
    c.execute("UPDATE playlists SET name=?, changed=? WHERE id=?", (name, db.now(), pid))
    c.commit()
    return {"id": pid, "name": name}


@router.post("/playlists/{pid}/delete")
def delete_playlist(pid: int):
    c = db.conn()
    _playlist(c, pid)
    playlists.delete(c, pid)
    c.commit()
    return {}


@router.post("/playlists/{pid}/add")
def add_to_playlist(pid: int, body: PathsBody):
    c = db.conn()
    pl = _playlist(c, pid)
    added = _add_songs(c, pid, body.paths)
    c.commit()
    return {"id": pid, "name": pl["name"], **added}


@router.post("/playlists/{pid}/remove")
def remove_from_playlist(pid: int, body: IdsBody):
    c = db.conn()
    _playlist(c, pid)
    gone = set(body.ids)
    playlists.set_tracks(c, pid, [i for i in playlists.track_ids(c, pid) if i not in gone])
    c.commit()
    return {}


@router.post("/playlists/{pid}/order")
def order_playlist(pid: int, body: IdsBody):
    c = db.conn()
    _playlist(c, pid)
    if sorted(playlists.track_ids(c, pid)) != sorted(body.ids):  # e.g. a phone app added a song meanwhile
        raise HTTPException(409, "The playlist was changed somewhere else, so it was loaded again")
    playlists.set_tracks(c, pid, body.ids)
    c.commit()
    return {}


@router.get("/folders")
def all_folders():
    root = settings.music_dir
    out = [""]
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = sorted((x for x in dirnames if not x.startswith(".")), key=str.lower)
        for name in dirnames:
            out.append(rel_of(Path(dirpath) / name))
    return {"folders": sorted(out, key=str.lower)}


@router.get("/raw")
def raw_file(path: str):
    p = resolve(path)
    if not p.is_file():
        raise HTTPException(400, "Not a file")
    return FileResponse(p, media_type=content_type(p.suffix.lstrip(".")))


@router.get("/cover")
def cover(path: str, size: int = 120):
    """Cover of a song (embedded art), or of a folder (its cover image file, else the art
    of its first song that has some), scaled to `size` px and cached."""
    from fastapi.responses import Response

    from .artwork import cached_resized, extract_embedded

    size = max(32, min(size, 800))
    p = resolve(path)
    src, load = p, lambda: extract_embedded(p)
    if p.is_dir():
        c = db.conn()
        row = c.execute("SELECT id, cover FROM folders WHERE path=?", (rel_of(p),)).fetchone()
        if not row:
            raise HTTPException(404, "No cover")
        img = p / row["cover"] if row["cover"] else None
        if img is not None and img.is_file():
            src, load = img, img.read_bytes
        else:
            t = c.execute("SELECT path FROM tracks WHERE folder_id=? AND has_art=1 ORDER BY path LIMIT 1",
                          (row["id"],)).fetchone()
            if not t:
                raise HTTPException(404, "No cover")
            song = resolve(t["path"])
            src, load = song, lambda: extract_embedded(song)
    try:
        key = f"web:{rel_of(src)}:{src.stat().st_mtime}"
    except OSError:
        raise HTTPException(404, "No cover")
    out = cached_resized(key, size, load)
    if not out:
        raise HTTPException(404, "No cover")
    return Response(out[0], media_type=out[1], headers={"Cache-Control": "max-age=86400"})


# ---------------------------------------------------------------- file operations

class PathBody(BaseModel):
    path: str


class RenameBody(BaseModel):
    path: str
    name: str


class MoveBody(BaseModel):
    paths: list[str]
    dest: str



@router.post("/mkdir")
def mkdir(body: PathBody):
    parts = [check_name(x) for x in body.path.strip("/").split("/") if x]
    if not parts:
        raise HTTPException(400, "Folder name required")
    p = resolve("/".join(parts), must_exist=False)
    if p.exists():
        raise HTTPException(409, "A file or folder with that name already exists")
    with scanner.lock:
        p.mkdir(parents=True)
    scanner.request()
    return {"path": rel_of(p)}


@router.post("/rename")
def rename(body: RenameBody):
    src = resolve(body.path)
    if src == settings.music_dir:
        raise HTTPException(400, "Cannot rename the library root")
    name = check_name(body.name)
    if src.is_file() and not Path(name).suffix and src.suffix:
        name += src.suffix  # keep the extension if the user left it off
    dst = src.with_name(name)
    if dst.exists() and dst != src:
        raise HTTPException(409, "A file or folder with that name already exists")
    with scanner.lock:
        is_dir = src.is_dir()
        src.rename(dst)
        relocate_in_db(rel_of(src), rel_of(dst), is_dir)
    scanner.request()
    return {"path": rel_of(dst)}


@router.post("/move")
def move(body: MoveBody):
    dest = resolve(body.dest)
    if not dest.is_dir():
        raise HTTPException(400, "Destination is not a folder")
    moved, errors = [], []
    with scanner.lock:
        for rel in body.paths:
            try:
                src = resolve(rel)
                if src == settings.music_dir:
                    raise HTTPException(400, "Cannot move the library root")
                if src.is_dir() and (dest == src or src in dest.parents):
                    raise HTTPException(400, "Cannot move a folder into itself")
                target = dest / src.name
                if target == src:
                    continue
                if target.exists():
                    raise HTTPException(409, f"'{src.name}' already exists in the destination")
                is_dir = src.is_dir()
                shutil.move(str(src), target)
                relocate_in_db(rel_of(src), rel_of(target), is_dir)
                moved.append(rel_of(target))
            except HTTPException as e:
                errors.append(f"{rel}: {e.detail}")
    scanner.request()
    return {"moved": moved, "errors": errors}


@router.post("/delete")
def delete(body: PathsBody):
    """Move to trash (MUSIC_DIR/.trash). Nothing is erased until the trash is emptied."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    deleted, trashed = [], []
    with scanner.lock:
        for rel in body.paths:
            src = resolve(rel)
            if src == settings.music_dir:
                raise HTTPException(400, "Cannot delete the library root")
            target = settings.trash_dir / stamp / rel_of(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), target)
            deleted.append(rel_of(src))
            trashed.append(f"{stamp}/{deleted[-1]}")
    scanner.request()
    return {"deleted": deleted, "trashed": trashed}  # trashed: what /trash/restore takes, for Undo


@router.get("/trash")
def trash_list():
    items = []
    if settings.trash_dir.exists():
        for batch in sorted(settings.trash_dir.iterdir(), reverse=True):
            if not batch.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(batch):
                here = Path(dirpath)
                # An item is a top-level thing that was deleted: the deepest path that isn't just a parent shell.
                for name in dirnames + filenames:
                    p = here / name
                    original = p.relative_to(batch).as_posix()
                    if _is_deleted_item(batch, p):
                        items.append({"id": f"{batch.name}/{original}", "original": original,
                                      "deleted": batch.name, "type": "dir" if p.is_dir() else "file"})
                dirnames[:] = [d for d in dirnames if not _is_deleted_item(batch, here / d)]
    return {"items": items}


def _is_deleted_item(batch: Path, p: Path) -> bool:
    # A folder that only exists in the trash to hold the deleted item's parent path is a shell:
    # it has a counterpart in the library. The deleted item itself does not.
    original = settings.music_dir / p.relative_to(batch)
    return not (p.is_dir() and original.is_dir())


@router.post("/trash/restore")
def trash_restore(body: PathsBody):
    restored = []
    with scanner.lock:
        for item in body.paths:
            src = (settings.trash_dir / item).resolve()
            if settings.trash_dir.resolve() not in src.parents or not src.exists():
                raise HTTPException(404, f"Not in trash: {item}")
            original = item.split("/", 1)[1]
            target = resolve(original, must_exist=False)
            if target.exists():
                raise HTTPException(409, f"'{original}' already exists")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), target)
            restored.append(original)
        _prune_empty(settings.trash_dir)
    scanner.request()
    return {"restored": restored}


@router.post("/trash/empty")
def trash_empty():
    with scanner.lock:
        if settings.trash_dir.exists():
            shutil.rmtree(settings.trash_dir)
        settings.trash_dir.mkdir(parents=True, exist_ok=True)
    return {"ok": True}


def _prune_empty(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        p = Path(dirpath)
        if p != root and not any(p.iterdir()):
            p.rmdir()


@router.post("/upload")
async def upload(path: str = Form(""), files: list[UploadFile] = File(...)):
    dest = resolve(path)
    if not dest.is_dir():
        raise HTTPException(400, "Destination is not a folder")
    saved, skipped = [], []
    for f in files:
        name = Path(f.filename or "").name
        if not name or name.startswith(".") or not (is_audio(name) or Path(name).suffix.lower() in IMAGE_EXT):
            skipped.append(name or "?")
            continue
        target = dest / name
        stem, suffix, n = target.stem, target.suffix, 2
        while target.exists():
            target = dest / f"{stem} ({n}){suffix}"
            n += 1
        part = target.with_name(f".{target.name}.part")  # hidden while uploading
        with part.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                out.write(chunk)
        await run_in_threadpool(part.rename, target)
        saved.append(rel_of(target))
    scanner.request()
    return {"saved": saved, "skipped": skipped}


# ---------------------------------------------------------------- tags

TAG_FIELDS = ("title", "artist", "album", "albumartist", "genre", "date", "tracknumber", "discnumber")


@router.get("/tags")
def get_tags(path: str):
    p = resolve(path)
    audio = mutagen.File(p, easy=True)
    if audio is None:
        raise HTTPException(400, "Not an audio file")
    tags = audio.tags or {}
    out = {}
    for k in TAG_FIELDS:
        try:
            v = tags.get(k)
        except Exception:
            v = None
        out[k] = str(v[0]) if v else ""
    return out


@router.post("/tags")
def set_tags(body: dict):
    p = resolve(body.get("path"))
    audio = mutagen.File(p, easy=True)
    if audio is None:
        raise HTTPException(400, "Not an audio file")
    if audio.tags is None:
        audio.add_tags()
    with scanner.lock:
        for k in TAG_FIELDS:
            if k not in body:
                continue
            v = (body.get(k) or "").strip()
            try:
                if v:
                    audio.tags[k] = [v]
                elif k in audio.tags:
                    del audio.tags[k]
            except (KeyError, ValueError) as e:
                raise HTTPException(400, f"Cannot set {k}: {e}")
        audio.save()
    scanner.request()
    return {"ok": True}


# ---------------------------------------------------------------- downloads

class DownloadBody(BaseModel):
    url: str
    folder: str | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    label: str | None = None
    source: str | None = None  # the pasted link this song was found with; the folder is linked to it


@router.get("/search")
def yt_search(q: str, source: str = "music"):
    if not q.strip():
        return {"results": []}
    try:
        q = expand(q)
        results = search(q, source)
    except Exception as e:
        raise HTTPException(502, f"Search failed: {str(e)[:300]}")
    for r in results:  # songs that look like they're already in the library (by name)
        r["in_library"] = find_in_library(r["guess_title"], r["guess_artist"])
    return {"results": results, "source": q if is_supported(q) else None}


@router.post("/downloads")
def add_download(body: DownloadBody):
    folder = body.folder if body.folder is not None else settings.download_dir
    try:
        folder = rel_of(resolve_folder(folder))
    except ValueError as e:
        raise HTTPException(400, str(e))
    link, linked = links.attach(folder, body.source) if body.source else (None, False)
    job = downloader.enqueue(body.url, folder, body.title, body.artist, body.album, body.label,
                             link_id=link["id"] if link else None)
    return {"id": job.id, "linked": linked}


@router.get("/downloads")
def list_downloads():
    return {"jobs": downloader.list()}


@router.post("/downloads/stop")
def stop_downloads():
    return {"stopped": downloader.stop_all()}


@router.post("/downloads/clear")
def clear_downloads():
    downloader.clear_finished()
    return {"ok": True}


class LinkBody(BaseModel):
    folder: str
    url: str | None = None


@router.get("/links")
def list_links():
    return {"links": links.all_links()}


@router.post("/links")
def set_link(body: LinkBody):
    d = resolve(body.folder)
    if not d.is_dir():
        raise HTTPException(400, "Not a folder")
    try:
        url = expand(body.url or "")
    except Exception as e:
        raise HTTPException(400, f"Could not open the link: {str(e)[:300]}")
    if not is_supported(url):
        raise HTTPException(400, "Paste a YouTube, SoundCloud or Spotify link")
    return links.set_link(rel_of(d), links.list_url(url) or url)


@router.post("/links/remove")
def remove_link(body: LinkBody):
    links.remove(rel_of(resolve(body.folder)))
    return {"ok": True}


@router.post("/links/check")
def check_link(body: LinkBody):
    try:
        return links.check(rel_of(resolve(body.folder)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Could not read the link: {str(e)[:300]}")


class LinkSong(BaseModel):
    id: str = Field(pattern=r"^[\w-]{1,40}$")
    title: str
    url: str


class LinkDownloadBody(BaseModel):
    folder: str
    songs: list[LinkSong]


@router.post("/links/download")
def download_link_songs(body: LinkDownloadBody):
    if not all(is_supported(s.url) for s in body.songs):
        raise HTTPException(400, "Only YouTube, SoundCloud and Spotify songs can be downloaded")
    try:
        return {"queued": links.download(rel_of(resolve(body.folder)), [s.model_dump() for s in body.songs])}
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/downloads/{job_id}/retry")
def retry_download(job_id: str):
    if downloader.retry(job_id) is None:
        raise HTTPException(404, "No failed job with that id")
    return {"ok": True}


# ---------------------------------------------------------------- status

@router.get("/status")
def status():
    c = db.conn()
    counts = c.execute(
        "SELECT (SELECT COUNT(*) FROM tracks) AS tracks, (SELECT COUNT(*) FROM folders) AS folders"
    ).fetchone()
    return {
        "scanning": scanner.scanning, "last_scan": scanner.last_scan,
        "tags_pending": scanner.pending_tags(), "tagging": scanner.tagging,
        "tracks": counts["tracks"], "folders": counts["folders"],
        "download_dir": settings.download_dir, "user": settings.user,
    }


@router.post("/scan")
def scan():
    scanner.request()
    return {"ok": True}
