"""Tests du moteur de tri.

Les tests marques `ffmpeg` fabriquent de vraies petites videos et font tourner
le pipeline complet : c'est la seule facon de verifier que les mesures
d'image, et pas seulement la plomberie, se comportent comme prevu.
"""

from __future__ import annotations

import subprocess
import sqlite3

import numpy as np
import pytest

from rushcut.analyze import (
    FrameMetrics,
    ShotWindow,
    _best_window,
    _best_windows,
    _phash,
    detect_cuts,
    detect_log_profile,
)
from rushcut.config import Settings
from rushcut.db import open_project
from rushcut.dedupe import find_groups, hamming
from rushcut.score import composite_score, judge, segment_rows


# ---------------------------------------------------------------------------
# Reglages


def test_settings_roundtrip():
    s = Settings(severity="strict", analysis_fps=12.0)
    assert Settings.from_json(s.to_json()) == s


def test_weights_sum_to_100():
    assert Settings().weights.total() == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# Base


def test_upsert_is_idempotent(tmp_path):
    with open_project(tmp_path) as db:
        a = db.upsert_rush(rel_path="a.MP4", filename="a.MP4", content_key="k",
                           size_bytes=1, mtime=1.0, duration_s=10.0)
        b = db.upsert_rush(rel_path="sous/a.MP4", filename="a.MP4", content_key="k",
                           size_bytes=1, mtime=1.0, duration_s=11.0)
        assert a == b
        assert db.rush(a)["duration_s"] == 11.0
        assert db.rush(a)["rel_path"] == "sous/a.MP4"


def test_reanalysis_preserves_human_choice(tmp_path):
    """Une reanalyse met a jour les mesures mais jamais une decision humaine."""
    with open_project(tmp_path) as db:
        rush = db.upsert_rush(rel_path="a.MP4", filename="a.MP4", content_key="k",
                              size_bytes=1, mtime=1.0)
        ids = db.replace_shots(rush, [
            {"idx": 1, "start_s": 0.0, "end_s": 4.0, "score": 50.0, "verdict": "reject"},
        ])
        db.conn.execute("UPDATE shots SET user_verdict='keep', user_rating=5 WHERE id=?",
                        (ids[0],))
        db.conn.commit()

        db.replace_shots(rush, [
            {"idx": 1, "start_s": 0.05, "end_s": 4.0, "score": 90.0, "verdict": "keep"},
        ])
        shot = db.shots(rush)[0]
        assert shot["user_verdict"] == "keep"
        assert shot["user_rating"] == 5
        assert shot["score"] == 90.0


def test_shot_bounds_moved_drops_stale_human_choice(tmp_path):
    """Si le plan a change de bornes, le choix humain ne le suit pas : il
    portait sur une autre image."""
    with open_project(tmp_path) as db:
        rush = db.upsert_rush(rel_path="a.MP4", filename="a.MP4", content_key="k",
                              size_bytes=1, mtime=1.0)
        ids = db.replace_shots(rush, [
            {"idx": 1, "start_s": 0.0, "end_s": 4.0, "verdict": "keep"},
        ])
        db.conn.execute("UPDATE shots SET user_verdict='reject' WHERE id=?", (ids[0],))
        db.conn.commit()
        db.replace_shots(rush, [
            {"idx": 1, "start_s": 9.0, "end_s": 14.0, "verdict": "keep"},
        ])
        assert db.shots(rush)[0]["user_verdict"] is None


# ---------------------------------------------------------------------------
# Decoupage en plans


def _metrics(deltas: list[float]) -> FrameMetrics:
    m = FrameMetrics()
    m.content_delta = deltas
    m.sharpness = [100.0] * len(deltas)
    m.shift = [0.0] * len(deltas)
    return m


def test_cuts_respect_minimum_shot_duration():
    """Deux pics rapproches ne doivent pas produire deux plans d'une image."""
    settings = Settings(analysis_fps=8.0, shot_min_duration_s=1.0)  # 8 images mini
    deltas = [1.0] * 40
    for i in (10, 12, 14, 30):
        deltas[i] = 200.0
    cuts = detect_cuts(_metrics(deltas), settings)
    assert cuts[0] == 0
    assert 10 in cuts
    assert 12 not in cuts and 14 not in cuts  # trop proches du precedent
    assert 30 in cuts


def test_no_cut_on_uniform_content():
    settings = Settings()
    assert detect_cuts(_metrics([2.0] * 50), settings) == [0]


def test_best_window_finds_the_good_passage():
    quality = np.array([0.0] * 10 + [100.0] * 10 + [0.0] * 10)
    start, end = _best_window(quality, 10)
    assert (start, end) == (10, 20)


def test_best_window_returns_everything_when_too_short():
    assert _best_window(np.ones(5), 10) == (0, 5)


def test_several_windows_from_one_long_take():
    """Une prise continue de 3 min contient plusieurs bons moments : on doit
    tous les recuperer, pas seulement le meilleur."""
    quality = np.zeros(300)
    quality[10:20] = 100.0
    quality[150:160] = 90.0
    quality[280:290] = 80.0
    windows = _best_windows(quality, length=10, count=3, gap=5)
    assert len(windows) == 3
    assert windows == sorted(windows)                      # ordre chronologique
    starts = [w[0] for w in windows]
    assert starts == [10, 150, 280]


def test_windows_never_overlap():
    rng = np.random.default_rng(3)
    quality = rng.random(200) * 100
    windows = _best_windows(quality, length=20, count=4, gap=8)
    for (_, end), (start, _) in zip(windows, windows[1:]):
        assert start >= end + 8


# ---------------------------------------------------------------------------
# Empreintes et doublons


def test_phash_is_stable_under_small_exposure_change():
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (32, 32)).astype(np.float32)
    brighter = np.clip(img + 12.0, 0, 255)
    assert hamming(_phash(img), _phash(brighter)) <= 6


def test_phash_differs_on_different_images():
    rng = np.random.default_rng(1)
    a = rng.integers(0, 255, (32, 32)).astype(np.float32)
    b = rng.integers(0, 255, (32, 32)).astype(np.float32)
    assert hamming(_phash(a), _phash(b)) > 16


def _row(**kw) -> sqlite3.Row:
    base = {
        "id": 1, "phash": "0" * 16, "verdict": "keep", "user_verdict": None,
        "camera": "DRONE", "shot_at": "2025-10-15T18:40:00", "score": 80.0,
        "start_s": 0.0, "end_s": 4.0, "filename": "a.MP4", "idx": 1,
    }
    base.update(kw)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cols = ", ".join(f'? AS "{k}"' for k in base)
    return conn.execute(f"SELECT {cols}", list(base.values())).fetchone()


def test_duplicates_grouped_and_best_wins():
    groups = find_groups([
        _row(id=1, phash="ffffffffffffffff", score=70.0),
        _row(id=2, phash="fffffffffffffffe", score=90.0),
    ])
    assert len(groups) == 1
    assert groups[0].winner_id == 2            # le meilleur score gagne
    assert [d[0] for d in groups[0].duplicates] == [1]


def test_different_cameras_are_never_duplicates():
    """Un plan drone et un plan a la main du meme sujet racontent autre chose."""
    groups = find_groups([
        _row(id=1, phash="ffffffffffffffff", camera="DRONE"),
        _row(id=2, phash="ffffffffffffffff", camera="OSMO"),
    ])
    assert groups == []


def test_time_window_prevents_cross_day_duplicates():
    groups = find_groups(
        [
            _row(id=1, phash="ffffffffffffffff", shot_at="2025-10-13T10:00:00"),
            _row(id=2, phash="ffffffffffffffff", shot_at="2025-10-15T10:00:00"),
        ],
        time_window_min=45.0,
    )
    assert groups == []


def test_rejected_shots_are_not_deduplicated():
    groups = find_groups([
        _row(id=1, phash="ffffffffffffffff", verdict="reject"),
        _row(id=2, phash="ffffffffffffffff", verdict="reject"),
    ])
    assert groups == []


# ---------------------------------------------------------------------------
# Verdicts


def _shot(**kw) -> ShotWindow:
    base = dict(
        idx=1, start_s=0.0, end_s=6.0, sharpness=80.0, stability=85.0,
        exposure=88.0, composition=70.0, motion=35.0, shake_raw=0.001,
        clip_high=0.0, clip_low=0.0, luma_mean=115.0, luma_std=50.0,
        phash="0" * 16, flags=[], windows=[(0.5, 5.5)],
    )
    base.update(kw)
    return ShotWindow(**base)


def test_good_shot_is_kept():
    assert judge(_shot(), Settings()).verdict == "keep"


def test_blurry_shot_is_rejected_with_reason():
    v = judge(_shot(flags=["flou"], sharpness=12.0), Settings())
    assert v.verdict == "reject"
    assert "flou" in v.reason


def test_most_serious_defect_is_the_one_explained():
    v = judge(_shot(flags=["tremble", "objectif_masque", "flou"]), Settings())
    assert "objectif" in v.reason


def test_too_short_after_trim_is_rejected():
    v = judge(_shot(windows=[(0.6, 1.4)]), Settings())
    assert v.verdict == "reject"
    assert "court" in v.reason


def test_reasons_differ_between_similar_shots():
    """La liste de revue doit distinguer les plans, pas repeter la meme phrase.

    Sur de vrais rushs, tous les plans gardes sont nets, stables et bien
    exposes : c'est le caractere du mouvement qui les differencie.
    """
    s = Settings()
    reasons = {
        judge(_shot(motion=m), s).reason for m in (5.0, 20.0, 40.0, 80.0)
    }
    assert len(reasons) == 4


def test_long_shot_yields_several_segments():
    shot = _shot(windows=[(0.0, 8.0), (20.0, 28.0), (45.0, 53.0)])
    rows = segment_rows(1, shot, 80.0, Settings())
    assert len(rows) == 3
    assert shot.kept_duration_s == pytest.approx(24.0)
    assert "3 passages" in judge(shot, Settings()).reason


def test_windows_shorter_than_minimum_are_not_exported():
    shot = _shot(windows=[(0.0, 8.0), (20.0, 20.9)])
    rows = segment_rows(1, shot, 80.0, Settings())
    assert len(rows) == 1
    assert rows[0]["end_s"] == 8.0


def test_cleanup_disabled_keeps_everything_long_enough():
    v = judge(_shot(flags=["flou", "tremble"]), Settings(cleanup_enabled=False))
    assert v.verdict == "keep"


def test_score_rewards_moderate_motion():
    """Un plan fige et un plan frenetique valent moins qu'un plan qui respire."""
    s = Settings()
    calm = composite_score(_shot(motion=0.0), s, camera="OSMO")
    good = composite_score(_shot(motion=35.0), s, camera="OSMO")
    wild = composite_score(_shot(motion=100.0), s, camera="OSMO")
    assert good > calm and good > wild


def test_log_profile_detected_from_histogram():
    m = FrameMetrics()
    n = 20
    m.sharpness = [100.0] * n
    m.clip_low = [0.0] * n        # noirs leves
    m.clip_high = [0.0] * n       # pas de hautes lumieres ecretees
    m.luma_std = [30.0] * n       # contraste plat
    m.sat_mean = [40.0] * n       # saturation basse
    assert detect_log_profile(m) is True


def test_normal_footage_is_not_mistaken_for_log():
    m = FrameMetrics()
    n = 20
    m.sharpness = [100.0] * n
    m.clip_low = [0.01] * n
    m.clip_high = [0.01] * n
    m.luma_std = [60.0] * n
    m.sat_mean = [110.0] * n
    assert detect_log_profile(m) is False


# ---------------------------------------------------------------------------
# Pipeline complet, sur de vraies images


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory):
    """Trois rushs synthetiques : un propre a trois plans, un flou, un noir."""
    from rushcut.ffmpeg import ffmpeg_bin

    out = tmp_path_factory.mktemp("rushs")
    size = "640x360"

    def make(name: str, args: list[str]) -> None:
        subprocess.run(
            [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", *args,
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             str(out / name)],
            check=True,
        )

    make("DJI_20251012_0931.MP4", [
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration=4",
        "-f", "lavfi", "-i", f"smptebars=size={size}:rate=25:duration=4",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
    ])
    make("DJI_20251012_1104.MP4", [
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration=4",
        "-vf", "boxblur=20:2",
    ])
    make("DJI_20251013_1025.MP4", [
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=50:duration=3",
    ])
    return out


@pytest.mark.ffmpeg
def test_pipeline_end_to_end(fixtures):
    from rushcut.pipeline import run_all

    with open_project(fixtures) as db:
        result = run_all(db, with_proxies=False)
        assert result["indexes"] == 3
        assert result["erreurs"] == 0

        counts = db.counts()
        assert counts["rushes"] == 3
        # Le premier fichier contient deux plans bien distincts.
        assert counts["shots"] >= 4

        by_name = {r["filename"]: r for r in db.rushes()}
        assert by_name["DJI_20251013_1025.MP4"]["is_slowmo"] == 1
        assert by_name["DJI_20251012_0931.MP4"]["day_label"] == "J1"
        assert by_name["DJI_20251013_1025.MP4"]["day_label"] == "J2"

        blurry = db.shots(by_name["DJI_20251012_1104.MP4"]["id"])
        assert all(s["verdict"] == "reject" for s in blurry)
        assert all("flou" in (s["reason"] or "") for s in blurry)


@pytest.mark.ffmpeg
def test_relaunch_skips_already_analyzed(fixtures):
    """La reprise apres interruption ne retraite pas ce qui est deja fait."""
    from rushcut.pipeline import analyze, scan

    with open_project(fixtures) as db:
        scan(db)
        analyze(db)
        done, errors = analyze(db)          # deuxieme passage
        assert (done, errors) == (0, 0)
        done, _ = analyze(db, force=True)   # sauf si on force
        assert done == 3


@pytest.mark.ffmpeg
def test_export_contains_only_kept_segments(fixtures, tmp_path):
    import json

    from rushcut.pipeline import run_all, export_segments

    with open_project(fixtures) as db:
        run_all(db, force=True, with_proxies=False)
        path = export_segments(db, tmp_path / "segments.json")
        data = json.loads(path.read_text(encoding="utf-8"))

        assert data["segments"], "le montage automatique a besoin de matiere"
        for seg in data["segments"]:
            assert seg["duree_s"] >= Settings().segment_min_duration_s
            assert seg["fin_s"] > seg["debut_s"]
            assert "DJI_20251012_1104" not in seg["fichier"]  # le flou est ecarte
