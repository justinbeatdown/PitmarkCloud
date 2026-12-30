from pathlib import Path
import re
from urllib.parse import urlencode
import httpx

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response, RedirectResponse

from api import partner_ui, justin_portfolio_ui
from services.prt_analytics import record_campaign_link

router = APIRouter()
ASSET_DIR = Path(__file__).resolve().parent
RACEPROOF_CAMPAIGN = "prt_raceproof_202609"
RACEPROOF_SOURCE = "facebook"
RACEPROOF_ASSET = "race"
RACEPROOF_TARGET = (
    "https://prt.pitmarkracing.com/prt/apply"
    f"?utm_campaign={RACEPROOF_CAMPAIGN}"
    f"&utm_source={RACEPROOF_SOURCE}"
    "&utm_medium=organic_social"
    f"&utm_content={RACEPROOF_ASSET}"
)
_PREVIEW_BOT_TOKENS = (
    "facebookexternalhit",
    "facebot",
    "meta-externalagent",
    "meta-externalfetcher",
    "twitterbot",
    "discordbot",
    "slackbot",
    "linkedinbot",
    "googlebot",
    "bingbot",
)

_TRACKED_CHANNELS = {
    "tiktok": ("tiktok", "social", "channel_profile"),
    "instagram": ("instagram", "social", "channel_profile"),
    "facebook": ("facebook", "social", "channel_profile"),
    "youtube": ("youtube", "social", "channel_profile"),
    "x": ("x", "social", "channel_profile"),
    "shop": ("pitmark_links", "owned", "shop"),
}
_PARTNER_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,59}$")


def _html(name: str) -> HTMLResponse:
    return HTMLResponse(
        (ASSET_DIR / name).read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )


def _campaign_traffic_type(request: Request) -> str:
    user_agent = (request.headers.get("user-agent") or "").lower()
    return "preview" if any(token in user_agent for token in _PREVIEW_BOT_TOKENS) else "visit"




@router.get("/media-kit.css", include_in_schema=False)
def pitmark_media_kit_css():
    return Response(
        (ASSET_DIR / "media_kit.css").read_text(encoding="utf-8"),
        media_type="text/css",
        headers={"Cache-Control": "no-store"},
    )


# Same-origin official brand image endpoints. External CDN links can be blocked by
# browser privacy tools or site security policies, so do not make page images
# and partner downloads depend on a direct cross-site image URL.
_BRAND_ASSETS = {
    "primary": (
        "https://cdn.shopify.com/s/files/1/1067/3913/8641/files/pitmark-logo-primary-2026.png?v=1793849599",
        "pitmark_logo_wide.png",
    ),
    "tagline": (
        "https://cdn.shopify.com/s/files/1/1067/3913/8641/files/pitmark-logo-tagline-2026.png?v=1793849604",
        "pitmark_logo_wide.png",
    ),
    "emblem": (
        "https://cdn.shopify.com/s/files/1/1067/3913/8641/files/pitmark-emblem-round-2026.png?v=1793849613",
        "prt-current-logo.png",
    ),
}
_BRAND_CACHE: dict[str, bytes] = {}
_PNG_SIGNATURE = bytes.fromhex("89504e470d0a1a0a")


def _brand_png(kind: str, filename: str | None = None) -> Response:
    url, fallback = _BRAND_ASSETS[kind]
    content = _BRAND_CACHE.get(kind)
    source = "shopify"
    if content is None:
        try:
            with httpx.Client(follow_redirects=True, timeout=8.0) as client:
                fetched = client.get(url, headers={"User-Agent": "PitmarkBrandAssets/2026"})
                fetched.raise_for_status()
                if not fetched.content.startswith(_PNG_SIGNATURE) or len(fetched.content) > 8_000_000:
                    raise ValueError("Invalid official Pitmark PNG")
                content = fetched.content
                _BRAND_CACHE[kind] = content
        except (httpx.HTTPError, ValueError, OSError):
            # Always present an image rather than a broken image icon.
            content = (ASSET_DIR / fallback).read_bytes()
            source = "fallback"
    headers = {
        "Cache-Control": "public, max-age=300" if source == "shopify" else "no-store",
        "X-Pitmark-Logo-Source": source,
    }
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return Response(content=content, media_type="image/png", headers=headers)


@router.get("/media-kit", response_class=HTMLResponse, include_in_schema=False)
def pitmark_media_kit():
    return _html("media_kit.html")


@router.get("/brand/primary.png", include_in_schema=False)
@router.get("/pitmark-media-logo-wide.png", include_in_schema=False)
def pitmark_brand_primary():
    return _brand_png("primary")


@router.get("/brand/tagline.png", include_in_schema=False)
def pitmark_brand_tagline():
    return _brand_png("tagline")


@router.get("/brand/emblem.png", include_in_schema=False)
@router.get("/pitmark-media-logo-round.png", include_in_schema=False)
def pitmark_brand_emblem():
    return _brand_png("emblem")


@router.get("/media-kit/download/wide-logo.png", include_in_schema=False)
def download_pitmark_wide_logo():
    return _brand_png("primary", "Pitmark_Racing_Co_Wide_Logo.png")


@router.get("/media-kit/download/round-logo.png", include_in_schema=False)
def download_pitmark_round_logo():
    return _brand_png("emblem", "Pitmark_Racing_Co_Round_Mark.png")


@router.get("/media-kit/download/tagline-logo.png", include_in_schema=False)
def download_pitmark_tagline_logo():
    return _brand_png("tagline", "Pitmark_Racing_Co_Leave_Your_Mark.png")


@router.get("/links", response_class=HTMLResponse, include_in_schema=False)
def pitmark_links():
    return _html("links.html")


@router.get("/raceproof", include_in_schema=False)
def raceproof_redirect(request: Request):
    # Count first-party campaign traffic without storing IPs, user agents, cookies,
    # referrers, or browser identifiers. Known social/search preview crawlers are
    # separated from human-ish visits so link unfurling does not inflate the number.
    try:
        record_campaign_link(
            slug="raceproof",
            campaign=RACEPROOF_CAMPAIGN,
            source=RACEPROOF_SOURCE,
            asset=RACEPROOF_ASSET,
            traffic_type=_campaign_traffic_type(request),
        )
    except Exception:
        # Analytics must never prevent a visitor from reaching the campaign.
        pass

    return RedirectResponse(
        url=RACEPROOF_TARGET,
        status_code=302,
        headers={"Cache-Control": "no-store"},
    )



def _tracked_redirect(
    request: Request,
    *,
    slug: str,
    source: str,
    medium: str,
    campaign: str,
    asset: str,
    destination: str = "https://pitmarkracing.com/",
) -> RedirectResponse:
    try:
        record_campaign_link(
            slug=slug,
            campaign=campaign,
            source=source,
            asset=asset,
            traffic_type=_campaign_traffic_type(request),
        )
    except Exception:
        pass
    query = urlencode({
        "utm_source": source,
        "utm_medium": medium,
        "utm_campaign": campaign,
        "utm_content": asset,
    })
    separator = "&" if "?" in destination else "?"
    return RedirectResponse(
        url=f"{destination}{separator}{query}",
        status_code=302,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/tiktok", include_in_schema=False)
@router.get("/instagram", include_in_schema=False)
@router.get("/facebook", include_in_schema=False)
@router.get("/youtube", include_in_schema=False)
@router.get("/x", include_in_schema=False)
@router.get("/shop", include_in_schema=False)
def channel_redirect(request: Request):
    slug = request.url.path.strip("/").lower()
    source, medium, asset = _TRACKED_CHANNELS[slug]
    return _tracked_redirect(
        request,
        slug=slug,
        source=source,
        medium=medium,
        campaign="pitmark_channel",
        asset=asset,
    )


@router.get("/track/{slug}", include_in_schema=False)
def track_partner_redirect(slug: str, request: Request):
    clean = (slug or "").strip().lower()
    if not _PARTNER_SLUG.fullmatch(clean):
        return RedirectResponse(url="/links", status_code=302)
    return _tracked_redirect(
        request,
        slug=f"track-{clean}",
        source="track",
        medium="partner",
        campaign="racing_network",
        asset=clean,
    )


@router.get("/driver/{slug}", include_in_schema=False)
def driver_partner_redirect(slug: str, request: Request):
    clean = (slug or "").strip().lower()
    if not _PARTNER_SLUG.fullmatch(clean):
        return RedirectResponse(url="/links", status_code=302)
    return _tracked_redirect(
        request,
        slug=f"driver-{clean}",
        source="driver",
        medium="partner",
        campaign="racing_network",
        asset=clean,
    )


@router.get("/links.css", include_in_schema=False)
def pitmark_links_css():
    return Response(
        (ASSET_DIR / "links.css").read_text(encoding="utf-8"),
        media_type="text/css",
        headers={"Cache-Control": "no-store"},
    )


# Keep public partner onboarding beside the public links hub so the same Cloud
# service exposes one stable, shareable Partner Paddock without Control Center auth.
router.include_router(partner_ui.router)

# Isolated public portfolio, without Control Center authentication.
router.include_router(justin_portfolio_ui.router)
