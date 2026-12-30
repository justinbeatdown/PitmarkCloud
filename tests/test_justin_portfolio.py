from html.parser import HTMLParser
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from utils.security import SecurityHeadersMiddleware

# Avoid API package initialization, which intentionally loads unrelated app services.
_spec = spec_from_file_location('justin_portfolio_ui', Path(__file__).resolve().parents[1] / 'api' / 'justin_portfolio_ui.py')
assert _spec and _spec.loader
justin_portfolio_ui = module_from_spec(_spec)
_spec.loader.exec_module(justin_portfolio_ui)


class AssetLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.local = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("href", "src") and value and (value.startswith("assets/") or value in ("style.css", "script.js")):
                self.local.append(value)


def test_public_portfolio_isolated_routes_and_security():
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(justin_portfolio_ui.router)
    client = TestClient(app)
    response = client.get("/justin", follow_redirects=False)
    assert response.status_code == 308 and response.headers["location"] == "/justin/"
    response = client.get("/justin/")
    assert response.status_code == 200
    assert "Justin Olson" in response.text
    assert 'src="assets/family-photo.webp"' in response.text
    assert 'src="assets/sim-racing.jpg"' not in response.text
    assert "724-944" not in response.text
    policy = response.headers["content-security-policy"]
    assert "script-src 'self'" in policy and "style-src 'self'" in policy
    assert "img-src 'self'" in policy and "unsafe-inline" not in policy
    links = AssetLinks()
    links.feed(response.text)
    for path in links.local:
        asset = client.get("/justin/" + path)
        assert asset.status_code == 200, path
        assert len(asset.content) > 100
        if path.endswith(".pdf"):
            assert asset.content.startswith(b"%PDF")
            assert "attachment" in asset.headers["content-disposition"]
        if path.endswith(".webp"):
            assert asset.headers["content-type"] == "image/webp"
            assert asset.content.startswith(b"RIFF") and asset.content[8:12] == b"WEBP"
        if path.endswith(".jpg"):
            assert asset.content.startswith(b"\xff\xd8")
    assert client.get("/justin/assets/not-public.txt").status_code == 404
    assert client.get("/justin/not-public.txt").status_code == 404
