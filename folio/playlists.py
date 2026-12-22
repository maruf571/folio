"""Playlists: shared by the web UI and the Subsonic API, so phone apps see the same ones."""

from . import db


def track_ids(c, pid: int) -> list[int]:
    return [r["track_id"] for r in c.execute(
        "SELECT track_id FROM playlist_tracks WHERE playlist_id=? ORDER BY position, rowid", (pid,))]


def set_tracks(c, pid: int, ids: list[int]) -> None:
    c.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (pid,))
    c.executemany("INSERT INTO playlist_tracks(playlist_id, position, track_id) VALUES(?,?,?)",
                  [(pid, pos, i) for pos, i in enumerate(ids)])
    c.execute("UPDATE playlists SET changed=? WHERE id=?", (db.now(), pid))


def create(c, name: str) -> int:
    return c.execute("INSERT INTO playlists(name, created, changed) VALUES(?,?,?)",
                     (name, db.now(), db.now())).lastrowid


def delete(c, pid: int) -> None:
    # SQLite reuses ids, so nothing of this playlist may be left for the next one
    for table in ("playlist_tracks", "lost_playlist_tracks"):
        c.execute(f"DELETE FROM {table} WHERE playlist_id=?", (pid,))
    c.execute("DELETE FROM playlists WHERE id=?", (pid,))


def expand(c, paths: list[str]) -> list[int]:
    """Song ids for a selection of songs and folders; a folder stands for every song inside it."""
    out: list[int] = []
    for p in paths:
        p = p.strip("/")
        if not p:
            continue
        rows = c.execute("SELECT id FROM tracks WHERE path=?", (p,)).fetchall() or c.execute(
            """SELECT id FROM tracks WHERE path LIKE ? ESCAPE '\\'
               ORDER BY folder_id, coalesce(disc_no, 1), coalesce(track_no, 9999), lower(path)""",
            (db.like_escape(p) + "/%",)).fetchall()
        out += [r["id"] for r in rows]
    return list(dict.fromkeys(out))


def remember_lost(c) -> None:
    """Songs about to be dropped from the library (trashed, or their disk is away): keep their
    places, by path, so they return to their playlists when the file comes back."""
    c.execute("""INSERT INTO lost_playlist_tracks(path, playlist_id, position)
                 SELECT t.path, pt.playlist_id, pt.position FROM playlist_tracks pt
                 JOIN tracks t ON t.id = pt.track_id WHERE t.seen=0""")


def restore_lost(c) -> None:
    c.execute("DELETE FROM playlist_tracks WHERE track_id NOT IN (SELECT id FROM tracks)")
    c.execute("""INSERT INTO playlist_tracks(playlist_id, position, track_id)
                 SELECT l.playlist_id, l.position, t.id FROM lost_playlist_tracks l
                 JOIN tracks t ON t.path = l.path JOIN playlists p ON p.id = l.playlist_id
                 WHERE NOT EXISTS (SELECT 1 FROM playlist_tracks x
                                   WHERE x.playlist_id = l.playlist_id AND x.track_id = t.id)""")
    c.execute("DELETE FROM lost_playlist_tracks WHERE path IN (SELECT path FROM tracks)")
