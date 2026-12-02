"""Tests de l'accueil : projets récents, ouverture, import depuis une « carte »."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rushcut import projects
from rushcut.server import create_app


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
    # L'ouverture a lancé le tri du faux fichier : on attend sa fin.
    for _ in range(100):
        if not c.get("/api/job").json()["running"]:
            break
        time.sleep(0.2)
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


@pytest.mark.ffmpeg
def test_ouvrir_un_dossier_lance_le_tri(tmp_path):
    """Ouvrir un dossier jamais trié lance le tri : la bibliothèque se remplit."""
    from rushcut.testmedia import DEFAULT_SET, make_rush

    folder = tmp_path / "Maroc"
    make_rush(folder / "souk.mp4", DEFAULT_SET[1])
    c = TestClient(create_app(None))
    res = c.post("/api/projects/open", json={"path": str(folder)}).json()
    assert res["sorting"] is True
    for _ in range(200):
        job = c.get("/api/job").json()
        if job["finished"]:
            break
        time.sleep(0.2)
    assert not job["error"], job["error"]
    rushes = c.get("/api/rushes").json()
    assert len(rushes) == 1 and rushes[0]["status"] == "analyzed"
    # Deuxième ouverture : rien de nouveau, pas de nouveau tri.
    c.post("/api/projects/close")
    assert c.post("/api/projects/open", json={"path": str(folder)}).json()["sorting"] is False


@pytest.mark.ffmpeg
def test_apercu_des_variantes(tmp_path):
    """Chaque variante se prévisualise : rendu basse définition, puis immédiat."""
    from rushcut.testmedia import make_project

    root = make_project(tmp_path / "proj")
    c = TestClient(create_app(None))
    c.post("/api/projects/open", json={"path": str(root)})

    def wait():
        for _ in range(600):
            job = c.get("/api/job").json()
            if job["finished"]:
                return job
            time.sleep(0.2)
        raise AssertionError("tâche trop longue")

    assert not wait()["error"]
    v = c.post("/api/montage/variants", json={"count": 2, "duration_s": 10, "fmt": "9:16"})
    assert v.status_code == 200, v.text
    first = c.post("/api/montage/preview", json={"index": 0}).json()
    assert first["ready"] is False
    assert not wait()["error"]
    again = c.post("/api/montage/preview", json={"index": 0}).json()
    assert again == {"name": first["name"], "ready": True}
    assert c.get(f"/api/montage/preview/{first['name']}").status_code == 200
    assert c.get("/api/montage/preview/..%5Cindex.db").status_code in (400, 404)


def test_interface_jamais_perimee():
    """La page de l'interface est toujours revalidée (pas de vieille version)."""
    c = TestClient(create_app(None))
    r = c.get("/")
    if r.status_code == 200:
        assert r.headers["cache-control"] == "no-cache"
    assert "cache-control" not in c.get("/api/projects").headers
