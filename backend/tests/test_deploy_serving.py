from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import _normalize_db_url
from app.main import _mount_frontend, app


def test_normalize_postgres_url():
    assert _normalize_db_url("postgres://u:p@host:5432/db") == "postgresql://u:p@host:5432/db"
    assert _normalize_db_url("postgresql://u:p@host:5432/db") == "postgresql://u:p@host:5432/db"
    assert _normalize_db_url("sqlite:///./doorstep.db") == "sqlite:///./doorstep.db"


def test_mount_frontend_serves_spa_and_blocks_traversal(tmp_path: Path):
    dist = tmp_path / "frontend" / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>Doorstep SPA</body></html>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")

    test_app = FastAPI()

    @test_app.get("/health")
    def health():
        return {"status": "ok"}

    _mount_frontend(test_app, dist)
    client = TestClient(test_app)

    assert client.get("/health").json() == {"status": "ok"}
    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "Doorstep SPA" in root_res.text

    asset_res = client.get("/assets/app.js")
    assert asset_res.status_code == 200
    assert "console.log('ok')" in asset_res.text

    spa_res = client.get("/ops/shipments/DLV123")
    assert spa_res.status_code == 200
    assert "Doorstep SPA" in spa_res.text

    assert client.get("/api/unknown-endpoint").status_code == 404

    trav_res = client.get("/../secret.txt")
    assert "TOP_SECRET" not in trav_res.text


def test_mount_frontend_skips_missing_dist(tmp_path: Path):
    test_app = FastAPI()
    _mount_frontend(test_app, tmp_path / "does_not_exist")
    client = TestClient(test_app)
    assert client.get("/").status_code == 404


def test_real_app_serves_health_and_built_frontend():
    client = TestClient(app)
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    dist_index = Path(__file__).resolve().parents[2] / "frontend" / "dist" / "index.html"
    if dist_index.is_file():
        root = client.get("/")
        assert root.status_code == 200
        assert "<div id=\"root\"></div>" in root.text
        assert client.get("/api/nonexistent").status_code == 404
