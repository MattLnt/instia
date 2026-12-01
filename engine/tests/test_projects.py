"""Tests de l'accueil : projets récents, ouverture, import depuis une « carte »."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rushcut import projects
from rushcut.server import create_app


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Chaque test a sa propre liste de projets récents et sa bibliothèque."""
    monkeypatch.setattr(projects, "STORE", tmp_path / "projets.json")
    monkeypatch.setattr(projects, "default_library", lambda: tmp_path / "bibliotheque")


def test_sans_projet_accueil():
    c = TestClient(create_app(None))
    assert c.get("/api/project").status_code == 409
    assert c.get("/api/projects").json()["current"] is None
    assert c.get("/api/montage/outputs").json() == []


def test_ouvrir_et_recents(tmp_path):
    folder = tmp_path / "Lisbonne"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"0" * 10)
    c = TestClient(create_app(None))
    assert c.post("/api/projects/open", json={"path": str(folder)}).status_code == 200
    assert c.get("/api/project").json()["name"] == "Lisbonne"
    rec = c.get("/api/projects").json()["recents"]
    assert rec[0]["name"] == "Lisbonne" and rec[0]["videos"] == 1
    assert c.post("/api/projects/close").json()["current"] is None
    assert c.post("/api/projects/open", json={"path": str(tmp_path / "absent")}).status_code == 404
    c.post("/api/projects/forget", json={"path": str(folder)})
    assert c.get("/api/projects").json()["recents"] == []


def test_import_sans_ecraser(tmp_path):
    src = tmp_path / "carte" / "DCIM" / "DJI_001"
    src.mkdir(parents=True)
    (src / "DJI_0001.MP4").write_bytes(b"x" * 100)
    (src / "DJI_0001.LRF").write_bytes(b"y" * 10)   # miniature caméra : ignorée
    (src / "musique.mp3").write_bytes(b"z" * 5)
    dest = tmp_path / "projet"
    r1 = projects.import_media([src.parent], dest)
    assert r1.copied == 2 and (dest / "DJI_0001.MP4").is_file()
    assert not (dest / "DJI_0001.LRF").exists()
    r2 = projects.import_media([src.parent], dest)
    assert r2.copied == 0 and r2.skipped == 2
    assert not list(dest.glob("*.part"))


@pytest.mark.ffmpeg
def test_import_complet_ouvre_et_trie(tmp_path):
    from rushcut.testmedia import DEFAULT_SET, make_rush

    card = tmp_path / "carte" / "DCIM"
    make_rush(card / "plage.mp4", DEFAULT_SET[1])
    c = TestClient(create_app(None))
    res = c.post("/api/projects/import", json={"sources": [str(card)], "name": "Essai"})
    assert res.status_code == 200, res.text
    for _ in range(200):
        job = c.get("/api/job").json()
        if job["finished"]:
            break
        time.sleep(0.2)
    assert not job["error"], job["error"]
    project = c.get("/api/project").json()
    assert project["name"] == "Essai" and project["counts"]["rushes"] == 1
    assert Path(project["root"]).parent == tmp_path / "bibliotheque"
