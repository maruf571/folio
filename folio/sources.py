"""The sites Folio downloads from: YouTube, SoundCloud, and song lists from Spotify."""

import re
import ssl
import urllib.request
from urllib.parse import urlparse

_SPOTIFY = re.compile(r"open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?(track|album|playlist|artist)/([A-Za-z0-9]{22})")
_SHORT_HOSTS = ("on.soundcloud.com", "spotify.link", "spotify.app.link")
# first parts of soundcloud.com addresses that are pages of the site, not people
_SC_PAGES = {"discover", "search", "you", "stream", "charts", "upload", "settings", "messages", "notifications",
             "pages", "signin", "popular", "tags", "people", "feed", "library", "artists", "go", "terms-of-use"}


def host(url: str) -> str:
    return urlparse(url.strip()).netloc.lower().split(":")[0]


def is_youtube(url: str) -> bool:
    return host(url) in ("youtu.be", "youtube.com") or host(url).endswith(".youtube.com")


def is_soundcloud(url: str) -> bool:
    return host(url) == "soundcloud.com" or host(url).endswith(".soundcloud.com")


def is_spotify(url: str) -> bool:
    return host(url) == "open.spotify.com"


def is_supported(url: str) -> bool:
    return url.startswith(("http://", "https://")) and (is_youtube(url) or is_soundcloud(url) or is_spotify(url))


def parse_spotify_url(url: str) -> tuple[str | None, str | None]:
    """('track' | 'album' | 'playlist' | 'artist', id) from a Spotify link."""
    m = _SPOTIFY.search(url) if is_spotify(url) else None
    return (m[1], m[2]) if m else (None, None)


def soundcloud_list(url: str) -> str | None:
    """The clean link of a SoundCloud playlist or a person's tracks; None for a single song."""
    if not is_soundcloud(url):
        return None
    parts = [p for p in urlparse(url).path.split("/") if p]
    if not parts or parts[0] in _SC_PAGES:
        return None
    if (len(parts) >= 3 and parts[1] == "sets") or (len(parts) == 2 and parts[1] == "tracks"):
        return "https://soundcloud.com/" + "/".join(parts)
    return f"https://soundcloud.com/{parts[0]}/tracks" if len(parts) == 1 else None


def fetch(url: str) -> tuple[str, str]:
    """(final address, text) of a web page."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15, context=ssl_context()) as r:
        return r.geturl(), r.read(8_000_000).decode("utf-8", "replace")


def ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # installed with yt-dlp[default]; some Python builds have no root certs

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def expand(url: str) -> str:
    """The full address behind a short "share" link from the SoundCloud or Spotify phone app."""
    url = url.strip()
    if host(url) not in _SHORT_HOSTS:
        return url
    final, page = fetch(url)
    if host(final) not in _SHORT_HOSTS:
        return final
    m = _SPOTIFY.search(page)
    if not m:
        raise ValueError("Could not open this short link. Open it in a browser and paste the full address.")
    return f"https://open.spotify.com/{m[1]}/{m[2]}"
