"""Tests du reel Instagram : presets, montage sur le beat, rendu complet.

Les tests marqués `ffmpeg` fabriquent un vrai petit projet synthétique (mires
en mouvement + bips sur le beat, voir `rushcut.testmedia`) et font tourner
toute la chaîne jusqu'au MP4 : c'est ce qui vérifie que le graphe FFmpeg
(cadrage, LUT, zoom, letterbox, grain, titres, fondu) s'exécute vraiment.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from rushcut.ffmpeg import ffprobe_bin
from rushcut.montage.director import Brief, Candidate, LocalDirector
from rushcut.montage.models import STYLES, Clip, Edl
from rushcut.montage.music import Beats
from rushcut.montage.presets import CINE_STYLES, get_preset, load_presets
from rushcut.montage.reel import (
    ReelRequest,
    output_stem,
    replace_clip,
    rerender,
    run_reel,
    slug,
    styles_for,
)
from rushcut.montage.render import band_size, build_command


# ---------------------------------------------------------------------------
# Presets


def test_les_quatre_styles_cine_existent():
    presets = load_presets()
    for name in CINE_STYLES:
        assert name in presets, name
        p = presets[name]
        assert p["rythme"]["beats_par_plan"][0] >= 1
        assert isinstance(p["couleur"], dict) and p["couleur"]
    assert presets["moody"]["finitions"]["letterbox"] == pytest.approx(2.39)
    assert presets["blockbuster"]["rythme"]["zoom_punch"] > 0
    assert presets["kodak"]["finitions"]["grain"] > presets["golden"]["finitions"]["grain"]


def test_styles_historiques_toujours_la():
    for name in ("dynamique", "cinematique", "recap"):
        assert name in STYLES
        assert {"label", "desc", "clip_min_s", "clip_max_s"} <= set(STYLES[name])


def test_preset_inconnu_message_clair():
    with pytest.raises(ValueError, match="Styles disponibles"):
        get_preset("nexistepas")


def test_preset_utilisateur_surcharge(tmp_path, monkeypatch):
    (tmp_path / "moody.yaml").write_text(
        "label: Moody perso\nrythme: {beats_par_plan: 3}\n", encoding="utf-8"
    )
    monkeypatch.setenv("RUSHCUT_PRESETS", str(tmp_path))
    p = get_preset("moody")
    assert p["label"] == "Moody perso"
    assert p["rythme"]["beats_par_plan"] == [3, 3]


def test_style_all():
    assert styles_for("all") == list(CINE_STYLES)
    assert styles_for("Moody") == ["moody"]


def test_nommage_lieu_style_date(tmp_path):
    from datetime import date

    stem = output_stem("Lisbonne, Portugal", "moody", tmp_path, day=date(2026, 5, 2))
    assert stem.name == "lisbonne-portugal_moody_2026-05-02"
    stem.with_suffix(".mp4").write_bytes(b"x")
    again = output_stem("Lisbonne, Portugal", "moody", tmp_path, day=date(2026, 5, 2))
    assert again.name.endswith("-2")
    assert slug("Île d'Oléron") == "ile-d-oleron"


# ---------------------------------------------------------------------------
# Réalisateur


def _cand(i: int, rush: int, *, dur=6.0, score=70.0, motion=20.0, fps=30.0) -> Candidate:
    return Candidate(
        segment_id=i, rush_id=rush, source=f"r{rush}.mp4", start_s=0.0, end_s=dur,
        score=score, camera="OSMO", day=None, shot_at=None, is_slowmo=fps >= 48,
        reason="test", motion=motion, tags=[], fps=fps, width=3840, height=2160,
    )


def _brief(style: str, beats: Beats | None, duration=12.0) -> Brief:
    return Brief(name="t", style=style, target_duration_s=duration, width=1080,
                 height=1920, fps=30.0, beats=beats, titles_enabled=False)


POOL = [
    _cand(1, 1, score=90, motion=55),
    _cand(2, 2, score=80, motion=5),
    _cand(3, 3, score=75, motion=30, fps=60),
    _cand(4, 4, score=72, motion=12),
    _cand(5, 5, score=70, motion=40),
    _cand(6, 6, score=68, motion=2),
    _cand(7, 7, score=60, motion=25),
    _cand(8, 8, score=55, motion=35),
]


@pytest.mark.parametrize("style", CINE_STYLES)
def test_coupes_sur_les_temps(style):
    beats = Beats.virtual(120.0, 30.0)
    edl = LocalDirector().direct(_brief(style, beats), POOL)
    assert abs(edl.duration_s - 12.0) < 0.6
    lo, hi = STYLES[style]["beats"]
    period = 0.5
    t = 0.0
    for c in edl.clips[:-1]:
        t += c.timeline_duration_s - (
            min(c.transition_s, c.timeline_duration_s * 0.5) if c.transition != "cut" else 0
        )
        if all(x.transition == "cut" for x in edl.clips):
            # Chaque coupe tombe sur un temps (à 5 ms près).
            assert abs(t / period - round(t / period)) < 0.01, (style, t)
    for c in edl.clips[1:-1]:
        n = c.timeline_duration_s / period
        assert lo - 0.01 <= n <= hi + 0.01


def test_jamais_deux_plans_du_meme_rush():
    edl = LocalDirector().direct(_brief("blockbuster", Beats.virtual(120, 30)), POOL[:4])
    for a, b in zip(edl.clips, edl.clips[1:]):
        assert a.rush_id != b.rush_id


def test_ouverture_forte_et_fin_calme():
    edl = LocalDirector().direct(_brief("moody", Beats.virtual(120, 30)), POOL)
    assert edl.clips[0].rush_id == 1           # meilleur score + mouvement
    assert "fin" in edl.clips[-1].why
    last_motion = {c.segment_id: c.motion for c in POOL}[edl.clips[-1].segment_id]
    assert last_motion <= 12                   # un plan posé pour le fondu


def test_ralenti_seulement_sur_haute_frequence():
    edl = LocalDirector().direct(_brief("golden", Beats.virtual(100, 30)), POOL)
    for c in edl.clips:
        if c.speed < 1:
            assert c.rush_id == 3 and c.speed == pytest.approx(0.5)


def test_zoom_punch_sur_temps_forts():
    edl = LocalDirector().direct(_brief("blockbuster", Beats.virtual(120, 30)), POOL)
    assert any(c.punch for c in edl.clips)
    assert all(c.zoom1 > c.zoom0 for c in edl.clips if c.punch)


def test_sans_musique_tempo_virtuel():
    edl = LocalDirector().direct(_brief("kodak", Beats.virtual(100, 30)), POOL)
    assert edl.clips and abs(edl.duration_s - 12.0) < 0.7


def test_energie_calme():
    calm = LocalDirector().direct(
        Brief(**{**_brief("kodak", Beats.virtual(120, 30)).__dict__, "energy": -1.0}), POOL
    )
    wild = LocalDirector().direct(
        Brief(**{**_brief("kodak", Beats.virtual(120, 30)).__dict__, "energy": 1.0}), POOL
    )
    motion = {c.segment_id: c.motion for c in POOL}
    mean = lambda e: sum(motion[c.segment_id] for c in e.clips[1:-1]) / max(1, len(e.clips) - 2)  # noqa: E731
    assert mean(calm) < mean(wild)


def test_peu_de_matiere_autres_passages():
    pool = [_cand(1, 1, dur=8), _cand(2, 2, dur=8), _cand(3, 3, dur=8)]
    edl = LocalDirector().direct(_brief("kodak", Beats.virtual(120, 30)), pool)
    assert edl.duration_s >= 11.0
    # Deux passages d'un même segment ne se recouvrent jamais.
    seen: dict[int, list[tuple[float, float]]] = {}
    for c in edl.clips:
        for a, b in seen.get(c.segment_id, []):
            assert c.end_s <= a + 1e-6 or c.start_s >= b - 1e-6
        seen.setdefault(c.segment_id, []).append((c.start_s, c.end_s))


# ---------------------------------------------------------------------------
# Musique


def test_beats_decales_et_offset():
    b = Beats.virtual(120, 40)
    b.build_s = 20.0
    off = b.best_offset(15)
    assert 0 < off < 20
    s = b.shifted(off)
    assert s.beats_s[0] >= 0 and abs(s.beats_s[1] - s.beats_s[0] - 0.5) < 1e-6


# ---------------------------------------------------------------------------
# Rendu (sans encoder)


def test_commande_contient_tout():
    edl = Edl(name="t", style="moody", target_duration_s=4, width=1080, height=1920, fps=30,
              clips=[Clip(1, 1, "a.mp4", 0, 2, zoom0=1, zoom1=1.05, src_w=3840, src_h=2160,
                          framing={"cx0": 0.3, "cx1": 0.4, "cy0": 0.5, "cy1": 0.5,
                                   "confidence": 0.8, "reason": "test"}),
                     Clip(2, 2, "b.mp4", 0, 2, src_w=3840, src_h=2160)],
              finish={"letterbox": 2.39, "grain": 0.3, "vignette": 0.3, "halo": 0.3,
                      "fondu_noir_s": 1.0})
    cmd = build_command(edl, Path("."), Path("o.mp4"), luts=[Path("x.cube"), None])
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert band_size(edl) == (1080, 452)
    for needle in ("zoompan", "lut3d", "pad=1080:1920", "noise=", "vignette", "blend",
                   "fade=t=out", "setparams=color_primaries=bt709"):
        assert needle in graph, needle
    assert "-crf" in cmd and "18" in cmd and "+faststart" in cmd


# ---------------------------------------------------------------------------
# Chaîne complète sur médias synthétiques


@pytest.fixture(scope="module")
def projet(tmp_path_factory):
    from rushcut.testmedia import make_project

    return make_project(tmp_path_factory.mktemp("reel") / "rushs")


def _probe(path: Path) -> dict:
    out = subprocess.run(
        [ffprobe_bin(), "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,profile,width,height,r_frame_rate,"
         "color_primaries,color_transfer",
         "-of", "json", str(path)], capture_output=True, text=True,
    )
    return json.loads(out.stdout)


@pytest.mark.ffmpeg
def test_dry_run(projet, tmp_path):
    outs = run_reel(ReelRequest(folder=projet, music=projet / "musique-test.mp3",
                                style="moody", duration_s=10, dry_run=True,
                                out_dir=tmp_path, title="Test"))
    o = outs[0]
    assert o.video is None and o.contact_sheet.is_file() and o.plan_json.is_file()
    plan = json.loads(o.plan_json.read_text(encoding="utf-8"))
    assert plan["timeline"] and plan["montage"]["clips"] and "alternatives" in plan
    assert not list(tmp_path.glob("*.mp4"))


@pytest.mark.ffmpeg
def test_reel_complet_instagram(projet, tmp_path):
    outs = run_reel(ReelRequest(folder=projet, music=projet / "musique-test.mp3",
                                style="blockbuster", duration_s=8, out_dir=tmp_path,
                                title="Lisbonne"))
    o = outs[0]
    assert o.ok and o.video and o.video.is_file(), o.warnings
    assert o.video.name.startswith("lisbonne_blockbuster_")
    info = _probe(o.video)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (v["width"], v["height"]) == (1080, 1920)
    assert v["codec_name"] == "h264" and v["profile"] == "High"
    assert v["r_frame_rate"] == "30/1"
    assert v.get("color_primaries") == "bt709"
    assert a["codec_name"] == "aac"
    assert abs(float(info["format"]["duration"]) - 8.0) < 0.35


@pytest.mark.ffmpeg
def test_sans_musique_sans_son(projet, tmp_path):
    o = run_reel(ReelRequest(folder=projet, style="kodak", duration_s=7,
                             out_dir=tmp_path))[0]
    assert o.ok and o.video
    info = _probe(o.video)
    assert not [s for s in info["streams"] if s["codec_type"] == "audio"]


@pytest.mark.ffmpeg
def test_retouches_remplacer_et_rendre(projet, tmp_path):
    o = run_reel(ReelRequest(folder=projet, music=projet / "musique-test.mp3",
                             style="kodak", duration_s=7, dry_run=True, out_dir=tmp_path))[0]
    before = json.loads(o.plan_json.read_text(encoding="utf-8"))["montage"]["clips"]
    if not json.loads(o.plan_json.read_text(encoding="utf-8"))["alternatives"]:
        pytest.skip("pas d'alternative dans ce petit projet")
    new = replace_clip(o.plan_json, 2)
    after = json.loads(o.plan_json.read_text(encoding="utf-8"))["montage"]["clips"]
    assert after[1]["segment_id"] == new.segment_id
    assert abs((after[1]["end_s"] - after[1]["start_s"]) / after[1]["speed"]
               - (before[1]["end_s"] - before[1]["start_s"]) / before[1]["speed"]) < 0.01
    out = rerender(o.plan_json)
    assert out.ok and out.video and out.video.is_file()
