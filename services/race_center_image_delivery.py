"""Bounded public Race Center card renditions. Detail pages keep originals."""

from collections import OrderedDict
from hashlib import sha256
from io import BytesIO
from threading import Lock, Semaphore
from time import monotonic

from PIL import Image, ImageOps, UnidentifiedImageError

CARD_MAX_EDGE = 640
CARD_QUALITY = 88
MAX_DECODE_PIXELS = 16_000_000
IMAGE_TTL_SECONDS = 24 * 3600
# Limit decoded work and resident representation bytes, separately.
ENCODERS = Semaphore(2)


class TimedImageCache:
    def __init__(self, byte_limit: int, entry_limit: int = 256):
        self.byte_limit = byte_limit
        self.entry_limit = entry_limit
        self._bytes = 0
        self._items = OrderedDict()
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires, value = item
            if expires <= monotonic():
                self._items.pop(key)
                self._bytes -= len(value[0])
                return None
            self._items.move_to_end(key)
            return expires, value

    def put(self, key, value, *, expires=None):
        size = len(value[0])
        if size > self.byte_limit:
            return
        with self._lock:
            previous = self._items.pop(key, None)
            if previous:
                self._bytes -= len(previous[1][0])
            self._items[key] = (
                expires if expires is not None else monotonic() + IMAGE_TTL_SECONDS,
                value,
            )
            self._bytes += size
            while self._bytes > self.byte_limit or len(self._items) > self.entry_limit:
                _, (_, evicted) = self._items.popitem(last=False)
                self._bytes -= len(evicted[0])


def encode_card(content: bytes, media_type: str) -> tuple[bytes, str]:
    """Never upscale, flatten transparency, discard profiles, or enlarge a transfer."""
    try:
        with ENCODERS, Image.open(BytesIO(content)) as opened:
            if getattr(opened, "is_animated", False) or opened.width * opened.height > MAX_DECODE_PIXELS:
                return content, media_type
            photo = ImageOps.exif_transpose(opened)
            # Let the browser render unusual color spaces from the original.
            if photo.mode == "CMYK" or (opened.info.get("icc_profile") and photo.mode not in {"RGB", "RGBA"}):
                return content, media_type
            photo.thumbnail((CARD_MAX_EDGE, CARD_MAX_EDGE), Image.Resampling.LANCZOS)
            has_alpha = "A" in photo.getbands() or "transparency" in photo.info
            photo = photo.convert("RGBA" if has_alpha else "RGB")
            output = BytesIO()
            options = {"icc_profile": opened.info["icc_profile"]} if opened.info.get("icc_profile") else {}
            photo.save(output, format="WEBP", quality=CARD_QUALITY, method=4, lossless=has_alpha, **options)
            rendered = output.getvalue()
            if len(rendered) < len(content):
                return rendered, "image/webp"
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        pass
    return content, media_type


def content_etag(content: bytes) -> str:
    return '"' + sha256(content).hexdigest() + '"'


def etag_matches(header: str, expected: str) -> bool:
    # A weak validator uses the same comparison for If-None-Match on GET.
    return any(token.strip().removeprefix("W/") in {"*", expected} for token in header.split(","))
