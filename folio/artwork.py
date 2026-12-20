"""Cover art: embedded pictures, folder images, resizing and caching."""

import base64
import hashlib
import io
from pathlib import Path

import mutagen
from PIL import Image

from .config import settings

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
COVER_NAMES = ("cover", "folder", "front", "album", "artwork")


def extract_embedded(path) -> bytes | None:
    """Embedded cover from a path or an open binary file object."""
    try:
        f = mutagen.File(path)
    except Exception:
        return None
    if f is None:
        return None
    tags = f.tags
    # ID3 (mp3, wav, aiff)
    if tags is not None and hasattr(tags, "getall"):
        pics = tags.getall("APIC")
        if pics:
            front = [p for p in pics if p.type == 3]
            return (front or pics)[0].data
    # FLAC
    pictures = getattr(f, "pictures", None)
    if pictures:
        return pictures[0].data
    if tags is not None:
        try:
            # MP4 / M4A
            if "covr" in tags:
                return bytes(tags["covr"][0])
            # Ogg Vorbis / Opus
            if "metadata_block_picture" in tags:
                from mutagen.flac import Picture

                return Picture(base64.b64decode(tags["metadata_block_picture"][0])).data
        except Exception:
            return None
    return None


def find_folder_cover(filenames: list[str]) -> str | None:
    images = [n for n in filenames if Path(n).suffix.lower() in IMAGE_EXT and not n.startswith(".")]
    if not images:
        return None
    for want in COVER_NAMES:
        for n in images:
            if Path(n).stem.lower() == want:
                return n
    return sorted(images)[0]


def cached_resized(key: str, size: int, load) -> tuple[bytes, str] | None:
    """Like resized(), but calls load() for the original image only when it isn't cached yet,
    so a cached cover costs no read of the (slow, network) music file."""
    size = max(32, min(size, 2000))
    cached = settings.cache_dir / f"{hashlib.sha1(f'{key}:{size}'.encode()).hexdigest()}.jpg"
    if cached.exists():
        return cached.read_bytes(), "image/jpeg"
    data = load()
    return resized(data, key, size) if data else None


def resized(data: bytes, key: str, size: int | None) -> tuple[bytes, str]:
    """Return (image bytes, media type), scaled to fit `size` px and cached on disk."""
    if not size:
        return data, _sniff(data)
    size = max(32, min(size, 2000))
    digest = hashlib.sha1(f"{key}:{size}".encode()).hexdigest()
    cached = settings.cache_dir / f"{digest}.jpg"
    if cached.exists():
        return cached.read_bytes(), "image/jpeg"
    try:
        img = Image.open(io.BytesIO(data))
        img = img.convert("RGB")
        img.thumbnail((size, size))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=88)
        result = out.getvalue()
    except Exception:
        return data, _sniff(data)
    cached.write_bytes(result)
    return result, "image/jpeg"


def square_jpeg(path: Path, max_size: int = 1200) -> bytes:
    """Center-crop a thumbnail (YouTube's are 16:9) to a square JPEG for embedding."""
    img = Image.open(path).convert("RGB")
    w, h = img.size
    side = min(w, h)
    left, top = (w - side) // 2, (h - side) // 2
    img = img.crop((left, top, left + side, top + side))
    if side > max_size:
        img = img.resize((max_size, max_size))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


def _sniff(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"
