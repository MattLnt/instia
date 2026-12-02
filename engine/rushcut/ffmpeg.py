"""Localisation et pilotage de FFmpeg / FFprobe.

Toute la chaine image passe par ici. Deux principes :

  * On ne decode jamais deux fois le meme fichier pour deux mesures
    differentes : l'analyse lit un flux unique en basse resolution et en
    deduit coupes, nettete, stabilite et exposition d'un seul passage.
  * Les binaires sont resolus une fois, avec un message d'erreur explicite
    si FFmpeg manque, plutot qu'un echec obscur a mi-parcours.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterator

import numpy as np

# Emplacements Windows courants, testes si FFmpeg n'est pas dans le PATH.
_WINDOWS_HINTS = (
    r"C:\ffmpeg\bin",
    r"C:\Program Files\ffmpeg\bin",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links"),
    os.path.expandvars(r"%USERPROFILE%\scoop\shims"),
    r"C:\ProgramData\chocolatey\bin",
)


class FfmpegMissing(RuntimeError):
    """FFmpeg est introuvable : on le dit clairement, avec la marche a suivre."""

    def __init__(self, tool: str) -> None:
        super().__init__(
            f"{tool} est introuvable.\n"
            f"Installe-le puis relance :\n"
            f"    winget install Gyan.FFmpeg\n"
            f"ou renseigne la variable d'environnement RUSHCUT_FFMPEG "
            f"avec le chemin du dossier bin."
        )


def _winget_candidates(tool: str) -> list[Path]:
    """Les paquets WinGet installent dans un dossier versionne, pas dans le PATH
    de la session en cours : on le retrouve par glob plutot que d'exiger un
    redemarrage du terminal."""
    base = Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages"))
    if not base.is_dir():
        return []
    return sorted(base.glob(f"*FFmpeg*/*/bin/{tool}.exe"), reverse=True)


def _find(tool: str) -> str:
    override = os.environ.get("RUSHCUT_FFMPEG")
    candidates: list[Path] = []
    if override:
        candidates += [Path(override) / f"{tool}.exe", Path(override) / tool]
        for c in candidates:
            if c.is_file():
                return str(c)
    found = shutil.which(tool)
    if found:
        return found
    candidates = [Path(h) / f"{tool}.exe" for h in _WINDOWS_HINTS]
    candidates += _winget_candidates(tool)
    for c in candidates:
        if c.is_file():
            return str(c)
    raise FfmpegMissing(tool)


@lru_cache(maxsize=None)
def ffmpeg_bin() -> str:
    return _find("ffmpeg")


@lru_cache(maxsize=None)
def ffprobe_bin() -> str:
    return _find("ffprobe")


@lru_cache(maxsize=None)
def encoders() -> frozenset[str]:
    """Encodeurs disponibles, pour choisir NVENC quand il est la."""
    out = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        errors="replace",
    ).stdout
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith(("V", "A", "S")):
            names.add(parts[1])
    return frozenset(names)


@lru_cache(maxsize=None)
def can_encode(name: str) -> bool:
    """Verifie qu'un encodeur fonctionne vraiment, en encodant une image.

    `ffmpeg -encoders` liste ce qui est compile dans le binaire, pas ce qui
    marche sur la machine. Un FFmpeg recent annonce ainsi h264_nvenc alors que
    le pilote NVIDIA installe est trop ancien pour l'API nvenc attendue, et
    l'echec n'apparait qu'au premier encodage reel. On paie ici une seconde,
    une fois, plutot que de decouvrir la panne au 400e fichier.
    """
    if name not in encoders():
        return False
    if name == "libx264":
        return True
    res = subprocess.run(
        [
            ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=black:size=256x256:rate=25:duration=0.2",
            "-c:v", name, "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        errors="replace",
    )
    return res.returncode == 0


def encoder_diagnostic() -> str:
    """Phrase affichable expliquant l'encodeur retenu, et pourquoi."""
    chosen, _ = pick_video_encoder("auto")
    if chosen != "libx264":
        return f"{chosen} (GPU)"
    if "h264_nvenc" in encoders() and not can_encode("h264_nvenc"):
        return (
            "libx264 (CPU) — NVENC présent mais refusé par le pilote NVIDIA, "
            "mettez-le à jour pour accélérer les exports"
        )
    return "libx264 (CPU)"


def pick_video_encoder(preference: str = "auto") -> tuple[str, list[str]]:
    """Retourne (encodeur, options) pour les proxys et les extraits.

    NVENC si disponible *et fonctionnel* : sur une RTX, un proxy 720p se genere
    plusieurs fois plus vite qu'en x264 et laisse le CPU libre pour l'analyse.
    """
    if preference != "auto" and can_encode(preference):
        chosen = preference
    elif can_encode("h264_nvenc"):
        chosen = "h264_nvenc"
    elif can_encode("h264_qsv"):
        chosen = "h264_qsv"
    else:
        chosen = "libx264"

    if chosen == "h264_nvenc":
        return chosen, ["-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "25"]
    if chosen == "h264_qsv":
        return chosen, ["-global_quality", "25"]
    return chosen, ["-preset", "veryfast", "-crf", "23"]


# ---------------------------------------------------------------------------
# ffprobe


def probe(path: Path) -> dict:
    """Metadonnees completes d'un fichier, telles que ffprobe les voit."""
    cmd = [
        ffprobe_bin(),
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    # Une lecture peut échouer ponctuellement (fichier encore ouvert par une
    # copie, disque qui se réveille) : on réessaie avant de déclarer le rush
    # illisible.
    for attempt in range(3):
        res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
        time.sleep(0.5 * (attempt + 1))
    detail = res.stderr.strip() or f"code {res.returncode}"
    raise RuntimeError(f"ffprobe a echoue sur {path.name} : {detail}")


# ---------------------------------------------------------------------------
# Lecture des images d'analyse


@dataclass
class FrameStream:
    """Un flux d'images decodees pour l'analyse."""

    width: int
    height: int
    fps: float
    frames: Iterator[np.ndarray]


def read_frames(
    path: Path,
    *,
    fps: float,
    width: int,
    height: int,
    hwaccel: str | None = None,
    start_s: float | None = None,
    duration_s: float | None = None,
) -> FrameStream:
    """Decode `path` en images RGB de taille fixe, a `fps` images par seconde.

    La taille est forcee (sans respecter le ratio) : les mesures de nettete,
    de stabilite et d'exposition n'en souffrent pas, et travailler sur un
    buffer de taille connue evite toute desynchronisation du flux brut.
    """
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin"]
    if hwaccel:
        cmd += ["-hwaccel", hwaccel]
    if start_s is not None:
        cmd += ["-ss", f"{start_s:.3f}"]
    cmd += ["-i", str(path)]
    if duration_s is not None:
        cmd += ["-t", f"{duration_s:.3f}"]
    cmd += [
        "-an", "-sn", "-dn",
        "-vf", f"fps={fps},scale={width}:{height}:flags=bilinear",
        "-pix_fmt", "rgb24",
        "-f", "rawvideo",
        "pipe:1",
    ]

    frame_bytes = width * height * 3

    def gen() -> Iterator[np.ndarray]:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=frame_bytes * 4,
        )
        assert proc.stdout is not None
        try:
            while True:
                buf = proc.stdout.read(frame_bytes)
                if len(buf) < frame_bytes:
                    break
                yield np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 3)
        finally:
            if proc.stdout:
                proc.stdout.close()
            err = b""
            if proc.stderr:
                err = proc.stderr.read()
                proc.stderr.close()
            code = proc.wait()
            # Un code non nul avec des images deja lues arrive sur les fichiers
            # legerement tronques : ce n'est pas une raison de perdre l'analyse.
            if code not in (0, None) and not err:
                return

    return FrameStream(width=width, height=height, fps=fps, frames=gen())


def extract_thumbnail(
    path: Path, out: Path, *, at_s: float, height: int = 360
) -> bool:
    """Ecrit une vignette JPEG a l'instant `at_s`. Retourne False si echec."""
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{max(at_s, 0):.3f}",
        "-i", str(path),
        "-frames:v", "1",
        "-vf", f"scale=-2:{height}",
        "-q:v", "3",
        str(out),
    ]
    res = subprocess.run(cmd, capture_output=True)
    return res.returncode == 0 and out.is_file()


def cut_segment(
    path: Path,
    out: Path,
    *,
    start_s: float,
    end_s: float,
    precise: bool = False,
    height: int | None = None,
) -> bool:
    """Extrait un segment dans son propre fichier.

    Par defaut en copie de flux : instantane et sans perte, mais la coupe se
    cale sur l'image cle la plus proche, donc le debut peut glisser d'une
    seconde. C'est sans importance pour juger un tri a l'oeil.

    `precise=True` reencode pour une coupe exacte a l'image, en NVENC haute
    qualite — a utiliser quand on veut verifier le cadrage precis d'une entree.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    duration = max(end_s - start_s, 0.04)

    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    if precise:
        # Seek apres l'entree : plus lent, mais exact a l'image.
        cmd += ["-i", str(path), "-ss", f"{start_s:.3f}", "-t", f"{duration:.3f}"]
        enc, opts = pick_video_encoder("auto")
        if enc == "h264_nvenc":
            opts = ["-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", "19"]
        elif enc == "libx264":
            opts = ["-preset", "slow", "-crf", "17"]
        vf = f"scale=-2:{height}" if height else None
        if vf:
            cmd += ["-vf", vf]
        cmd += ["-c:v", enc, *opts, "-c:a", "aac", "-b:a", "160k"]
    else:
        cmd += [
            "-ss", f"{start_s:.3f}", "-i", str(path), "-t", f"{duration:.3f}",
            "-c", "copy", "-avoid_negative_ts", "make_zero",
        ]
    cmd += ["-movflags", "+faststart", str(out)]

    res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    return res.returncode == 0 and out.is_file() and out.stat().st_size > 0


def make_proxy(
    path: Path,
    out: Path,
    *,
    height: int = 720,
    encoder: str = "auto",
    crf: int = 23,
) -> bool:
    """Genere un proxy pour la lecture fluide dans l'interface.

    Le proxy sert uniquement a la revue : l'export final repart toujours du
    fichier source, donc sa compression n'affecte pas la qualite livree.
    """
    out.parent.mkdir(parents=True, exist_ok=True)

    def build(enc: str, opts: list[str]) -> list[str]:
        return [
            ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(path),
            "-vf", f"scale=-2:{height}",
            "-c:v", enc, *opts,
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "128k",
            str(out),
        ]

    enc, opts = pick_video_encoder(encoder)
    if enc == "libx264":
        opts = ["-preset", "veryfast", "-crf", str(crf)]

    res = subprocess.run(build(enc, opts), capture_output=True, text=True, errors="replace")
    if res.returncode != 0 and enc != "libx264":
        # Un encodeur GPU peut refuser un flux particulier (10 bits, resolution
        # exotique) meme quand il fonctionne par ailleurs : on retombe sur x264
        # plutot que de laisser le rush sans proxy.
        res = subprocess.run(
            build("libx264", ["-preset", "veryfast", "-crf", str(crf)]),
            capture_output=True, text=True, errors="replace",
        )
    return res.returncode == 0 and out.is_file()
