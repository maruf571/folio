# Folio

A self-hosted music app for a library organised in **folders**: download songs from YouTube as
MP3, organise them in folders in a web UI, and stream them to phone apps over the Subsonic API.

![Folio's library: an album with its songs, the play queue and the player](docs/screenshots/library.png)

- **Your folders, everywhere.** The web UI and Subsonic apps (folder view) show the folders on
  disk, not a tree rebuilt from tags.
- **Download** from YouTube, YouTube Music and SoundCloud as MP3 only, no video. Files are LAME V0 (≈ 245 kbps
  VBR), with title, artist, album, year and square cover art embedded. Search, or paste a song,
  album or playlist link. Pick the destination folder with a type-to-search picker; a new folder
  is created when you type one.
- **Spotify links.** Paste a public song, album, playlist or artist link. Spotify's own audio is
  copy-protected, so Folio reads the song names and downloads the matching songs from YouTube Music.
  A song without a sure match fails instead of saving the wrong one. Spotify shows only the first
  100 songs of a list.
- **Linked folders.** Link a folder to a playlist, album or channel. Downloading from a pasted
  link does this for you, unless the folder already has a link. **Check for new songs**
  then lists what the folder doesn't have yet, with lengths, and you choose what to download.
  Folio never checks by itself. Songs you delete there aren't offered again.
- **Fewer duplicates.** Search results already in your library are marked, and a download is
  skipped when its folder already has a song with that title. Titles are compared loosely:
  "(Official Video)", "[HD]", "(feat. …)" and similar don't count.
- **Organise.** Create, rename, move (drag and drop) and delete folders and files, with a trash
  that can be restored. Upload files, edit tags, search folders and songs.
  Long folder lists are split into pages, with letters to jump to.
- **Favorites.** Click the heart next to a song to add or remove it. The Favorites tab lists them,
  and they are the same songs as the favorites ("starred") in your Subsonic apps.
- **Playlists.** Create playlists, add songs or whole folders, and reorder them. They are the same
  playlists as in your Subsonic apps.
- **Recently added and most played.** Two lists on the start page. Plays in the browser and in
  Subsonic apps both count.
- **Listen in the browser.** Folders of songs with cover art show as albums. A play queue with
  shuffle, and media-key support.
- **Play random** starts random songs from the whole library and keeps going.
- **Stream to phones** over the Subsonic / OpenSubsonic API (folder browsing, artists, albums,
  search, stars, playlists, transcoding). Recommended apps: **[Amperfy](https://github.com/BLeeEZ/amperfy)**
  on iPhone and iPad, **[Symfonium](https://symfonium.app)** on Android. Other Subsonic apps should
  work too; not every one has been tried, so reports are welcome.
- **Large libraries on small hardware.** Built and used on a Raspberry Pi with network storage.
  Files are listed first and tags are read in the background, so the app is usable within a
  minute even for thousands of songs.

## Screenshots

| Folders, with a menu on every row | Download |
|---|---|
| ![Folder list with the menu of one folder open](docs/screenshots/folders.png) | ![Searching YouTube Music and downloading songs as MP3](docs/screenshots/download.png) |

On a phone, the tabs move to the bottom:

<img src="docs/screenshots/phone-album.png" width="280" alt="An album on a phone, with the player and the tab bar"> <img src="docs/screenshots/phone-menu.png" width="280" alt="The menu of a folder on a phone">

Dark mode follows your system setting:

![The library in dark mode](docs/screenshots/library-dark.png)

<sub>Screenshots use a made-up demo library. The search results are Creative Commons music by Kevin MacLeod.</sub>

## Run with Docker Compose

You need Docker with the Compose plugin. Folio builds from source; there is no prebuilt image yet.

```bash
git clone https://github.com/maruf571/folio.git && cd folio
cp .env.example .env        # then edit .env: at least FOLIO_PASSWORD and MUSIC_PATH
docker compose up -d --build
```

Open http://localhost:4533 (or `http://<server-ip>:4533`) and sign in. The first start reads your
whole library; the app is usable while tags are still being read in the background.

On your phone, install **Amperfy** (iPhone, free on the App Store) or **Symfonium** (Android, Google
Play) and add a Subsonic server with the same address, user name and password.

`.env` holds your settings:

```bash
FOLIO_USER=admin
FOLIO_PASSWORD=a-long-password      # login for the web UI and Subsonic apps
MUSIC_PATH=/srv/music               # your music folder on this machine
PUID=1000                           # owner of new files: your user and group id (run `id`)
PGID=1000
TZ=Europe/London
```

The included [`docker-compose.yml`](docker-compose.yml) looks like this (shortened):

```yaml
services:
  folio:
    build: .
    image: folio:latest
    restart: unless-stopped
    ports:
      - "4533:4533"
    environment:
      FOLIO_USER: ${FOLIO_USER:-admin}
      FOLIO_PASSWORD: ${FOLIO_PASSWORD:?set FOLIO_PASSWORD in .env}
      PUID: ${PUID:-1000}
      PGID: ${PGID:-1000}
      DOWNLOAD_DIR: Downloads
      TZ: ${TZ:-UTC}
    volumes:
      - ${MUSIC_PATH:-./music}:/music   # your music, read and written by Folio
      - ./data:/data                    # database, cover cache, temporary files
```

Update: `git pull && docker compose up -d --build`. Logs: `docker compose logs -f folio`.

Folio has no HTTPS of its own. To reach it from outside your home network, put it behind a reverse
proxy with HTTPS (Caddy, Traefik, nginx) or use a VPN such as Tailscale, since Subsonic apps send
the password with every request.

## Run for development

Needs Python 3.12+, ffmpeg, and [Deno](https://deno.com) (yt-dlp uses it for YouTube downloads).

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest httpx
FOLIO_PASSWORD=dev MUSIC_DIR=./music .venv/bin/uvicorn folio.main:app --reload --port 4533
.venv/bin/python -m pytest tests
```

## Settings

| Env | Default | Meaning |
|---|---|---|
| `FOLIO_USER` / `FOLIO_PASSWORD` | `admin` / required | Login for the web UI and Subsonic apps |
| `MUSIC_DIR` | `./music` | Music library root |
| `DATA_DIR` | `./data` | Database, cover cache, temporary files |
| `DOWNLOAD_DIR` | `Downloads` | Default download folder, relative to `MUSIC_DIR` |
| `SCAN_INTERVAL` | `300` | Seconds between rescans of the music folder |
| `SCAN_WORKERS` | `8` | Files whose tags are read at the same time |
| `DOWNLOAD_WORKERS` | `2` | Parallel downloads |
| `MP3_QUALITY` | `0` | LAME VBR quality (0 is best) |
| `YTDLP_AUTO_UPDATE` | `true` (Docker) | Update yt-dlp when the container starts; YouTube changes often |
| `PUID` / `PGID` | none (Docker) | Owner of new files in the music folder |

Single user. Moving or renaming files in the app keeps stars, play counts and playlists; files moved
outside the app count as new on the next scan.

## Code layout

| File | What |
|---|---|
| `folio/scanner.py` | Lists the music folder into SQLite, then reads tags in the background |
| `folio/subsonic.py` | Subsonic API at `/rest/*` (ids: `d` folder, `t` track, `al` album, `ar` artist) |
| `folio/downloader.py` | yt-dlp search, download queue, MP3 conversion and tagging |
| `folio/sources.py` | Recognising YouTube, SoundCloud and Spotify links |
| `folio/spotify.py` | Reading song lists from Spotify and finding the songs on YouTube Music |
| `folio/links.py` | Folders linked to a playlist, and checking them for new songs |
| `folio/names.py` | Loose title matching for the duplicate check |
| `folio/webapi.py` | JSON API for the web UI |
| `folio/static/` | Web UI (plain HTML, CSS and JavaScript, no build step) |

## Please download responsibly

Folio uses [yt-dlp](https://github.com/yt-dlp/yt-dlp) to download audio. Downloading from YouTube
or SoundCloud may be against their Terms of Service, and songs are usually protected by copyright. Only
download what you have the right to, such as your own uploads, Creative Commons or public-domain
music, or where the law where you live allows a private copy. You are responsible for how you use
Folio.

## Credits

- The Library page's look is inspired by [Polaris](https://github.com/agersant/polaris) (MIT).
- Downloads by [yt-dlp](https://github.com/yt-dlp/yt-dlp), audio by [FFmpeg](https://ffmpeg.org),
  tags by [Mutagen](https://github.com/quodlibet/mutagen).

## License

[MIT](LICENSE)
