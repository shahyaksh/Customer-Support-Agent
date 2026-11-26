from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


def test_healthz_reports_ok() -> None:
    response = TestClient(app).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_bundled_ui_is_served_without_shadowing_the_api(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles

    (tmp_path / "index.html").write_text("<h1>Acme Cloud Support</h1>")
    site = FastAPI()
    site.get("/healthz")(lambda: {"status": "ok"})
    site.mount("/", StaticFiles(directory=tmp_path, html=True), name="web")  # as main.py does in the image
    client = TestClient(site)
    assert "Acme Cloud Support" in client.get("/").text
    assert client.get("/healthz").json() == {"status": "ok"}
