"""
Serving the exported web UI. Regression for a bug only a LIVE test caught: behind a Lambda Function URL the ASGI path loses its
trailing slash, and StaticFiles(html=True) answered every page with a redirect to itself (infinite loop).
"""
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[1] / "backend" / "frontend_dist"
pytestmark = pytest.mark.skipif(not DIST.is_dir(), reason="frontend not built (run aws/package.sh or `npm run build` + copy out/ to backend/frontend_dist)")


@pytest.mark.parametrize("path", ["/", "/overview", "/overview/", "/login", "/login/", "/orders", "/intelligence/", "/inventory"])
def test_pages_are_served_with_or_without_a_trailing_slash_and_never_redirect(client, path):
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 200 and "text/html" in r.headers["content-type"], (path, r.status_code)


def test_assets_binary_and_cache_headers(client):
    js = next((DIST / "_next" / "static").rglob("*.js")).relative_to(DIST).as_posix()
    r = client.get("/" + js)
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert client.get("/favicon.ico").content[:4] == b"\x00\x00\x01\x00"
    assert client.get("/overview/").headers["cache-control"] == "no-cache"


def test_unknown_paths_and_api_404s_and_no_traversal(client):
    assert client.get("/no-such-page").status_code == 404
    api = client.get("/api/v1/does-not-exist")
    assert api.status_code == 404 and api.headers["content-type"].startswith("application/json")
    for evil in ("/..%2f..%2f..%2fetc%2fpasswd", "/%2e%2e/%2e%2e/etc/passwd", "/_next/../../../etc/passwd"):
        r = client.get(evil)
        assert "root:" not in r.text and r.status_code in (200, 404)
    assert client.get("/health").json()["db"] == "up"                      # real routes are not shadowed by the catch-all


def test_head_requests_are_answered_not_405(client):
    """Next.js prefetches pages with HEAD; the live site returned 405 until the route accepted it."""
    for path in ("/overview/", "/inventory/", "/"):
        r = client.head(path)
        assert r.status_code == 200 and r.content == b""
