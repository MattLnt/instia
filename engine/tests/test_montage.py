"""Tests du montage automatique.

Deux niveaux : les règles du réalisateur et la validité de la liste de montage,
vérifiables sans encoder une image ; puis un vrai rendu FFmpeg, qui seul prouve
que le graphe de filtres tient debout.
"""

from __future__ import annotations

import subprocess

import pytest

from rushcut.db import open_project
from rushcut.montage.director import (
    Brief,
    Candidate,
    LocalDirector,
    _extract_json,
    _timeline_length,
)
from rushcut.montage.lut import LUT_SIZE, build_cube
from rushcut.montage.models import Clip, Edl, Title
from rushcut.montage.music import analyze as analyze_music
from rushcut.montage.render import _escape_drawtext, _filter_path, build_command, render


def _candidate(i: int, **kw) -> Candidate:
    base = dict(
        segment_id=i,
        rush_id=i,
        source=f"rush{i}.MP4",
        start_s=0.0,
        end_s=8.0,
        score=80.0,
        camera="OSMO",
        day="J1",
        shot_at=f"2026-05-01T10:{i:02d}:00",
        is_slowmo=False,
        reason="net et stable",
        motion=35.0,
        tags=[],
    )
    base.update(kw)
    return Candidate(**base)


def _brief(**kw) -> Brief:
    base = dict(
        name="Essai",
        style="dynamique",
        target_duration_s=20.0,
        width=1080,
        height=1920,
        fps=30.0,
    )
    base.update(kw)
    return Brief(**base)


# ---------------------------------------------------------------------------
# Liste de montage


def test_duration_accounts_for_fade_overlap():
    """Deux plans reliés par un fondu se chevauchent : le montage dure moins
    que la somme de ses plans."""
    edl = Edl(
        name="x", style="dynamique", target_duration_s=10, width=1080, height=1920,
        fps=30,
        clips=[
            Clip(1, 1, "a.MP4", 0, 4),
            Clip(2, 2, "b.MP4", 0, 4, transition="fade", transition_s=1.0),
        ],
    )
    assert edl.overlap_s == pytest.approx(1.0)
    assert edl.duration_s == pytest.approx(7.0)


def test_slowmo_stretches_the_timeline():
    edl = Edl(
        name="x", style="dynamique", target_duration_s=10, width=1080, height=1920,
        fps=30, clips=[Clip(1, 1, "a.MP4", 0, 2, speed=0.5)],
    )
    assert edl.duration_s == pytest.approx(4.0)


def test_validation_rejects_an_incoherent_montage():
    edl = Edl(
        name="x", style="dynamique", target_duration_s=10, width=1080, height=1920,
        fps=30,
        clips=[
            Clip(1, 1, "a.MP4", 5.0, 2.0),                       # fin avant début
            Clip(2, 2, "b.MP4", 0, 4, transition="paillettes"),  # inconnue
            Clip(3, 3, "c.MP4", 0, 4, transition="fade", transition_s=9.0),  # trop longue
        ],
    )
    problems = edl.validate()
    assert any("fin avant début" in p for p in problems)
    assert any("transition inconnue" in p for p in problems)
    assert any("transition de" in p for p in problems)


def test_edl_roundtrip():
    edl = Edl(
        name="x", style="recap", target_duration_s=30, width=1080, height=1920,
        fps=30, clips=[Clip(1, 1, "a.MP4", 0, 3)], titles=[Title("Maroc", "J1")],
    )
    again = Edl.from_dict(edl.to_dict())
    assert again.clips[0].source == "a.MP4"
    assert again.titles[0].text == "Maroc"
    assert again.duration_s == pytest.approx(edl.duration_s)


# ---------------------------------------------------------------------------
# Réalisateur local


def test_never_two_clips_from_the_same_rush_in_a_row():
    """Enchaîner deux plans du même fichier donne l'impression de regarder
    une seule prise découpée."""
    pool = [_candidate(i, rush_id=i % 4) for i in range(1, 25)]
    edl = LocalDirector().direct(_brief(), pool)
    sources = [c.rush_id for c in edl.clips]
    assert all(a != b for a, b in zip(sources, sources[1:]))


def test_opens_on_the_best_shot():
    pool = [_candidate(i, score=50.0) for i in range(1, 12)]
    pool.append(_candidate(99, score=98.0))
    edl = LocalDirector().direct(_brief(), pool)
    assert edl.clips[0].segment_id == 99
    assert "ouverture" in edl.clips[0].why


def test_reaches_the_target_duration():
    pool = [_candidate(i) for i in range(1, 60)]
    for target in (15.0, 30.0, 45.0):
        edl = LocalDirector().direct(_brief(target_duration_s=target), pool)
        assert edl.duration_s == pytest.approx(target, rel=0.12), (
            f"cible {target}s, obtenu {edl.duration_s:.1f}s"
        )


def test_slowmo_only_on_fifty_fps_shots():
    """Ralentir du 25p saccade : seuls les plans 50p y ont droit."""
    pool = [_candidate(i, is_slowmo=(i % 2 == 0)) for i in range(1, 30)]
    edl = LocalDirector().direct(_brief(style="cinematique"), pool)
    slowed = [c for c in edl.clips if c.speed < 1.0]
    assert slowed, "le style cinématique doit utiliser des ralentis"
    by_id = {c.segment_id: c for c in pool}
    assert all(by_id[c.segment_id].is_slowmo for c in slowed)


def test_slowmo_can_be_turned_off():
    pool = [_candidate(i, is_slowmo=True) for i in range(1, 30)]
    edl = LocalDirector().direct(_brief(style="cinematique", slowmo_enabled=False), pool)
    assert all(c.speed == 1.0 for c in edl.clips)


def test_recap_style_is_chronological():
    pool = [
        _candidate(i, shot_at=f"2026-05-{i:02d}T10:00:00", day=f"J{i}")
        for i in range(1, 15)
    ]
    edl = LocalDirector().direct(_brief(style="recap", target_duration_s=25), pool)
    by_id = {c.segment_id: c for c in pool}
    dates = [by_id[c.segment_id].shot_at for c in edl.clips]
    assert dates == sorted(dates)


def test_same_seed_gives_the_same_montage():
    pool = [_candidate(i) for i in range(1, 40)]
    a = LocalDirector().direct(_brief(seed=7), pool)
    b = LocalDirector().direct(_brief(seed=7), pool)
    assert [c.segment_id for c in a.clips] == [c.segment_id for c in b.clips]


def test_different_seeds_give_different_montages():
    """Les variantes doivent être réellement distinctes, pas trois fois la même."""
    pool = [_candidate(i) for i in range(1, 60)]
    a = LocalDirector().direct(_brief(seed=1), pool)
    b = LocalDirector().direct(_brief(seed=991), pool)
    assert [c.segment_id for c in a.clips] != [c.segment_id for c in b.clips]


def test_empty_pool_is_a_clear_error():
    with pytest.raises(ValueError, match="aucun segment"):
        LocalDirector().direct(_brief(), [])


def test_clip_never_exceeds_its_segment():
    """Un plan ne peut pas durer plus que ce que le segment contient."""
    pool = [_candidate(i, start_s=2.0, end_s=4.0) for i in range(1, 40)]
    edl = LocalDirector().direct(_brief(style="cinematique"), pool)
    for c in edl.clips:
        assert c.start_s >= 2.0 - 1e-6
        assert c.end_s <= 4.0 + 1e-6


def test_produced_montage_is_always_valid():
    pool = [_candidate(i, is_slowmo=(i % 3 == 0)) for i in range(1, 50)]
    for style in ("dynamique", "cinematique", "recap"):
        edl = LocalDirector().direct(_brief(style=style), pool)
        assert edl.validate() == [], f"{style} : {edl.validate()}"


def test_timeline_length_helper_matches_edl():
    clips = [
        Clip(1, 1, "a.MP4", 0, 4),
        Clip(2, 2, "b.MP4", 0, 4, transition="fade", transition_s=0.5),
    ]
    edl = Edl(name="x", style="dynamique", target_duration_s=8, width=1080,
              height=1920, fps=30, clips=clips)
    assert _timeline_length(clips) == pytest.approx(edl.duration_s)


# ---------------------------------------------------------------------------
# Réponse de Claude


def test_json_extracted_from_a_fenced_answer():
    data = _extract_json('Voici :\n```json\n{"plans": [{"segment_id": 3}]}\n```\nVoilà.')
    assert data["plans"][0]["segment_id"] == 3


def test_unreadable_answer_is_a_clear_error():
    with pytest.raises(ValueError, match="illisible"):
        _extract_json("je n'ai pas compris la demande")


# ---------------------------------------------------------------------------
# Échappement FFmpeg — la cause d'un échec silencieux coûteux


def test_windows_drive_colon_is_escaped():
    """Sans cet échappement, `fontfile='C:/...'` fait échouer tout le graphe."""
    assert _filter_path(r"C:\Windows\Fonts\georgia.ttf") == r"C\:/Windows/Fonts/georgia.ttf"


def test_drawtext_text_is_escaped():
    assert _escape_drawtext("Maroc: jour 4") == r"Maroc\: jour 4"
    assert "\\'" in _escape_drawtext("l'oasis")


# ---------------------------------------------------------------------------
# LUT


def test_generated_lut_has_the_right_shape(tmp_path):
    path = build_cube(tmp_path / "test.cube")
    lines = [
        l for l in path.read_text(encoding="utf-8").splitlines()
        if l and not l.startswith("#")
    ]
    assert lines[0] == f"LUT_3D_SIZE {LUT_SIZE}"
    values = [l for l in lines if len(l.split()) == 3 and l[0].isdigit()]
    assert len(values) == LUT_SIZE**3


def test_lut_raises_contrast():
    """Le point sombre doit rester sombre et le point clair devenir plus clair :
    c'est tout l'intérêt de la conversion."""
    import numpy as np

    from rushcut.montage.lut import _log_to_linear, _tone_curve

    dark = _tone_curve(_log_to_linear(np.array([0.3])))
    bright = _tone_curve(_log_to_linear(np.array([0.8])))
    assert bright[0] > dark[0]
    assert 0.0 <= dark[0] <= 1.0 and 0.0 <= bright[0] <= 1.0


# ---------------------------------------------------------------------------
# Rendu


def test_command_includes_each_source_and_the_output():
    edl = Edl(
        name="x", style="dynamique", target_duration_s=6, width=1080, height=1920,
        fps=30,
        clips=[Clip(1, 1, "a.MP4", 0, 3), Clip(2, 2, "b.MP4", 0, 3)],
    )
    from pathlib import Path

    cmd = build_command(edl, Path("/projet"), Path("/out/montage.mp4"))
    assert cmd.count("-i") == 2
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "concat=n=2" in graph
    assert "crop=1080:1920" in graph
    assert cmd[-1].endswith("montage.mp4")


def test_lut_only_applied_to_log_rushes():
    from pathlib import Path

    edl = Edl(
        name="x", style="dynamique", target_duration_s=6, width=1080, height=1920,
        fps=30,
        clips=[Clip(1, 10, "a.MP4", 0, 3), Clip(2, 20, "b.MP4", 0, 3)],
    )
    cmd = build_command(
        edl, Path("/projet"), Path("/out/m.mp4"),
        lut_path=Path("/luts/x.cube"), log_rushes={10},
    )
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.count("lut3d") == 1


def test_render_refuses_an_invalid_montage(tmp_path):
    edl = Edl(name="x", style="dynamique", target_duration_s=5, width=1080,
              height=1920, fps=30, clips=[])
    from pathlib import Path

    res = render(edl, Path("."), tmp_path / "out.mp4")
    assert not res.ok
    assert "aucun plan" in res.error


@pytest.fixture(scope="module")
def sources(tmp_path_factory):
    from rushcut.ffmpeg import ffmpeg_bin

    root = tmp_path_factory.mktemp("sources")
    for i, pattern in enumerate(["testsrc2", "smptebars", "rgbtestsrc"], 1):
        subprocess.run(
            [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"{pattern}=size=640x360:rate=25:duration=4",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             str(root / f"rush{i}.MP4")],
            check=True,
        )
    return root


@pytest.mark.ffmpeg
def test_render_cuts_produces_a_playable_file(sources, tmp_path):
    edl = Edl(
        name="Essai", style="dynamique", target_duration_s=6, width=540, height=960,
        fps=25,
        clips=[
            Clip(1, 1, "rush1.MP4", 0.0, 2.0),
            Clip(2, 2, "rush2.MP4", 0.0, 2.0),
            Clip(3, 3, "rush3.MP4", 0.0, 2.0),
        ],
    )
    out = tmp_path / "cuts.mp4"
    res = render(edl, sources, out)
    assert res.ok, res.error
    assert _probe_duration(out) == pytest.approx(6.0, abs=0.5)
    assert _probe_size(out) == (540, 960)


@pytest.mark.ffmpeg
def test_render_with_fades_and_slowmo(sources, tmp_path):
    """Le cas qui casse le plus facilement : xfade enchaîné et ralenti."""
    edl = Edl(
        name="Essai", style="cinematique", target_duration_s=8, width=540, height=960,
        fps=25,
        clips=[
            Clip(1, 1, "rush1.MP4", 0.0, 2.0),
            Clip(2, 2, "rush2.MP4", 0.0, 1.0, speed=0.5, transition="fade",
                 transition_s=0.5),
            Clip(3, 3, "rush3.MP4", 0.0, 2.0, transition="fade", transition_s=0.5),
        ],
    )
    out = tmp_path / "fades.mp4"
    res = render(edl, sources, out)
    assert res.ok, res.error
    # 2 + 2 (ralenti) + 2 = 6 s, moins deux fondus de 0,5 s = 5 s.
    assert _probe_duration(out) == pytest.approx(edl.duration_s, abs=0.6)


@pytest.mark.ffmpeg
def test_render_with_a_title(sources, tmp_path):
    edl = Edl(
        name="Essai", style="dynamique", target_duration_s=4, width=540, height=960,
        fps=25,
        clips=[Clip(1, 1, "rush1.MP4", 0.0, 2.0), Clip(2, 2, "rush2.MP4", 0.0, 2.0)],
        titles=[Title(text="Maroc", subtitle="J1 · Marrakech", at_s=0.3, duration_s=2.0)],
    )
    out = tmp_path / "titre.mp4"
    res = render(edl, sources, out)
    assert res.ok, res.error


@pytest.mark.ffmpeg
def test_render_applies_the_generated_lut(sources, tmp_path):
    lut = build_cube(tmp_path / "log.cube")
    edl = Edl(
        name="Essai", style="dynamique", target_duration_s=2, width=540, height=960,
        fps=25, clips=[Clip(1, 7, "rush1.MP4", 0.0, 2.0)],
    )
    out = tmp_path / "lut.mp4"
    res = render(edl, sources, out, lut_path=lut, log_rushes={7})
    assert res.ok, res.error


@pytest.mark.ffmpeg
def test_music_analysis_finds_a_plausible_tempo(tmp_path):
    """Un clic régulier à 120 BPM doit être reconnu comme tel."""
    from rushcut.ffmpeg import ffmpeg_bin

    path = tmp_path / "clic.wav"
    # Un bip toutes les 0,5 s = 120 BPM.
    subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i",
         "sine=frequency=880:duration=8:sample_rate=22050",
         "-af", "atrim=0:8,asetrate=22050,"
                "volume='if(lt(mod(t,0.5),0.05),1,0)':eval=frame",
         str(path)],
        check=True,
    )
    beats = analyze_music(path)
    assert beats.duration_s == pytest.approx(8.0, abs=0.5)
    # On accepte le double ou la moitié : c'est l'ambiguïté classique du tempo.
    assert any(
        beats.bpm == pytest.approx(b, rel=0.12) for b in (60.0, 120.0, 240.0)
    ), f"tempo trouvé : {beats.bpm}"
    assert len(beats.beats_s) > 4


# ---------------------------------------------------------------------------


def _probe_duration(path) -> float:
    from rushcut.ffmpeg import ffprobe_bin

    out = subprocess.run(
        [ffprobe_bin(), "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    ).stdout.strip()
    return float(out)


def _probe_size(path) -> tuple[int, int]:
    from rushcut.ffmpeg import ffprobe_bin

    out = subprocess.run(
        [ffprobe_bin(), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    ).stdout.strip()
    w, h = out.split(",")
    return int(w), int(h)


@pytest.mark.ffmpeg
def test_service_end_to_end(tmp_path_factory):
    """Du dossier de rushs au MP4, en passant par la base."""
    from rushcut.ffmpeg import ffmpeg_bin
    from rushcut.montage.service import make_edl, render_edl
    from rushcut.pipeline import run_all

    root = tmp_path_factory.mktemp("projet_montage")
    for i, pattern in enumerate(["testsrc2", "mandelbrot", "rgbtestsrc"], 1):
        subprocess.run(
            [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"{pattern}=size=640x360:rate=25",
             "-t", "6", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p",
             str(root / f"DJI_2026050{i}_120000.MP4")],
            check=True,
        )

    with open_project(root) as db:
        run_all(db, with_proxies=False)
        edl, why = make_edl(db, name="Essai", duration_s=8, fmt="9:16",
                            director="local", titles=False)
        assert edl.clips
        assert edl.validate() == []
        assert "local" in why

        res = render_edl(db, edl)
        assert res.ok, res.error
        assert res.path.is_file()
        # La liste de montage est conservée à côté du fichier.
        assert res.path.with_suffix(".json").is_file()
