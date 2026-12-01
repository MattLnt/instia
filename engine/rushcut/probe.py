"""Interpretation des metadonnees d'un rush.

ffprobe donne des faits bruts ; ce module en tire ce dont le tri a besoin :
quelle camera, quel jour de tournage, est-ce un plan 50p destine au ralenti,
l'image est-elle en 8 ou 10 bits, et quel profil colorimetrique.

Sur le profil : DJI n'inscrit pas "D-Log" dans le fichier. On pose ici ce que
les metadonnees permettent d'affirmer, et l'analyse d'image (voir analyze.py)
confirme ensuite un profil log par la forme de l'histogramme.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .ffmpeg import probe as ffprobe_run

# DJI_20251015_1840.MP4, DJI_0123.MOV, DJI_20251015184012_0001_D.MP4
_DJI_DATETIME = re.compile(r"(?P<y>20\d{2})(?P<m>\d{2})(?P<d>\d{2})[_-]?(?P<H>\d{2})(?P<M>\d{2})(?P<S>\d{2})?")

# Profils 10 bits connus.
_TEN_BIT_PIX_FMTS = {
    "yuv420p10le", "yuv422p10le", "yuv444p10le", "p010le", "p210le",
}

_DRONE_MODEL_HINTS = ("mini", "mavic", "air", "avata", "neo", "fpv", "inspire")
_HANDHELD_MODEL_HINTS = ("pocket", "osmo", "action", "om ")


@dataclass
class RushMeta:
    """Tout ce que l'on sait d'un rush avant d'avoir regarde ses images."""

    duration_s: float
    width: int
    height: int
    fps: float
    codec: str
    pix_fmt: str
    bit_depth: int
    color_profile: str
    rotation: int
    has_audio: bool
    camera: str
    shot_at: str | None
    is_slowmo: bool
    raw: dict[str, Any]


def _fraction(value: str | None) -> float:
    """Convertit "50/1" ou "30000/1001" en nombre d'images par seconde."""
    if not value:
        return 0.0
    if "/" in value:
        num, _, den = value.partition("/")
        try:
            d = float(den)
            return float(num) / d if d else 0.0
        except ValueError:
            return 0.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def _rotation(stream: dict[str, Any]) -> int:
    """Rotation a appliquer, qu'elle vienne du tag ou de la matrice d'affichage."""
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"])) % 360
        except ValueError:
            pass
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return int(round(-float(sd["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    return 0


def _bit_depth(stream: dict[str, Any]) -> int:
    if stream.get("bits_per_raw_sample"):
        try:
            return int(stream["bits_per_raw_sample"])
        except ValueError:
            pass
    return 10 if stream.get("pix_fmt") in _TEN_BIT_PIX_FMTS else 8


def _color_profile(stream: dict[str, Any]) -> str:
    """Profil deductible des seules metadonnees.

    Retourne "hlg", "pq", "rec709" ou "inconnu". Un eventuel "log" est pose
    plus tard par l'analyse d'image, qui seule peut le voir.
    """
    transfer = (stream.get("color_transfer") or "").lower()
    if transfer in ("arib-std-b67", "arib_std_b67"):
        return "hlg"
    if transfer in ("smpte2084", "smpte-2084"):
        return "pq"
    if transfer in ("bt709", "bt470bg", "smpte170m", "iec61966-2-1"):
        return "rec709"
    return "inconnu"


def _camera(fmt_tags: dict[str, Any], stream_tags: dict[str, Any], filename: str) -> str:
    """Classe la source en DRONE / OSMO / AUTRE.

    Le tri en a besoin pour equilibrer le montage (ne pas enchainer deux plans
    drone) et pour les seuils de stabilite, un drone etant par nature plus
    stable qu'une camera tenue a la main.
    """
    blob = " ".join(
        str(v).lower()
        for d in (fmt_tags, stream_tags)
        for k, v in d.items()
        if k.lower() in ("model", "make", "com.dji.model", "encoder", "handler_name",
                         "comment", "description")
    )
    if any(h in blob for h in _DRONE_MODEL_HINTS):
        return "DRONE"
    if any(h in blob for h in _HANDHELD_MODEL_HINTS):
        return "OSMO"
    # Pas de repli sur le nom de fichier : le suffixe _D de DJI_<date>_<n>_D.MP4
    # n'est pas propre aux drones, l'Osmo Pocket 4 l'utilise aussi. Mieux vaut
    # repondre AUTRE que classer a tort.
    return "AUTRE"


def _shot_at(fmt_tags: dict[str, Any], filename: str, mtime: float) -> str | None:
    """Date et heure de tournage, en heure locale de tournage.

    Le nom de fichier DJI est prefere a `creation_time` : il porte l'heure
    locale, celle qui correspond au decoupage en journees de voyage, alors que
    `creation_time` est en UTC et fait basculer les plans du soir au jour suivant.
    """
    m = _DJI_DATETIME.search(filename)
    if m:
        g = m.groupdict()
        try:
            return datetime(
                int(g["y"]), int(g["m"]), int(g["d"]),
                int(g["H"]), int(g["M"]), int(g["S"] or 0),
            ).isoformat(timespec="seconds")
        except ValueError:
            pass
    raw = fmt_tags.get("creation_time")
    if raw:
        try:
            return (
                datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                .astimezone()
                .replace(tzinfo=None)
                .isoformat(timespec="seconds")
            )
        except ValueError:
            pass
    if mtime:
        return datetime.fromtimestamp(mtime).isoformat(timespec="seconds")
    return None


def read_meta(path: Path, *, slowmo_fps_threshold: float = 45.0) -> RushMeta:
    raw = ffprobe_run(path)
    streams = raw.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise RuntimeError(f"{path.name} ne contient aucune piste video")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    fmt = raw.get("format") or {}
    fmt_tags = fmt.get("tags") or {}
    stream_tags = video.get("tags") or {}

    duration = float(fmt.get("duration") or video.get("duration") or 0.0)
    fps = _fraction(video.get("avg_frame_rate")) or _fraction(video.get("r_frame_rate"))
    rotation = _rotation(video)
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if rotation in (90, 270):
        width, height = height, width

    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0

    return RushMeta(
        duration_s=duration,
        width=width,
        height=height,
        fps=round(fps, 3),
        codec=str(video.get("codec_name") or ""),
        pix_fmt=str(video.get("pix_fmt") or ""),
        bit_depth=_bit_depth(video),
        color_profile=_color_profile(video),
        rotation=rotation,
        has_audio=audio is not None,
        camera=_camera(fmt_tags, stream_tags, path.name),
        shot_at=_shot_at(fmt_tags, path.name, mtime),
        is_slowmo=fps >= slowmo_fps_threshold,
        raw=raw,
    )


def content_key(path: Path) -> str:
    """Identifiant stable d'un fichier, independant de son chemin.

    Taille + date + empreinte des premiers et derniers 256 Kio : deplacer ou
    renommer un dossier ne declenche pas de reanalyse, alors qu'une reecriture
    du fichier, elle, est bien detectee. On ne lit jamais 4 Go pour un hash.
    """
    st = path.stat()
    h = hashlib.blake2b(digest_size=16)
    h.update(f"{st.st_size}:{int(st.st_mtime)}".encode())
    chunk = 256 * 1024
    with path.open("rb") as fh:
        h.update(fh.read(chunk))
        if st.st_size > chunk * 2:
            fh.seek(-chunk, 2)
            h.update(fh.read(chunk))
    return h.hexdigest()
