"""The single-page web UI served at `/`."""

import pytest
from httpx import AsyncClient


async def test_index_serves_html_page(client: AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>AI Resume Parser</title>" in response.text
    assert '<script src="/static/app.js" defer></script>' in response.text


async def test_index_has_strict_security_headers(client: AsyncClient) -> None:
    response = await client.get("/")
    csp = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp
    assert response.headers["X-Content-Type-Options"] == "nosniff"


async def test_page_has_no_inline_code(client: AsyncClient) -> None:
    """The CSP forbids inline scripts/styles, so the page must not rely on any."""
    html = (await client.get("/")).text
    assert "<script>" not in html
    assert "<style" not in html
    assert " style=" not in html
    assert " onclick=" not in html


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/static/app.js", "javascript"),
        ("/static/styles.css", "text/css"),
        ("/static/favicon.svg", "image/svg+xml"),
    ],
)
async def test_static_assets_are_served(client: AsyncClient, path: str, content_type: str) -> None:
    response = await client.get(path)
    assert response.status_code == 200
    assert content_type in response.headers["content-type"]


async def test_ui_script_never_uses_innerhtml(client: AsyncClient) -> None:
    """Resume text and AI output are untrusted; the UI must only insert them as text."""
    script = (await client.get("/static/app.js")).text
    assert "innerHTML" not in script
    assert "outerHTML" not in script
    assert "insertAdjacentHTML" not in script


async def test_missing_static_file_is_404(client: AsyncClient) -> None:
    response = await client.get("/static/does-not-exist.js")
    assert response.status_code == 404


async def test_ui_routes_are_not_in_api_schema(client: AsyncClient) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert "/" not in paths
    assert all(p.startswith("/api/v1") for p in paths)


async def test_page_starts_with_every_view_hidden(client: AsyncClient) -> None:
    """The script picks the view (sign in, invitation, admin, app), so none flashes first."""
    html = (await client.get("/")).text
    for view in ("auth-view", "invite-view", "admin-view", "app-view"):
        assert f'id="{view}" hidden' in html


async def test_ui_keeps_the_token_out_of_urls_and_cookies(client: AsyncClient) -> None:
    script = (await client.get("/static/app.js")).text
    assert "sessionStorage" in script
    assert "document.cookie" not in script
    assert "localStorage" not in script
    assert 'history.replaceState(null, "", "/")' in script  # the invite token leaves the URL


async def test_hidden_attribute_beats_layout_styles(client: AsyncClient) -> None:
    """Views are toggled with `hidden`; a class setting `display` must not override it."""
    css = (await client.get("/static/styles.css")).text
    assert "[hidden] { display: none !important; }" in css


BROWSER = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


@pytest.mark.parametrize("path", ["/]", "/)", "/**", "/index.html", "/some/old/page"])
async def test_unknown_page_in_browser_redirects_home(anon_client: AsyncClient, path: str) -> None:
    response = await anon_client.get(path, headers=BROWSER)
    assert response.status_code == 307
    assert response.headers["location"] == "/"


async def test_unknown_path_without_html_accept_stays_json_404(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/]")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.parametrize("path", ["/api/v1/nope", "/static/does-not-exist.js"])
async def test_api_and_static_404s_are_not_redirected(anon_client: AsyncClient, path: str) -> None:
    response = await anon_client.get(path, headers=BROWSER)
    assert response.status_code == 404


async def test_unknown_page_post_is_not_redirected(anon_client: AsyncClient) -> None:
    response = await anon_client.post("/]", headers=BROWSER)
    assert response.status_code in (404, 405)


async def test_favicon_ico_points_to_svg_icon(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/favicon.ico")
    assert response.status_code == 308
    assert response.headers["location"] == "/static/favicon.svg"
