"""Tests du recadrage intelligent.

D'abord la geometrie (taille de fenetre, filtre FFmpeg), verifiable sans
video ; puis des videos synthetiques fabriquees par FFmpeg, ou l'on sait
exactement ou est le sujet, et un vrai recadrage FFmpeg avec le filtre produit.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import numpy as np
import pytest

from rushcut.reframe import (
    Framing,
    _summarize,
    _FrameReading,
    analyze_framing,
    crop_filter,
    crop_window,
)

W, H, FPS = 640, 360, 25
NINE_SIXTEEN = 9 / 16


# --- Geometrie ----------------------------------------------------------------


def test_crop_window_16_9_vers_9_16():
    w, h = crop_window(Framing.center(), 3840, 2160, NINE_SIXTEEN)
    assert h == 2160
    assert w % 2 == 0 and h % 2 == 0
    assert abs(w / h - NINE_SIXTEEN) < 0.01


def test_crop_window_vertical_vers_bande():
    w, h = crop_window(Framing.center(), 1080, 1920, 2.39)
    assert w == 1080 and h % 2 == 0
    assert abs(w / h - 2.39) < 0.02


def test_crop_window_zoom():
    w1, h1 = crop_window(Framing.center(), 3840, 2160, NINE_SIXTEEN)
    w2, h2 = crop_window(Framing.center(), 3840, 2160, NINE_SIXTEEN, zoom=1.5)
    assert w2 < w1 and h2 < h1 and w2 % 2 == 0 and h2 % 2 == 0


def test_framing_aller_retour_dict():
    f = Framing(0.3, 0.6, 0.5, 0.5, 0.8, "visage à gauche")
    assert Framing.from_dict(f.to_dict()) == f


def _eval_x(expr: str, t: float) -> float:
    """Evalue une expression de crop simple (clip, + - * /) en Python."""
    e = expr.strip("'").replace("t", f"({t})")
    return float(eval(e, {"clip": lambda v, a, b: min(max(v, a), b)}))


def test_crop_filter_fixe_et_borne():
    f = Framing(0.99, 0.99, 0.5, 0.5, 1.0, "test")
    flt = crop_filter(f, 3840, 2160, NINE_SIXTEEN, 4.0)
    m = re.fullmatch(r"crop=(\d+):(\d+):(\d+):(\d+)", flt)
    assert m, flt
    w, h, x, y = map(int, m.groups())
    assert x + w <= 3840 and y + h <= 2160 and x >= 0


def test_crop_filter_panoramique_adouci():
    f = Framing(0.2, 0.8, 0.5, 0.5, 1.0, "test")
    flt = crop_filter(f, 3840, 2160, NINE_SIXTEEN, 4.0)
    w = int(flt.split("=")[1].split(":")[0])
    x_expr = re.search(r":('[^']+')", flt).group(1)
    xs = [_eval_x(x_expr, t) for t in np.linspace(-0.5, 4.5, 51)]
    assert all(0 <= x <= 3840 - w for x in xs)
    assert all(b >= a - 1e-9 for a, b in zip(xs, xs[1:]))  # monotone
    # Smoothstep : depart lent (moins que le lineaire au premier dixieme).
    lin = xs[5] + (xs[-6] - xs[5]) * 0.1
    assert _eval_x(x_expr, 0.4) < lin


def test_zone_morte_et_vitesse_max():
    # Derive minime : plan fixe.
    r = [_FrameReading(t, 0.6 + 0.005 * t, 0.5, 0.9, {"saillance": 1.0}) for t in np.arange(0, 4, 0.5)]
    f = _summarize(r, 4.0, 0.316, 1.0)
    assert f.cx0 == f.cx1
    # Sujet tres rapide : la vitesse du panoramique est plafonnee.
    r = [_FrameReading(t, 0.2 + 0.3 * t, 0.5, 0.9, {"mouvement": 1.0}) for t in np.arange(0, 2, 0.25)]
    f = _summarize(r, 2.0, 0.316, 1.0)
    assert f.cx1 > f.cx0
    assert f.cx1 - f.cx0 <= 0.12 * 2.0 + 1e-6


def test_confiance_faible_centre():
    r = [_FrameReading(t, 0.8, 0.5, 0.05, {"saillance": 1.0}) for t in np.arange(0, 3, 0.5)]
    f = _summarize(r, 3.0, 0.316, 1.0)
    assert f.cx0 == f.cx1 == 0.5


# --- Videos synthetiques ------------------------------------------------------


def _write_video(path: Path, frames: list[np.ndarray]) -> Path:
    from rushcut.ffmpeg import ffmpeg_bin

    h, w = frames[0].shape[:2]
    proc = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(FPS),
         "-i", "pipe:0", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
         "-pix_fmt", "yuv420p", str(path)],
        input=b"".join(f.tobytes() for f in frames),
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return path


def _background(rng: np.random.Generator, noise: float = 3.0) -> np.ndarray:
    base = np.full((H, W, 3), 110, np.float32)
    return np.clip(base + rng.normal(0, noise, base.shape), 0, 255)


def _texture(rng: np.random.Generator, size: int = 70) -> np.ndarray:
    """Damier colore et bruite : texture riche, comme un vrai sujet."""
    yy, xx = np.mgrid[0:size, 0:size]
    checker = (((yy // 10) + (xx // 10)) % 2).astype(np.float32)
    tex = np.stack([checker * 220 + 20, (1 - checker) * 180 + 40, checker * 60 + 120], -1)
    return np.clip(tex + rng.normal(0, 15, tex.shape), 0, 255)


def _paste(img: np.ndarray, tex: np.ndarray, cx: float, cy: float) -> None:
    s = tex.shape[0]
    x0 = int(round(cx * W - s / 2))
    y0 = int(round(cy * H - s / 2))
    img[y0:y0 + s, x0:x0 + s] = tex


def _analyze(path: Path, dur: float) -> Framing:
    return analyze_framing(path, 0.0, dur, src_w=W, src_h=H, out_aspect=NINE_SIXTEEN)


@pytest.mark.ffmpeg
def test_sujet_mobile_suivi(tmp_path):
    rng = np.random.default_rng(1)
    tex = _texture(rng)
    n = int(3.0 * FPS)
    frames = []
    for i in range(n):
        img = _background(rng)
        _paste(img, tex, 0.15 + 0.7 * i / (n - 1), 0.5)
        frames.append(img.astype(np.uint8))
    f = _analyze(_write_video(tmp_path / "mobile.mp4", frames), 3.0)
    assert f.cx0 < 0.4 and f.cx1 > 0.6, f
    assert f.confidence > 0.3, f


@pytest.mark.ffmpeg
def test_sujet_fixe_a_droite(tmp_path):
    rng = np.random.default_rng(2)
    tex = _texture(rng)
    frames = []
    for _ in range(int(2.0 * FPS)):
        img = _background(rng)
        _paste(img, tex, 0.75, 0.5)
        frames.append(img.astype(np.uint8))
    f = _analyze(_write_video(tmp_path / "droite.mp4", frames), 2.0)
    assert abs(f.cx0 - 0.75) < 0.07 and f.cx0 == f.cx1, f
    assert "droite" in f.reason


@pytest.mark.ffmpeg
def test_fond_uniforme_centre(tmp_path):
    rng = np.random.default_rng(3)
    frames = [_background(rng).astype(np.uint8) for _ in range(int(2.0 * FPS))]
    f = _analyze(_write_video(tmp_path / "uniforme.mp4", frames), 2.0)
    assert f.cx0 == f.cx1 == 0.5, f


@pytest.mark.ffmpeg
def test_panoramique_global_pas_de_poursuite(tmp_path):
    """Tout bouge pareil (drone qui balaie un paysage) : pas de suivi aberrant."""
    rng = np.random.default_rng(4)
    big = cv_blur(rng.uniform(0, 255, (H, W * 3, 3)).astype(np.float32))
    n = int(2.0 * FPS)
    frames = [big[:, 8 * i: 8 * i + W].astype(np.uint8) for i in range(n)]
    f = _analyze(_write_video(tmp_path / "pano.mp4", frames), 2.0)
    assert abs((f.cx0 + f.cx1) / 2 - 0.5) < 0.2, f
    assert abs(f.cx1 - f.cx0) <= 0.12 * 2.0 + 1e-6, f


def cv_blur(img: np.ndarray) -> np.ndarray:
    import cv2

    out = cv2.GaussianBlur(img, (0, 0), 3)
    lo, hi = out.min(), out.max()
    return (out - lo) / (hi - lo) * 255


@pytest.mark.ffmpeg
def test_crop_filter_s_execute(tmp_path):
    """Le filtre produit doit tourner dans un vrai filter_complex FFmpeg."""
    from rushcut.ffmpeg import ffmpeg_bin, probe

    rng = np.random.default_rng(5)
    tex = _texture(rng)
    n = int(2.0 * FPS)
    frames = []
    for i in range(n):
        img = _background(rng)
        _paste(img, tex, 0.2 + 0.6 * i / (n - 1), 0.5)
        frames.append(img.astype(np.uint8))
    src = _write_video(tmp_path / "src.mp4", frames)
    framing = Framing(0.2, 0.8, 0.5, 0.5, 1.0, "test")  # panoramique franc
    crop = crop_filter(framing, W, H, NINE_SIXTEEN, 1.5)
    out = tmp_path / "out.mp4"
    graph = (
        f"[0:v]trim=start=0.25:end=1.75,setpts=PTS-STARTPTS,{crop},"
        f"scale=180:320,setsar=1,format=yuv420p[v]"
    )
    res = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
         "-filter_complex", graph, "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", str(out)],
        capture_output=True, text=True, errors="replace",
    )
    assert res.returncode == 0, res.stderr
    st = [s for s in probe(out)["streams"] if s["codec_type"] == "video"][0]
    assert (st["width"], st["height"]) == (180, 320)
