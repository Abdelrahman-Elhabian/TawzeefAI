from __future__ import annotations

from fastapi.testclient import TestClient


def test_ui_static_assets_revalidate_and_favicon_resolves():
    from app.main import create_app

    with TestClient(create_app()) as client:
        for path in ("/", "/js/app.js", "/css/app.css", "/favicon.svg"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-cache"

        favicon = client.get("/favicon.ico", follow_redirects=False)
        assert favicon.status_code == 307
        assert favicon.headers["location"] == "/favicon.svg"
