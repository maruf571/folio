import hashlib
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

PASSWORD = "s3cret"


def make_audio(path: Path, title: str, artist: str, album: str, fmt: str = "mp3") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    codec = {"mp3": ["-c:a", "libmp3lame", "-q:a", "0"], "flac": ["-c:a", "flac"]}[fmt]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         *codec, "-metadata", f"title={title}", "-metadata", f"artist={artist}",
         "-metadata", f"album={album}", "-metadata", "track=1", str(path)],
        check=True,
    )


@pytest.fixture(scope="session")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("folio")
    music, data = root / "music", root / "data"
    make_audio(music / "Rock" / "Band A" / "song1.mp3", "First Song", "Band A", "Album A")
    make_audio(music / "Rock" / "Band A" / "song2.mp3", "Second Song", "Band A", "Album A")
    make_audio(music / "Bangla" / "gaan.flac", "Amar Gaan", "Shilpi", "Ekti Album", "flac")
    make_audio(music / "loose.mp3", "Loose Track", "Nobody", "")
    os.environ.update(MUSIC_DIR=str(music), DATA_DIR=str(data), FOLIO_USER="me",
                      FOLIO_PASSWORD=PASSWORD, SCAN_INTERVAL="3600")
    from fastapi.testclient import TestClient

    from folio.main import app
    from folio.scanner import scanner

    with TestClient(app) as c:
        scanner.scan()
        scanner.read_pending_tags()
        c.music = music
        yield c


def rest(client, method, **params):
    salt = "abc123"
    token = hashlib.md5((PASSWORD + salt).encode()).hexdigest()
    q = {"u": "me", "t": token, "s": salt, "v": "1.16.1", "c": "test", "f": "json", **params}
    r = client.get(f"/rest/{method}.view", params=q)
    assert r.status_code == 200
    return r


def ok(client, method, **params):
    body = rest(client, method, **params).json()["subsonic-response"]
    assert body["status"] == "ok", body
    return body


def rescan(client, tags=True):
    from folio.scanner import scanner

    scanner.scan()
    if tags:
        scanner.read_pending_tags()


def test_auth(client):
    assert ok(client, "ping")["openSubsonic"] is True
    r = client.get("/rest/ping", params={"u": "me", "p": "wrong", "f": "json"}).json()["subsonic-response"]
    assert r["status"] == "failed" and r["error"]["code"] == 40
    r = client.get("/rest/ping", params={"u": "me", "p": "enc:" + PASSWORD.encode().hex(), "f": "json"})
    assert r.json()["subsonic-response"]["status"] == "ok"


def test_xml_format(client):
    salt = "x"
    token = hashlib.md5((PASSWORD + salt).encode()).hexdigest()
    r = client.get("/rest/getIndexes", params={"u": "me", "t": token, "s": salt, "c": "t", "v": "1.16.1"})
    root = ET.fromstring(r.content)
    ns = "{http://subsonic.org/restapi}"
    assert root.attrib["status"] == "ok"
    names = [a.attrib["name"] for a in root.iter(f"{ns}artist")]
    assert names == ["Bangla", "Rock"]
    assert [c.attrib["title"] for c in root.iter(f"{ns}child")] == ["Loose Track"]


def test_folder_browsing_is_real_folders(client):
    idx = ok(client, "getIndexes")["indexes"]
    rock = next(a for i in idx["index"] for a in i["artist"] if a["name"] == "Rock")
    d = ok(client, "getMusicDirectory", id=rock["id"])["directory"]
    assert d["name"] == "Rock"
    assert [c["title"] for c in d["child"]] == ["Band A"] and d["child"][0]["isDir"] is True
    band = ok(client, "getMusicDirectory", id=d["child"][0]["id"])["directory"]
    titles = [c["title"] for c in band["child"]]
    assert titles == ["First Song", "Second Song"]
    s = band["child"][0]
    assert s["artist"] == "Band A" and s["suffix"] == "mp3" and s["path"] == "Rock/Band A/song1.mp3"
    assert s["contentType"] == "audio/mpeg"


def test_id3_views_and_search(client):
    artists = ok(client, "getArtists")["artists"]
    names = sorted(a["name"] for i in artists["index"] for a in i["artist"])
    assert names == ["Band A", "Nobody", "Shilpi"]
    albums = ok(client, "getAlbumList2", type="alphabeticalByName", size=50)["albumList2"]["album"]
    album_a = next(a for a in albums if a["name"] == "Album A")
    assert album_a["songCount"] == 2
    full = ok(client, "getAlbum", id=album_a["id"])["album"]
    assert len(full["song"]) == 2
    res = ok(client, "search3", query="gaan")["searchResult3"]
    assert [s["title"] for s in res["song"]] == ["Amar Gaan"]
    everything = ok(client, "search3", query='""', songCount=100)["searchResult3"]
    assert len(everything["song"]) == 4


def test_text_is_compressed_but_songs_are_not(client):
    gz = {"Accept-Encoding": "gzip"}
    for url in ("/", "/static/app.js", "/static/style.css"):
        r = client.get(url, headers=gz, auth=("me", PASSWORD))
        assert r.headers["content-encoding"] == "gzip" and "Accept-Encoding" in r.headers["vary"]
        assert int(r.headers.get("content-length", 0)) < len(r.content) / 2
        plain = client.get(url, headers={"Accept-Encoding": "identity"}, auth=("me", PASSWORD))
        assert "content-encoding" not in plain.headers and plain.content == r.content
    for title in ("First", "Amar"):  # an MP3 and a FLAC
        song = ok(client, "search3", query=title)["searchResult3"]["song"][0]
        q = {"u": "me", "p": PASSWORD, "id": song["id"]}
        r = client.get("/rest/stream", params=q, headers=gz)
        assert "content-encoding" not in r.headers and int(r.headers["content-length"]) == song["size"]
        r = client.get("/rest/stream", params=q, headers={**gz, "Range": "bytes=100-199"})
        assert r.status_code == 206 and "content-encoding" not in r.headers and len(r.content) == 100


def test_stream_and_range(client):
    song = ok(client, "search3", query="First")["searchResult3"]["song"][0]
    r = rest(client, "stream", id=song["id"])
    assert r.headers["content-type"] == "audio/mpeg" and len(r.content) == song["size"]
    r = client.get("/rest/stream", params={"u": "me", "p": PASSWORD, "id": song["id"]},
                   headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    r = rest(client, "stream", id=song["id"], format="mp3", maxBitRate=64)
    assert r.headers["content-type"] == "audio/mpeg" and len(r.content) > 1000


def test_star_scrobble_playlist(client):
    song = ok(client, "search3", query="Second")["searchResult3"]["song"][0]
    ok(client, "star", id=song["id"])
    assert [s["id"] for s in ok(client, "getStarred2")["starred2"]["song"]] == [song["id"]]
    ok(client, "scrobble", id=song["id"])
    assert ok(client, "getSong", id=song["id"])["song"]["playCount"] == 1
    pl = ok(client, "createPlaylist", name="Mix", songId=song["id"])["playlist"]
    assert pl["songCount"] == 1
    lists = ok(client, "getPlaylists")["playlists"]["playlist"]
    assert lists[0]["name"] == "Mix"


def test_cover_art_from_folder_image(client):
    from PIL import Image

    Image.new("RGB", (300, 300), "red").save(client.music / "Rock" / "Band A" / "cover.jpg")
    rescan(client)
    song = ok(client, "search3", query="First")["searchResult3"]["song"][0]
    r = rest(client, "getCoverArt", id=song["coverArt"], size=100)
    assert r.headers["content-type"] == "image/jpeg"


def auth():
    return ("me", PASSWORD)


def test_web_requires_login(client):
    assert client.get("/api/status").status_code == 401
    assert client.get("/").status_code == 401
    assert client.get("/", auth=auth()).status_code == 200


def test_file_manager_move_keeps_stars(client):
    song = ok(client, "search3", query="Second")["searchResult3"]["song"][0]
    a = auth()
    assert client.post("/api/mkdir", json={"path": "Favourites/2026"}, auth=a).status_code == 200
    r = client.post("/api/move", json={"paths": ["Rock/Band A/song2.mp3"], "dest": "Favourites/2026"}, auth=a)
    assert r.json()["moved"] == ["Favourites/2026/song2.mp3"]
    rescan(client)
    moved = ok(client, "getSong", id=song["id"])["song"]  # same id after the move
    assert moved["path"] == "Favourites/2026/song2.mp3" and moved.get("starred")
    listing = client.get("/api/list", params={"path": "Favourites/2026"}, auth=a).json()
    assert listing["entries"][0]["track"]["title"] == "Second Song"


def test_rename_folder_and_trash_restore(client):
    a = auth()
    r = client.post("/api/rename", json={"path": "Bangla", "name": "Bengali"}, auth=a)
    assert r.json()["path"] == "Bengali"
    rescan(client)
    names = [x["name"] for i in ok(client, "getIndexes")["indexes"]["index"] for x in i["artist"]]
    assert "Bengali" in names and "Bangla" not in names

    assert client.post("/api/delete", json={"paths": ["loose.mp3"]}, auth=a).status_code == 200
    rescan(client)
    assert ok(client, "getIndexes")["indexes"]["child"] == []
    items = client.get("/api/trash", auth=a).json()["items"]
    assert [i["original"] for i in items] == ["loose.mp3"]
    client.post("/api/trash/restore", json={"paths": [items[0]["id"]]}, auth=a)
    assert (client.music / "loose.mp3").exists()


def test_path_traversal_blocked(client):
    a = auth()
    assert client.get("/api/list", params={"path": "../"}, auth=a).status_code == 400
    assert client.post("/api/mkdir", json={"path": "../evil"}, auth=a).status_code == 400
    assert client.post("/api/move", json={"paths": ["loose.mp3"], "dest": "/etc"}, auth=a).status_code in (400, 404)


def test_upload_and_tags(client):
    a = auth()
    src = client.music.parent / "upload.mp3"
    make_audio(src, "Uploaded", "Someone", "X")
    with src.open("rb") as f:
        r = client.post("/api/upload", data={"path": "Rock"}, files=[("files", ("upload.mp3", f, "audio/mpeg"))], auth=a)
    assert r.json()["saved"] == ["Rock/upload.mp3"]
    r = client.post("/api/tags", json={"path": "Rock/upload.mp3", "title": "Renamed Title", "genre": "Rock"}, auth=a)
    assert r.status_code == 200
    assert client.get("/api/tags", params={"path": "Rock/upload.mp3"}, auth=a).json()["title"] == "Renamed Title"
    rescan(client)
    assert ok(client, "search3", query="Renamed")["searchResult3"]["song"][0]["genre"] == "Rock"


def test_scan_opens_each_new_file_once(client, monkeypatch):
    import builtins

    from folio import scanner as sc

    src = client.music / "OpenCount"
    for i in range(5):
        make_audio(src / f"t{i}.mp3", f"Count {i}", "Counter", "Opens")
    opened = []
    real_open = builtins.open

    def counting_open(file, *a, **k):
        if str(file).endswith(".mp3"):
            opened.append(str(file))
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", counting_open)
    rescan(client)
    monkeypatch.undo()
    new = [f for f in opened if "/OpenCount/" in f]
    assert sorted(new) == sorted(str(src / f"t{i}.mp3") for i in range(5))  # once each
    res = ok(client, "search3", query="Count", songCount=10)["searchResult3"]["song"]
    assert len([s for s in res if s["album"] == "Opens"]) == 5


def test_files_are_listed_before_tags_are_read(client, monkeypatch):
    import threading

    from folio import scanner as sc

    gate = threading.Event()  # hold the background tag reader until we've looked
    real = sc._safe_read
    monkeypatch.setattr(sc, "_safe_read", lambda p: (gate.wait(10), real(p))[1])
    make_audio(client.music / "Quick" / "Some Band - Fast Song.mp3", "Real Title", "Real Band", "Real Album")
    rescan(client, tags=False)
    idx = ok(client, "getIndexes")["indexes"]
    quick = next(a for i in idx["index"] for a in i["artist"] if a["name"] == "Quick")
    song = ok(client, "getMusicDirectory", id=quick["id"])["directory"]["child"][0]
    assert (song["title"], song["artist"]) == ("Fast Song", "Some Band")  # guessed from the file name
    assert rest(client, "stream", id=song["id"]).status_code == 200      # already playable
    assert ok(client, "getScanStatus")["scanStatus"]["scanning"] is True
    gate.set()
    sc.scanner.read_pending_tags()
    song = ok(client, "getSong", id=song["id"])["song"]
    assert (song["title"], song["artist"], song["album"]) == ("Real Title", "Real Band", "Real Album")
    assert song["duration"] == 3


def test_file_actions_work_while_tags_are_read(client, monkeypatch):
    import threading

    from folio import scanner as sc

    make_audio(client.music / "Slow" / "slow.mp3", "Slow", "Slow", "Slow")
    rescan(client, tags=False)
    gate = threading.Event()
    real = sc._safe_read
    monkeypatch.setattr(sc, "_safe_read", lambda p: (gate.wait(10), real(p))[1])
    reader = threading.Thread(target=sc.scanner.read_pending_tags)
    reader.start()
    try:
        r = client.post("/api/mkdir", json={"path": "MadeDuringTags"}, auth=auth())  # would hang if locked
        assert r.status_code == 200
    finally:
        gate.set()
        reader.join(15)
    assert not reader.is_alive()
    assert ok(client, "search3", query="Slow")["searchResult3"]["song"][0]["artist"] == "Slow"


def test_guess_from_filename():
    from folio.scanner import guess_from_filename as g

    assert g("Coldplay - Yellow") == ("Coldplay", "Yellow")
    assert g("01 - Yellow") == (None, "Yellow")
    assert g("03. Artist - Title") == ("Artist", "Title")
    assert g("50 Cent - In da Club") == ("50 Cent", "In da Club")
    assert g("Just A Title") == (None, "Just A Title")


def test_folder_counts_come_from_library(client):
    rescan(client)
    root = client.get("/api/list", auth=auth()).json()["entries"]
    rock = next(e for e in root if e["name"] == "Rock")
    on_disk = [x for x in (client.music / "Rock").iterdir()
               if not x.name.startswith(".") and (x.is_dir() or x.suffix == ".mp3")]
    assert rock["type"] == "dir" and rock["count"] == len(on_disk)
    client.post("/api/mkdir", json={"path": "BrandNew"}, auth=auth())
    from folio.scanner import scanner
    with scanner.lock:  # list before the rescan runs: no count yet, but still listed
        entry = next(e for e in client.get("/api/list", auth=auth()).json()["entries"] if e["name"] == "BrandNew")
    assert entry["type"] == "dir"


def test_library_find_folders_and_songs(client):
    rescan(client)
    (client.music / "Rock" / "Live 100%_Set").mkdir(exist_ok=True)
    rescan(client)
    find = lambda q: client.get("/api/find", params={"q": q}, auth=auth()).json()
    r = find("rock")  # folder by name, any case
    rock = next(e for e in r["entries"] if e["type"] == "dir" and e["path"] == "Rock")
    assert rock["dir"] == "" and rock["count"] >= 1
    assert not [e for e in find("ROCK")["entries"] if e["type"] == "file"]  # songs in Rock/ don't match by folder
    songs = [e for e in find("song")["entries"] if e["type"] == "file"]
    assert "Rock/Band A/song1.mp3" in {e["path"] for e in songs}  # (other tests move song2 around)
    assert all("song" in (e["name"] + " " + (e["track"]["title"] or "")).lower() for e in songs)
    assert all(e["track"]["title"] and e["dir"] == e["path"].rsplit("/", 1)[0] for e in songs)
    # every word must match, in any field (title + artist here)
    t = songs[0]["track"]
    both = find(f"{t['title'].split()[0]} {t['artist'].split()[0]}")["entries"]
    assert any(e["path"] == songs[0]["path"] for e in both)
    assert find(f"{t['title']} zzznomatch")["entries"] == []
    # % and _ are literal, not wildcards
    assert [e["path"] for e in find("100%_")["entries"]] == ["Rock/Live 100%_Set"]
    assert find("0%x")["entries"] == []
    assert find("   ")["entries"] == []
    assert client.get("/api/find", params={"q": "rock"}).status_code == 401


def test_name_matching_ignores_youtube_noise():
    from folio.names import norm

    assert norm("Tum Hi Ho (Official Video)") == norm("tum hi ho") == norm("TUM HI HO [HD] | Lyrics")
    assert norm("Kesariya (From \"Brahmastra\")") == norm("Kesariya")
    assert norm("Song (feat. X & Y)") == norm("Song ft. Z") == "song"
    assert norm("আমার সোনার বাংলা (Official Audio)") == "আমার সোনার বাংলা"
    assert norm("Live in Paris (Live)") != norm("Live in Paris")  # a live version is a different song


def test_search_marks_songs_already_in_library(client, monkeypatch):
    rescan(client)
    from folio import webapi

    fake = [{"id": "aaaaaaaaaaa", "url": "u1", "title": "Band A - First Song (Official Video)",
             "guess_title": "First Song", "guess_artist": "Band A", "channel": "x", "duration": 1, "thumbnail": ""},
            {"id": "bbbbbbbbbbb", "url": "u2", "title": "Something New", "guess_title": "Something New",
             "guess_artist": None, "channel": "x", "duration": 1, "thumbnail": ""},
            {"id": "ccccccccccc", "url": "u3", "title": "First Song", "guess_title": "First Song",
             "guess_artist": "Other Band", "channel": "x", "duration": 1, "thumbnail": ""}]
    monkeypatch.setattr(webapi, "search", lambda q, source: [dict(r) for r in fake])
    res = client.get("/api/search", params={"q": "x"}, auth=auth()).json()["results"]
    assert res[0]["in_library"] and res[0]["in_library"].endswith("song1.mp3")
    assert res[1]["in_library"] is None
    assert res[2]["in_library"] is None  # same title, different artist


def test_download_skips_a_song_the_folder_already_has(client, monkeypatch):
    rescan(client)
    from folio import downloader as dl

    calls = []

    class FakeYDL:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download=False):
            return {"id": "ddddddddddd", "title": "Band A - First Song (Official Video)", "channel": "Band A"}
        def process_ie_result(self, info, download=True):
            calls.append(info["id"])
            raise RuntimeError("stop here: the audio download is not part of this test")

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    job = dl.Job(url="https://youtu.be/ddddddddddd", folder="Rock/Band A")
    if not (client.music / "Rock/Band A/song1.mp3").exists():
        pytest.skip("another test moved song1")
    dl.downloader._run(job)
    assert job.status == "skipped" and calls == []
    # "Download anyway" goes ahead
    job.force = True
    with pytest.raises(RuntimeError):
        dl.downloader._run(job)
    assert calls == ["ddddddddddd"]
    # a different song into the same folder goes ahead too
    job2 = dl.Job(url="https://youtu.be/eeeeeeeeeee", folder="Rock/Band A")
    monkeypatch.setattr(FakeYDL, "extract_info", lambda self, url, download=False: {"id": "eeeeeeeeeee", "title": "Brand New Song"})
    with pytest.raises(RuntimeError):
        dl.downloader._run(job2)
    assert calls == ["ddddddddddd", "eeeeeeeeeee"] and not dl.downloader.claims


def test_linked_folder_check_lists_new_songs_and_downloads_the_chosen_ones(client, monkeypatch):
    rescan(client)
    from folio import links
    from folio.downloader import downloader

    client.post("/api/mkdir", json={"path": "Linked"}, auth=auth())
    make_audio(client.music / "Linked" / "Singer - Have It.mp3", "Have It", "Singer", "")
    rescan(client)
    r = client.post("/api/links", json={"folder": "Linked", "url": "https://example.com/x"}, auth=auth())
    assert r.status_code == 400  # YouTube links only
    r = client.post("/api/links", json={"folder": "Linked", "url": "https://music.youtube.com/playlist?list=PLx"}, auth=auth())
    assert r.status_code == 200 and r.json()["folder"] == "Linked"

    entries = [{"id": f"{c * 11}", "url": f"https://youtu.be/{c * 11}", "title": t, "guess_title": g}
               for c, t, g in (("f", "Singer - Have It (Official Video)", "Have It"),
                               ("g", "Singer - Brand New", "Brand New"),
                               ("h", "Singer - Deleted Before", "Deleted Before"))]
    monkeypatch.setattr(links, "search", lambda url, source, url_limit: entries)
    queued = []
    monkeypatch.setattr(downloader, "enqueue", lambda url, folder, **kw: queued.append((url, folder, kw["link_id"]))
                        or type("J", (), {"status": "queued"})())
    links._remember(links.get("Linked")["id"], "h" * 11)  # downloaded once, then deleted by the user
    res = client.post("/api/links/check", json={"folder": "Linked"}, auth=auth()).json()
    songs = res.pop("songs")
    assert res == {"found": 3, "new": 1, "already": 2}
    assert [s["id"] for s in songs] == ["g" * 11] and not queued  # a check downloads nothing
    r = client.post("/api/links/download", json={"folder": "Linked", "songs": songs}, auth=auth())
    assert r.json() == {"queued": 1}
    assert queued == [("https://youtu.be/" + "g" * 11, "Linked", links.get("Linked")["id"])]
    bad = {"folder": "Linked", "songs": [{"id": "x", "title": "x", "url": "http://10.0.0.1/x"}]}
    assert client.post("/api/links/download", json=bad, auth=auth()).status_code == 400

    # the link follows the folder when it's renamed, and shows in the folder listing
    client.post("/api/rename", json={"path": "Linked", "name": "Linked2"}, auth=auth())
    listing = client.get("/api/list", params={"path": "Linked2"}, auth=auth()).json()
    assert listing["link"]["url"].endswith("list=PLx") and listing["link"]["last_result"]["new"] == 1
    assert client.post("/api/links/remove", json={"folder": "Linked2"}, auth=auth()).status_code == 200
    assert client.get("/api/list", params={"path": "Linked2"}, auth=auth()).json()["link"] is None


def test_downloading_from_a_pasted_list_links_the_folder(client, monkeypatch):
    from folio import links
    from folio.downloader import downloader

    jobs = []
    monkeypatch.setattr(downloader, "enqueue", lambda url, folder, *a, **kw: jobs.append((folder, kw["link_id"]))
                        or type("J", (), {"id": "x"})())

    def add(folder, source):
        r = client.post("/api/downloads", json={"url": "https://youtu.be/" + "a" * 11, "folder": folder, "source": source}, auth=auth())
        assert r.status_code == 200
        return r.json()["linked"]

    one = "https://youtube.com/playlist?list=PLone&si=abc"
    assert add("Pasted/New", one) is True  # a new folder is made and linked
    link = links.get("Pasted/New")
    assert link["url"] == "https://www.youtube.com/playlist?list=PLone" and (client.music / "Pasted/New").is_dir()
    assert add("Pasted/New", "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=PLone") is False  # same list
    assert add("Pasted/New", "https://youtube.com/playlist?list=PLtwo") is False  # the first link stays
    assert links.get("Pasted/New")["url"] == link["url"]
    assert [j[1] for j in jobs] == [link["id"], link["id"], None]

    # single videos, endless mixes, searches and other sites link nothing
    for s in ("https://youtu.be/aaaaaaaaaaa", "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDaaaaaaaaaaa",
              "https://example.com/playlist?list=PLx", None):
        assert add("Pasted/Single", s) is False
    assert links.get("Pasted/Single") is None
    assert links.list_url("https://www.youtube.com/@Someone/videos")
    links.remove("Pasted/New")


def test_soundcloud_and_spotify_links():
    from folio import links
    from folio.sources import is_supported, parse_spotify_url

    sid = "4aawyAB9vmqN3uQ7FjRGTy"
    assert parse_spotify_url(f"https://open.spotify.com/intl-de/album/{sid}?si=x") == ("album", sid)
    assert links.list_url(f"https://open.spotify.com/intl-de/playlist/{sid}?si=x") == f"https://open.spotify.com/playlist/{sid}"
    assert links.list_url(f"https://open.spotify.com/track/{sid}") is None
    assert links.list_url("https://m.soundcloud.com/band/sets/first-ep?si=x") == "https://soundcloud.com/band/sets/first-ep"
    assert links.list_url("https://soundcloud.com/band") == "https://soundcloud.com/band/tracks"
    assert links.list_url("https://soundcloud.com/band/song?in=band/sets/first-ep") is None
    assert links.list_url("https://soundcloud.com/discover") is None
    assert not is_supported("https://soundcloud.com.evil.example/x") and not is_supported("file:///etc/passwd")


def test_spotify_song_is_only_matched_with_the_same_song():
    from folio import spotify

    song = {"id": "x", "title": "The Chain - 2004 Remaster", "artists": ["Fleetwood Mac"], "duration": 270.0}
    m = lambda title, dur, **kw: spotify.matches(song, {"title": title, "duration": dur, **kw})
    assert m("The Chain", 271, artists=["Fleetwood Mac"])
    assert m("Fleetwood Mac - The Chain (Official Video)", 277)
    assert not m("The Chain", 277, channel="Someone")  # unknown artist: the length must be nearly equal
    assert m("The Chain", 271, channel="Someone")
    assert not m("Fleetwood Mac - The Chain (Live)", 271)
    assert not m("Fleetwood Mac - The Chain", 340)
    assert not m("Fleetwood Mac - Dreams", 270)
    assert not m("Fleetwood Mac - The Chain", None)

    pages = {"a": {"title": "The Chain (Live)", "duration": 270}, "b": {"title": "The Chain", "duration": 500, "artists": ["Fleetwood Mac"]},
             "c": {"title": "Fleetwood Mac - The Chain", "duration": 272}}
    read = []
    def search(q, source, limit):
        assert q == "Fleetwood Mac The Chain"
        return [{"url": u, **pages[u]} for u in ("ab" if source == "music" else "bc")]
    def extract(u):
        read.append(u)
        return pages[u]
    assert spotify.find(song, search, extract) is pages["c"] and read == ["b", "c"]
    with pytest.raises(ValueError, match="No matching song"):
        spotify.find(song, lambda *a: [], extract)


def test_songs_inside_a_folder_and_undo_delete(client):
    make_audio(client.music / "Deep" / "One" / "a.mp3", "A", "X", "One")
    make_audio(client.music / "Deep" / "Two" / "b.mp3", "B", "X", "Two")
    rescan(client)
    inside = lambda p: [e["path"] for e in client.get("/api/songs", params={"path": p}, auth=auth()).json()["entries"]]
    assert inside("Deep") == ["Deep/One/a.mp3", "Deep/Two/b.mp3"] and inside("Deep/One") == ["Deep/One/a.mp3"]
    gone = client.post("/api/delete", json={"paths": ["Deep/One/a.mp3"]}, auth=auth()).json()["trashed"]
    assert not (client.music / "Deep/One/a.mp3").exists()
    assert client.post("/api/trash/restore", json={"paths": gone}, auth=auth()).status_code == 200
    assert (client.music / "Deep/One/a.mp3").exists()


def test_stop_downloads(client, monkeypatch):
    import threading
    import time

    from folio import downloader as dl

    d = dl.Downloader()  # its own queue, with one worker
    monkeypatch.setattr(dl.settings, "download_workers", 1)
    monkeypatch.setattr("folio.webapi.downloader", d)
    started, ran = threading.Event(), []

    class FakeYDL:
        def __init__(self, opts): self.hook = opts["progress_hooks"][0]
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download=False):
            ran.append(url[-11:])
            return {"id": url[-11:], "title": "Endless " + url[-11:]}
        def process_ie_result(self, info, download=True):
            for _ in range(500):
                self.hook({"status": "downloading", "total_bytes": 100, "downloaded_bytes": 1})
                started.set()
                time.sleep(0.01)

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)

    def wait(job, status):
        end = time.time() + 5
        while job.status != status and time.time() < end:
            time.sleep(0.01)
        assert job.status == status

    a, b = (d.enqueue("https://youtu.be/" + x * 11, "Rock") for x in "ab")
    d.start()
    assert started.wait(5)
    assert client.post("/api/downloads/stop", auth=auth()).json() == {"stopped": 2}
    assert b.status == "stopped"
    wait(a, "stopped")
    assert a.error is None and not d.claims and ran == ["a" * 11]

    # a stopped download can be started again, and runs once
    started.clear()
    assert client.post(f"/api/downloads/{b.id}/retry", auth=auth()).status_code == 200
    assert started.wait(5)
    d.stop_all()
    wait(b, "stopped")
    time.sleep(0.1)
    assert ran == ["a" * 11, "b" * 11]
    client.post("/api/downloads/clear", auth=auth())
    assert d.list() == []


def test_favorites_are_shared_with_subsonic_and_survive_the_trash(client):
    make_audio(client.music / "Fav" / "Heart Song.mp3", "Heart Song", "Fan", "")
    make_audio(client.music / "Fav" / "Other.mp3", "Other", "Fan", "")
    rescan(client)

    def track(name):
        entries = client.get("/api/list", params={"path": "Fav"}, auth=auth()).json()["entries"]
        return next(e["track"] for e in entries if e["name"] == name)

    def favorites():
        return [e["path"] for e in client.get("/api/favorites", auth=auth()).json()["entries"]]

    def set_fav(tid, on):
        return client.post("/api/favorites", json={"id": tid, "on": on}, auth=auth()).status_code

    song = track("Heart Song.mp3")
    assert song["favorite"] is False
    assert set_fav(song["id"], True) == set_fav(song["id"], True) == 200  # twice is harmless
    assert track("Heart Song.mp3")["favorite"] is True and track("Other.mp3")["favorite"] is False
    assert "Fav/Heart Song.mp3" in favorites()
    found = client.get("/api/find", params={"q": "Heart Song"}, auth=auth()).json()["entries"]
    assert [e["track"]["favorite"] for e in found if e["path"] == "Fav/Heart Song.mp3"] == [True]
    starred = ok(client, "getStarred2")["starred2"]["song"]
    assert f"t{song['id']}" in [s["id"] for s in starred]

    # a phone app's star shows up here
    other = track("Other.mp3")
    ok(client, "star", id=f"t{other['id']}")
    assert "Fav/Other.mp3" in favorites()
    assert set_fav(other["id"], False) == 200 and "Fav/Other.mp3" not in favorites()

    # moving keeps it; trashing and restoring brings it back, and its old id marks no other song
    client.post("/api/mkdir", json={"path": "Fav/Sub"}, auth=auth())
    client.post("/api/move", json={"paths": ["Fav/Heart Song.mp3"], "dest": "Fav/Sub"}, auth=auth())
    rescan(client)
    assert "Fav/Sub/Heart Song.mp3" in favorites()
    src, away = client.music / "Fav/Sub/Heart Song.mp3", client.music.parent / "away.mp3"
    src.rename(away)
    rescan(client)
    make_audio(client.music / "Fav" / "Newcomer.mp3", "Newcomer", "Fan", "")
    rescan(client)
    assert not track("Newcomer.mp3")["favorite"] and not any(p.startswith("Fav/") for p in favorites())
    away.rename(src)
    rescan(client)
    assert "Fav/Sub/Heart Song.mp3" in favorites()

    assert set_fav(999999, True) == 404
    assert client.get("/api/favorites").status_code == 401


def test_random_songs_come_from_the_whole_library_and_skip_broken_ones(client):
    (client.music / "Broken").mkdir()
    (client.music / "Broken" / "no audio.mp3").write_bytes(b"not audio")
    rescan(client)
    got = client.get("/api/random", params={"limit": 200}, auth=auth()).json()["entries"]
    paths = [e["path"] for e in got]
    assert {"song1.mp3", "gaan.flac", "loose.mp3"} <= {e["name"] for e in got}
    assert len(paths) == len(set(paths)) and "Broken/no audio.mp3" not in paths
    assert all(e["audio"] and e["track"]["id"] for e in got)
    assert len(client.get("/api/random", params={"limit": 2}, auth=auth()).json()["entries"]) == 2
    assert client.get("/api/random").status_code == 401


def test_playlists_in_the_web_ui_are_the_phone_apps_playlists(client):
    for i in (1, 2, 3):
        make_audio(client.music / "Mix" / "Disc" / f"m{i}.mp3", f"M{i}", "Mixer", "")
    rescan(client)
    get = lambda url: client.get(url, auth=auth()).json()
    post = lambda url, **body: client.post(url, json=body, auth=auth())
    titles = lambda: [e["track"]["title"] for e in get(f"/api/playlists/{pid}")["entries"]]

    # a new playlist from a whole folder, then one song more; nothing is added twice
    r = post("/api/playlists", name="  Road   trip ", paths=["Mix"]).json()
    pid = r["id"]
    assert (r["name"], r["added"], r["already"]) == ("Road trip", 3, 0) and titles() == ["M1", "M2", "M3"]
    r = post(f"/api/playlists/{pid}/add", paths=["Mix/Disc/m2.mp3", "loose.mp3"]).json()
    assert (r["added"], r["already"]) == (1, 1)
    pl = ok(client, "getPlaylist", id=pid)["playlist"]
    assert pl["name"] == "Road trip" and [s["title"] for s in pl["entry"]] == ["M1", "M2", "M3", "Loose Track"]

    # reorder, but never overwrite a change a phone app made meanwhile
    ids = [e["track"]["id"] for e in get(f"/api/playlists/{pid}")["entries"]]
    assert post(f"/api/playlists/{pid}/order", ids=ids[::-1]).status_code == 200
    assert titles() == ["Loose Track", "M3", "M2", "M1"]
    ok(client, "updatePlaylist", playlistId=pid, songIndexToRemove=0)
    assert post(f"/api/playlists/{pid}/order", ids=ids).status_code == 409 and titles() == ["M3", "M2", "M1"]

    # a song that disappears and comes back returns to its place
    src, away = client.music / "Mix/Disc/m2.mp3", client.music.parent / "m2-away.mp3"
    src.rename(away)
    rescan(client)
    assert titles() == ["M3", "M1"]
    away.rename(src)
    rescan(client)
    assert titles() == ["M3", "M2", "M1"]

    assert post(f"/api/playlists/{pid}/remove", ids=[ids[0]]).status_code == 200 and titles() == ["M3", "M2"]
    assert post(f"/api/playlists/{pid}/rename", name="Trip").json()["name"] == "Trip"
    assert post(f"/api/playlists/{pid}/rename", name="  ").status_code == 400
    assert [(p["name"], p["count"]) for p in get("/api/playlists")["entries"] if p["id"] == pid] == [("Trip", 2)]
    assert post(f"/api/playlists/{pid}/delete").status_code == 200
    assert client.get(f"/api/playlists/{pid}", auth=auth()).status_code == 404
    assert src.exists() and client.get("/api/playlists").status_code == 401


def test_recent_and_most_played(client):
    make_audio(client.music / "Fresh.mp3", "Fresh", "New", "")
    from folio import db
    rescan(client)
    # "added" has a resolution of one second, so make this song clearly the newest
    db.conn().execute("UPDATE tracks SET created='2999-01-01T00:00:00.000Z' WHERE path='Fresh.mp3'")
    db.conn().commit()
    song = client.get("/api/recent", auth=auth()).json()["entries"][0]
    assert song["path"] == "Fresh.mp3"
    for _ in range(4):
        assert client.post("/api/played", json={"id": song["track"]["id"]}, auth=auth()).status_code == 200
    ok(client, "scrobble", id=f"t{song['track']['id']}")
    top = client.get("/api/most-played", auth=auth()).json()["entries"]
    assert (top[0]["path"], top[0]["plays"]) == ("Fresh.mp3", 5)
    assert all(a["plays"] >= b["plays"] > 0 for a, b in zip(top, top[1:]))
