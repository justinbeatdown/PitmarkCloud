import io
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from services.race_center_image_delivery import (
    CARD_MAX_EDGE, TimedImageCache, content_etag, encode_card, etag_matches,
)


def sample_jpeg() -> bytes:
    image = Image.effect_noise((1000, 1600), 55).convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=96)
    return buf.getvalue()


class CardDeliveryTest(unittest.TestCase):
    def test_card_smaller_and_same_aspect_ratio(self):
        original = sample_jpeg()
        thumb, mime = encode_card(original, "image/jpeg")
        self.assertEqual(mime, "image/webp")
        self.assertLess(len(thumb), len(original) * 0.25)
        with Image.open(io.BytesIO(thumb)) as photo:
            photo.load()
            self.assertEqual(max(photo.size), CARD_MAX_EDGE)
            self.assertTrue(math.isclose(photo.width / photo.height, 1000 / 1600, abs_tol=.002))

    def test_preserves_transparency(self):
        png = io.BytesIO()
        image = Image.new("RGBA", (800, 800), (255, 85, 0, 96))
        image.save(png, format="PNG", compress_level=0)
        thumb, mime = encode_card(png.getvalue(), "image/png")
        self.assertEqual(mime, "image/webp")
        with Image.open(io.BytesIO(thumb)) as photo:
            self.assertEqual(photo.getpixel((100, 100)), (255, 85, 0, 96))

    def test_exif_orientation(self):
        out = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        Image.effect_noise((1000, 600), 50).convert("RGB").save(out, "JPEG", quality=96, exif=exif)
        card, _ = encode_card(out.getvalue(), "image/jpeg")
        with Image.open(io.BytesIO(card)) as photo:
            self.assertLess(photo.width, photo.height)
            self.assertIsNone(photo.getexif().get(274))

    def test_bad_content_and_animation_return_original(self):
        self.assertEqual(encode_card(b"bad", "image/jpeg"), (b"bad", "image/jpeg"))
        out = io.BytesIO()
        a = Image.new("RGB", (64, 64), "red")
        b = Image.new("RGB", (64, 64), "blue")
        a.save(out, "GIF", save_all=True, append_images=[b], duration=500)
        self.assertEqual(encode_card(out.getvalue(), "image/gif"), (out.getvalue(), "image/gif"))

    def test_cache_byte_budget_and_expiration(self):
        cache = TimedImageCache(10, entry_limit=2)
        cache.put("a", (b"123456", "a"))
        cache.put("b", (b"123456", "b"))
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("b")[1][0], b"123456")
        cache.put("expired", (b"x", "x"), expires=0)
        self.assertIsNone(cache.get("expired"))
        cache.put("oversize", (b"01234567890", "a"))
        self.assertIsNone(cache.get("oversize"))

    def test_conditional_validator(self):
        etag = content_etag(b"picture")
        self.assertTrue(etag_matches('"other", W/' + etag, etag))
        self.assertFalse(etag_matches('"unrelated"', etag))

    def test_http_routes_keep_original_and_enforce_permission_on_cached_card(self):
        # Exercise mounted application routes without production settings or outside requests.
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "DATABASE_URL": "sqlite:///" + str(Path(tmp) / "images.sqlite"),
        }):
            from api import standings_public as route

            app = FastAPI()
            app.include_router(route.router)
            client = TestClient(app)
            original = sample_jpeg()
            identity = {"photo_use_allowed": True, "photo_url": "https://example.invalid/sample"}
            original_path = "/api/public/race-center/driver-photo/test/Photo%20Credit"
            card_path = original_path.replace("driver-photo", "driver-thumbnail")

            with patch.object(route, "_driver_photo_cache", TimedImageCache(10_000_000)), \
                 patch.object(route, "_driver_card_cache", TimedImageCache(10_000_000)), \
                 patch.object(route, "get_driver_identity", return_value=identity), \
                 patch.object(route, "_download_driver_image", return_value=(original, "image/jpeg")) as pull:
                thumb = client.get(card_path)
                self.assertEqual(thumb.status_code, 200)
                self.assertEqual(thumb.headers["content-type"], "image/webp")
                self.assertLess(len(thumb.content), len(original))
                conditional = client.get(card_path, headers={"If-None-Match": thumb.headers["etag"]})
                self.assertEqual(conditional.status_code, 304)
                self.assertEqual(conditional.content, b"")
                self.assertEqual(client.get(original_path).content, original)
                pull.assert_called_once()
                identity["photo_use_allowed"] = False
                blocked = client.get(card_path, headers={"If-None-Match": thumb.headers["etag"]})
                self.assertEqual(blocked.status_code, 200)
                self.assertEqual(blocked.headers["content-type"], "image/svg+xml")


if __name__ == "__main__":
    unittest.main()
