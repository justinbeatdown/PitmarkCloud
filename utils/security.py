from __future__ import annotations

import html
import re
import secrets
import time
from collections import defaultdict, deque
from threading import Lock
from typing import Iterable

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
DISCORD_ID_RE = re.compile(r"^[0-9]{5,32}$")
MAX_REQUEST_BODY = 1024 * 1024
SOCIAL_UPLOAD_MAX_REQUEST_BODY = 7 * 1024 * 1024
PROFILE_PHOTO_UPLOAD_MAX_REQUEST_BODY = 2 * 1024 * 1024
RACE_CENTER_ENTITY_MEDIA_MAX_REQUEST_BODY = 4 * 1024 * 1024
# Race Cards are rendered as full 1600x1000 PNGs and uploaded as multipart/form-data.
# Keep the normal API body cap tight, but permit the dedicated authenticated Race Card
# endpoint enough room for the endpoint's existing 8 MiB PNG limit plus multipart overhead.
RACE_CARD_UPLOAD_MAX_REQUEST_BODY = 9 * 1024 * 1024
# Paint Studio accepts original iRacing PSDs up to 80 MiB. Multipart framing adds
# a small amount of overhead, so leave a narrow cushion above the endpoint limit.
PAINT_STUDIO_PSD_MAX_REQUEST_BODY = 82 * 1024 * 1024
# Generation can include a 20 MiB paint raster, a 20 MiB guide, and up to eight
# 20 MiB reference/logo images. Keep the global 1 MiB API cap everywhere else.
PAINT_STUDIO_GENERATE_MAX_REQUEST_BODY = 205 * 1024 * 1024


def validate_device_id(value: str) -> str:
    value = (value or "").strip()
    if not DEVICE_ID_RE.fullmatch(value):
        raise HTTPException(status_code=400, detail="Invalid device identifier.")
    return value


def validate_discord_id(value: str, field: str = "Discord identifier") -> str:
    value = (value or "").strip()
    if not DISCORD_ID_RE.fullmatch(value):
        raise HTTPException(status_code=400, detail=f"Invalid {field.lower()}.")
    return value


def safe_html(value: object) -> str:
    return html.escape(str(value or ""), quote=True)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                path = request.url.path
                if path == "/api/control/social/assets/upload":
                    limit = SOCIAL_UPLOAD_MAX_REQUEST_BODY
                elif path == "/api/public/race-center/profile/photo":
                    limit = PROFILE_PHOTO_UPLOAD_MAX_REQUEST_BODY
                elif path.startswith(("/api/public/race-center/entity-hub/", "/api/public/race-center/entity-hub-driver/")) and path.endswith("/media"):
                    limit = RACE_CENTER_ENTITY_MEDIA_MAX_REQUEST_BODY
                elif path == "/api/discord/share/racecard-image":
                    limit = RACE_CARD_UPLOAD_MAX_REQUEST_BODY
                elif path in {"/api/control/content/paint-studio/psd/import", "/api/control/content/paint-studio/psd/render"}:
                    limit = PAINT_STUDIO_PSD_MAX_REQUEST_BODY
                elif path == "/api/control/content/paint-studio/generate":
                    limit = PAINT_STUDIO_GENERATE_MAX_REQUEST_BODY
                else:
                    limit = MAX_REQUEST_BODY
                if int(content_length) > limit:
                    return JSONResponse({"detail": "Request body too large."}, status_code=413)
            except ValueError:
                return JSONResponse({"detail": "Invalid Content-Length header."}, status_code=400)

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = (
            "strict-origin-when-cross-origin"
            if request.url.path.startswith("/prt")
            else "no-referrer"
        )
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cross-Origin-Resource-Policy"] = "cross-origin" if request.url.path.startswith("/social-assets/") else "same-origin"
        response.headers["Cache-Control"] = "no-store"
        if request.url.path == "/api/discord/oauth/callback":
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'; img-src 'none'; script-src 'none'"
            )
        elif (
            request.url.path.startswith(("/prt", "/links", "/justin/", "/partners", "/partner-guide", "/standings", "/race-center"))
            or (
                (request.url.hostname or "").lower().rstrip(".") == "racecenter.pitmarkracing.com"
                and not request.url.path.startswith("/api/")
            )
        ):
            # Public Pitmark pages use same-origin static assets. The clean
            # racecenter.pitmarkracing.com root is Race Center too, even though
            # its URL path is "/".
            is_race_center = (
                request.url.path.startswith(("/standings", "/race-center"))
                or (
                    (request.url.hostname or "").lower().rstrip(".") == "racecenter.pitmarkracing.com"
                    and not request.url.path.startswith("/api/")
                )
            )
            frame_src = (
                "frame-src https://www.youtube.com https://www.youtube-nocookie.com; "
                if request.url.path.startswith("/prt") or is_race_center
                else ""
            )
            image_src = (
                "img-src 'self' https:; "
                if is_race_center
                else "img-src 'self'; "
            )
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
                + frame_src
                + "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
                + image_src
                + "font-src 'self'"
            )
        elif (
            request.url.path.startswith("/prl")
            or (request.url.hostname or "").lower().rstrip(".") == "prl.pitmarkracing.com"
        ):
            # PRL is a public server-rendered league page. It currently uses
            # inline CSS only; scripts remain disabled and external resources
            # are blocked except same-origin/HTTPS images.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'; img-src 'self' https:; script-src 'none'; font-src 'self'"
            )
        elif request.url.path.startswith((
            "/racing-desk",
            "/submit-racing-news",
            "/media-kit",
            "/press",
            "/submit-partnership-inquiry",
            "/racing-network.css",
        )):
            # Racing Desk and Media Kit use same-origin CSS and same-origin forms.
            # Keep scripts and third-party resources disabled.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'; img-src 'self'; script-src 'none'; font-src 'self'"
            )
        elif request.url.path.startswith(("/founders-race", "/control/founders-race")):
            # Founder’s Race is server-rendered with inline CSS and a tiny inline helper
            # for user-initiated copy/share actions. Forms remain same-origin only.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'; img-src 'self'"
            )
        elif request.url.path == "/auth/tiktok/sandbox/demo":
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'; script-src 'none'"
            )
        elif request.url.path.startswith("/control/early-access"):
            # Applicant Center is authenticated and server-rendered. Management forms
            # post only back to Pitmark's same origin; scripts and frames stay disabled.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'; img-src 'self'; script-src 'none'"
            )
        elif request.url.path == "/control/newsletter":
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self'; style-src-attr 'unsafe-inline'; "
                "script-src 'self'; connect-src 'self'; img-src 'self' https:; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'"
            )
        elif request.url.path in {"/control", "/control.css", "/control.js", "/control-login.js", "/control/mobile", "/control-mobile.css", "/control-mobile.js", "/control-mobile-login.js", "/control.webmanifest", "/control-sw.js", "/control-logo-wide.png", "/control-logo-badge.png", "/control-reset", "/control-reset.js", "/control-reset.css", "/control-center-app.js", "/control-center-api.js", "/control-center-views.js", "/control-center-overhaul.css", "/control-director.js", "/control-director.css", "/control/native-ops", "/control-native-ops.js", "/control-native-ops.css"}:
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; img-src 'self'"
            )
        elif request.url.path == "/workshop":
            # Authenticated internal workshop view. Inline dashboard bundle is
            # served same-origin; all API requests remain same-origin only.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "connect-src 'self'; img-src 'self' https:; font-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
            )
        elif request.url.path.startswith("/api/control/content/paint-studio"):
            # Paint Studio is an authenticated internal application. Its engine and API
            # calls stay same-origin; local PSD/reference previews use blob/data URLs.
            # Runtime canvas sizing writes style attributes, so allow inline styles but
            # keep scripts restricted to same-origin files only.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
                "img-src 'self' blob: data:; font-src 'self'; object-src 'none'"
            )
        else:
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            )
        response.headers["X-Pitmark-Request-Id"] = request.headers.get("X-Request-Id") or secrets.token_hex(8)
        return response


class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            q = self._events[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True


_rate_limiter = SlidingWindowRateLimiter()


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
    return forwarded or (request.client.host if request.client else "unknown")


def enforce_rate_limit(request: Request, bucket: str, limit: int, window_seconds: int = 60) -> None:
    key = f"{bucket}:{client_ip(request)}"
    if not _rate_limiter.allow(key, limit, window_seconds):
        raise HTTPException(status_code=429, detail="Too many requests. Try again shortly.")


def security_summary(*, environment: str, signing_secret: str, admin_key: str, cors_origins: Iterable[str]) -> dict:
    production = environment.strip().lower() == "production"
    signing_ok = bool(signing_secret and signing_secret != "development-only" and len(signing_secret) >= 32)
    admin_ok = bool(admin_key and len(admin_key) >= 24)
    origins = list(cors_origins)
    wildcard_cors = "*" in origins
    return {
        "environment": environment,
        "production_mode": production,
        "signing_secret_hardened": signing_ok,
        "admin_key_hardened": admin_ok,
        "wildcard_cors": wildcard_cors,
        "max_request_body_bytes": MAX_REQUEST_BODY,
        "security_headers": True,
        "device_id_validation": True,
        "rate_limiting": True,
        "discord_signature_verification": True,
        "oauth_tokens_encrypted_at_rest": signing_ok,
        "ready": production and signing_ok and admin_ok and not wildcard_cors,
    }
