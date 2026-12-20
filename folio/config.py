"""Settings, read from environment variables."""

import os
import sys
from pathlib import Path


class Settings:
    def __init__(self) -> None:
        self.music_dir = Path(os.environ.get("MUSIC_DIR", "./music")).expanduser().resolve()
        self.data_dir = Path(os.environ.get("DATA_DIR", "./data")).expanduser().resolve()
        self.user = os.environ.get("FOLIO_USER", "admin")
        self.password = os.environ.get("FOLIO_PASSWORD", "")
        # Default folder (relative to MUSIC_DIR) that new downloads go into.
        self.download_dir = os.environ.get("DOWNLOAD_DIR", "Downloads").strip("/")
        # Seconds between automatic library rescans.
        self.scan_interval = int(os.environ.get("SCAN_INTERVAL", "300"))
        # Files read at once while scanning. Helps a lot on network storage.
        self.scan_workers = max(1, int(os.environ.get("SCAN_WORKERS", "8")))
        self.download_workers = int(os.environ.get("DOWNLOAD_WORKERS", "2"))
        # LAME VBR quality: 0 = best (~245 kbps, "V0"), 9 = worst.
        self.mp3_quality = os.environ.get("MP3_QUALITY", "0")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "folio.db"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def trash_dir(self) -> Path:
        # Inside the music dir so deleting is a cheap rename on the same disk.
        # Hidden folders are skipped by the scanner and the file manager.
        return self.music_dir / ".trash"

    def prepare(self) -> None:
        if not self.password:
            sys.exit("FOLIO_PASSWORD is not set. Set it to the password you want for the web UI and Subsonic apps.")
        for d in (self.music_dir, self.data_dir, self.cache_dir, self.tmp_dir, self.trash_dir):
            d.mkdir(parents=True, exist_ok=True)


settings = Settings()
