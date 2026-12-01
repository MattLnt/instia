"""Médias de test synthétiques : de faux rushs et une fausse musique.

Sert à vérifier tout le pipeline — tri, montage sur le beat, ralentis,
recadrage, étalonnage, rendu — sans dépendre de vrais rushs, ni les mettre
dans le dépôt. Tout est fabriqué par FFmpeg à partir de ses sources
internes (`lavfi`), en quelques secondes.

Chaque rush a une teinte et un mouvement propres, avec un « sujet » (un
disque clair) qui se déplace : de quoi donner prise au cadrage intelligent et
distinguer les plans sur la planche contact.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from .ffmpeg import ffmpeg_bin


@dataclass
class FakeRush:
    name: str
    hue: float          # rotation de teinte en degrés
    fps: float = 30.0
    duration_s: float = 6.0
    direction: int = 1  # sens de déplacement du sujet : 1 droite, -1 gauche
    speed: float = 0.25 # vitesse du sujet, en largeurs d'image par seconde
    flat: bool = False  # True : image plate façon log (noirs levés, peu saturée)
    # Source d'image FFmpeg : chaque rush a la sienne, sinon la détection de
    # doublons (empreinte perceptuelle) les prendrait à raison pour le même plan.
    source: str = "testsrc2"


def _source(rush: FakeRush, w: int, h: int) -> str:
    r, d = f"{rush.fps:g}", rush.duration_s
    if rush.source == "mandelbrot":
        return f"mandelbrot=size={w}x{h}:rate={r}:end_scale=0.2,trim=duration={d}"
    if rush.source == "mandelbrot2":
        return (f"mandelbrot=size={w}x{h}:rate={r}:start_x=-0.75:start_y=0.1:"
                f"start_scale=0.6:end_scale=0.05:inner=period,trim=duration={d},hflip")
    if rush.source == "life":
        return (f"life=size={w // 4}x{h // 4}:rate={r}:mold=10:ratio=0.4:death_color=#203040:"
                f"life_color=#e0a060,scale={w}:{h}:flags=neighbor,trim=duration={d}")
    if rush.source == "testsrc":
        return f"testsrc=size={w}x{h}:rate={r}:duration={d},eq=brightness=-0.12:contrast=0.85"
    if rush.source == "testsrc2-retourne":
        return f"testsrc2=size={w}x{h}:rate={r}:duration={d},vflip,eq=gamma=1.3"
    return f"testsrc2=size={w}x{h}:rate={r}:duration={d}"


DEFAULT_SET = (
    FakeRush("plage", hue=0, duration_s=7, direction=1, source="testsrc"),
    FakeRush("medina", hue=60, duration_s=6, direction=-1, speed=0.15, source="testsrc2"),
    FakeRush("desert", hue=130, duration_s=8, direction=1, speed=0.1, source="mandelbrot"),
    FakeRush("drone60", hue=200, fps=60, duration_s=6, direction=-1, speed=0.2,
             source="testsrc2-retourne"),
    FakeRush("ruelle", hue=280, duration_s=6, direction=1, speed=0.35, source="mandelbrot2"),
    FakeRush("coucher-log", hue=330, duration_s=7, direction=-1, speed=0.12, flat=True,
             source="life"),
)


def _run(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip()[-600:])


def make_rush(
    path: Path,
    rush: FakeRush,
    *,
    width: int = 1280,
    height: int = 720,
) -> Path:
    """Un faux rush 16:9 : mire colorée texturée + sujet mobile + son nul."""
    path.parent.mkdir(parents=True, exist_ok=True)
    d = rush.duration_s
    # Position du sujet : aller simple dans le sens demandé, borné à l'image.
    x0 = 0.15 if rush.direction > 0 else 0.75
    x_expr = f"W*({x0}+{rush.direction * rush.speed}*t)"
    look = (
        # Rendu « log » : contraste écrasé, noirs relevés, couleurs ternes.
        "eq=contrast=0.55:brightness=0.08:saturation=0.45"
        if rush.flat
        else "eq=contrast=1.05:saturation=1.1"
    )
    graph = (
        f"{_source(rush, width, height)},format=yuv420p,"
        f"hue=h={rush.hue}[bg];"
        f"color=c=0xF5E6C8:size={height // 4}x{height // 4}:rate={rush.fps:g}:duration={d},"
        f"format=yuva420p,geq=lum='lum(X,Y)':a='if(lt(hypot(X-W/2,Y-H/2),W/2),255,0)'[disc];"
        f"[bg][disc]overlay=x='{x_expr}-w/2':y='H*0.45-h/2':shortest=1,{look},"
        f"format=yuv420p"
    )
    _run([
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
        "-filter_complex", graph,
        "-f", "lavfi", "-t", f"{d}", "-i", "anullsrc=r=48000:cl=stereo",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-g", f"{int(rush.fps)}",
        "-c:a", "aac", "-shortest", str(path),
    ])
    return path


def make_music(path: Path, *, bpm: float = 120.0, duration_s: float = 40.0) -> Path:
    """Une « musique » de bips sur chaque temps, accent grave sur le premier
    temps de chaque mesure, avec un fond doux pour que l'audio ne soit pas
    du silence entre les bips."""
    path.parent.mkdir(parents=True, exist_ok=True)
    period = 60.0 / bpm
    bar = period * 4
    expr = (
        f"0.55*sin(2*PI*880*t)*exp(-28*mod(t,{period:.6f}))"
        f"+0.65*sin(2*PI*110*t)*exp(-14*mod(t,{bar:.6f}))"
        f"+0.05*sin(2*PI*220*t)"
    )
    _run([
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=44100:d={duration_s}",
        "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k", str(path),
    ])
    return path


def make_project(folder: Path, *, with_music: bool = True, bpm: float = 120.0) -> Path:
    """Un dossier de rushs factices complet, prêt pour `rushcut reel`."""
    folder.mkdir(parents=True, exist_ok=True)
    for r in DEFAULT_SET:
        target = folder / f"{r.name}.mp4"
        if not target.is_file():
            make_rush(target, r)
    if with_music:
        music = folder / "musique-test.mp3"
        if not music.is_file():
            make_music(music, bpm=bpm)
    return folder
