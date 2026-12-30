"""Public, unauthenticated professional portfolio; no business systems or user data."""
from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, RedirectResponse

router = APIRouter()
ROOT = Path(__file__).resolve().parent / "justin_portfolio"
FILES = {"style.css": "text/css", "script.js": "text/javascript"}
ASSETS = {
    "favicon.svg": "image/svg+xml",
    "justin-portrait.jpg": "image/jpeg",
    "driver-feature.jpg": "image/jpeg",
    "racing-tools.jpg": "image/jpeg",
    "inkworks.jpg": "image/jpeg",
    "sim-racing.jpg": "image/jpeg",
    "family-photo.webp": "image/webp",
    "Justin_Olson_Customer_Operations.pdf": "application/pdf",
    "Justin_Olson_Community_Management.pdf": "application/pdf",
    "Justin_Olson_Trust_and_Safety.pdf": "application/pdf",
}

@router.get("/justin", include_in_schema=False)
def portfolio_redirect():
    return RedirectResponse("/justin/", status_code=308)

@router.get("/justin/", include_in_schema=False)
def portfolio_home():
    return FileResponse(ROOT / "index.html", media_type="text/html")

@router.get("/justin/{filename}", include_in_schema=False)
def portfolio_file(filename: str):
    media = FILES.get(filename)
    if media is None:
        raise HTTPException(status_code=404)
    return FileResponse(ROOT / filename, media_type=media)

@router.get("/justin/assets/{filename}", include_in_schema=False)
def portfolio_asset(filename: str):
    media = ASSETS.get(filename)
    if media is None:
        raise HTTPException(status_code=404)
    kwargs = {"filename": filename} if media == "application/pdf" else {}
    return FileResponse(ROOT / "assets" / filename, media_type=media, **kwargs)
