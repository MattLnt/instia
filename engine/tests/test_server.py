"""Tests du serveur local.

On vérifie surtout ce que l'interface attend réellement : la forme des
données, le fait qu'un verdict posé à la main survive, et le support de
l'en-tête Range sans lequel on ne peut pas se déplacer dans une vidéo.
"""

from __future__ import annotations

import subprocess

import pytest
from fastapi.testclient import TestClient

from rushcut.db import open_project
from rushcut.pipeline import run_all
from rushcut.server import create_app


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    """Un petit projet réel : deux rushs analysés de bout en bout."""
    from rushcut.ffmpeg import ffmpeg_bin

    root = tmp_path_factory.mktemp("projet")
    size = "320x180"

    def make(name: str, args: list[str]) -> None:
        subprocess.run(
            [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", *args,
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             str(root / name)],
            check=True,
        )

    make("DJI_20251012_0931.MP4", [
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration=4",
        "-f", "lavfi", "-i", f"smptebars=size={size}:rate=25:duration=4",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
    ])
    make("DJI_20251013_1025.MP4", [
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration=5",
    ])

    with open_project(root) as db:
        run_all(db, with_proxies=False)
    return root


@pytest.fixture(scope="module")
def client(project):
    with TestClient(create_app(project)) as c:
        yield c


@pytest.mark.ffmpeg
def test_project_summary(client):
    data = client.get("/api/project").json()
    assert data["counts"]["rushes"] == 2
    assert data["counts"]["shots"] >= 3
    assert data["days"], "les journées de tournage doivent être numérotées"
    assert data["encoder"]


@pytest.mark.ffmpeg
def test_rushes_carry_what_the_grid_needs(client):
    rushes = client.get("/api/rushes").json()
    assert len(rushes) == 2
    for r in rushes:
        assert r["filename"].endswith(".MP4")
        assert r["duration"] > 0
        assert r["status"] == "analyzed"
        assert r["shots"] >= 1


@pytest.mark.ffmpeg
def test_shots_carry_their_explanation(client):
    shots = client.get("/api/shots").json()
    assert shots
    for s in shots:
        assert s["verdict"] in ("keep", "reject", "dup")
        assert s["reason"], "une décision sans raison n'est pas affichable"
        assert s["why"]
        assert isinstance(s["flags"], list)


@pytest.mark.ffmpeg
def test_manual_verdict_is_stored_and_wins(client):
    shots = client.get("/api/shots").json()
    target = shots[0]
    flipped = "reject" if target["verdict"] == "keep" else "keep"

    updated = client.post(
        f"/api/shots/{target['id']}/mark", json={"user_verdict": flipped}
    ).json()
    assert updated["userVerdict"] == flipped
    assert updated["verdict"] == target["verdict"], "le verdict moteur est conservé"

    again = next(s for s in client.get("/api/shots").json() if s["id"] == target["id"])
    assert again["userVerdict"] == flipped


@pytest.mark.ffmpeg
def test_accept_all_validates_the_remaining_decisions(client):
    client.post("/api/shots/accept-all")
    shots = client.get("/api/shots").json()
    assert all(s["userVerdict"] for s in shots)


@pytest.mark.ffmpeg
def test_media_supports_range_requests(client):
    """Sans Range, impossible de se déplacer dans un plan."""
    rush = client.get("/api/rushes").json()[0]
    full = client.get(f"/api/media/{rush['id']}")
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"

    partial = client.get(
        f"/api/media/{rush['id']}", headers={"range": "bytes=0-1023"}
    )
    assert partial.status_code == 206
    assert len(partial.content) == 1024
    assert partial.headers["content-range"].startswith("bytes 0-1023/")


@pytest.mark.ffmpeg
def test_shot_thumbnails_are_specific_to_each_shot(client):
    """Deux plans d'un même rush ne doivent pas montrer la même image."""
    shots = client.get("/api/shots").json()
    same_rush = [s for s in shots if s["rushId"] == shots[0]["rushId"]]
    if len(same_rush) < 2:
        pytest.skip("le projet de test n'a pas deux plans dans un même rush")

    images = []
    for s in same_rush[:2]:
        res = client.get(f"/api/shot-thumb/{s['id']}")
        assert res.status_code == 200
        assert res.headers["content-type"] == "image/jpeg"
        images.append(res.content)
    assert images[0] != images[1]


@pytest.mark.ffmpeg
def test_settings_roundtrip_through_the_api(client):
    client.post("/api/settings", json={"severity": "strict"})
    assert client.get("/api/project").json()["settings"]["severity"] == "strict"
    client.post("/api/settings", json={"severity": "equilibre"})


@pytest.mark.ffmpeg
def test_export_lists_only_kept_segments(client):
    res = client.post("/api/export").json()
    assert res["count"] >= 1
    assert res["seconds"] > 0
    assert res["path"].endswith("segments.json")


def test_unknown_ids_answer_404(project):
    with TestClient(create_app(project)) as c:
        assert c.get("/api/rushes/9999").status_code == 404
        assert c.get("/api/shot-thumb/9999").status_code == 404
