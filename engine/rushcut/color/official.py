"""LUT officielles DJI : ou les trouver, laquelle choisir, comment les recuperer.

DJI ne publie aucune formule pour le D-Log M, seulement des LUT. Et meme pour
le D-Log, dont la courbe est connue, la LUT constructeur contient en plus le
rendu couleur maison (matrice D-Gamut, courbe de contraste, saturation) que
l'on ne reproduirait qu'approximativement. Quand la LUT du modele est
disponible, c'est donc toujours elle qui sert de transformation d'entree.

Les fichiers ne sont pas versionnes (licence DJI) : `download_official_luts`
les retelecharge depuis le CDN public de DJI.
"""

from __future__ import annotations

import os
import urllib.request
from dataclasses import dataclass
from pathlib import Path

# engine/luts/dji, a cote du paquet. Surchargeable par RUSHCUT_LUTS.
DEFAULT_LUTS_DIR = Path(__file__).resolve().parents[2] / "luts" / "dji"

_CDN = "https://terra-1-g.djicdn.com/851d20f7b9f64838a34cd02351370894/"


@dataclass(frozen=True)
class OfficialLut:
    filename: str
    profile: str           # "dlog" ou "dlog_m"
    url_path: str
    hints: tuple[str, ...]  # fragments du modele de camera (minuscules, sans espaces)


OFFICIAL_LUTS: tuple[OfficialLut, ...] = (
    OfficialLut(
        "osmo-pocket-4_dlog_rec709.cube", "dlog",
        "HG214%20Lut/DJI%20OSMO%20Pocket%204%20D-Log%20to%20Rec.709%20V2.0.cube",
        ("osmopocket4", "pocket4"),
    ),
    OfficialLut(
        "osmo-pocket-4_dlog_rec709_vivid.cube", "dlog",
        "HG214%20Lut/DJI%20OSMO%20Pocket%204%20D-Log%20to%20Rec.709%20vivid%20V2.0.cube",
        (),  # variante « vivid » : jamais choisie automatiquement
    ),
    OfficialLut(
        "mini-4-pro_dlogm_rec709.cube", "dlog_m",
        "140%20lut/DJI%20Mini%204%20Pro%20D-Log%20M%20to%20Rec.709%20V1_.cube",
        ("mini4", "mini5"),
    ),
    OfficialLut(
        "air-3s_dlogm_rec709.cube", "dlog_m",
        "234_lut/DJI%20Air%203S%20%20D-Log%20M%20to%20Rec.709%20V1_.cube",
        ("air3s", "air3"),
    ),
    OfficialLut(
        "mavic-4-pro_dlogm_rec709.cube", "dlog_m",
        "WA341%20LUT/DJI%20Mavic%204%20Pro%20D-Log%20M%20to%20Rec.709%20V1.cube",
        ("mavic4",),
    ),
    OfficialLut(
        "mavic-4-pro_dlog_rec709.cube", "dlog",
        "WA341%20LUT/DJI%20Mavic%204%20Pro%20D-Log%20to%20Rec.709%20V1.cube",
        ("mavic4",),
    ),
)

# Meilleur substitut pour un D-Log M de modele inconnu : la LUT Mini 4 Pro est
# celle de la famille « Mavic 3 Pro D-Log M », partagee par la plupart des
# drones DJI recents.
FALLBACK_DLOG_M = "mini-4-pro_dlogm_rec709.cube"


def luts_dir(override: str | os.PathLike | None = None) -> Path:
    if override:
        return Path(override)
    env = os.environ.get("RUSHCUT_LUTS")
    return Path(env) if env else DEFAULT_LUTS_DIR


def _norm(model: str | None) -> str:
    return "".join(ch for ch in (model or "").lower() if ch.isalnum())


def find_official_lut(
    profile: str, camera_model: str | None, directory: str | os.PathLike | None = None
) -> tuple[Path | None, str]:
    """LUT officielle pour (profil, modele). Retourne (chemin ou None, explication).

    Correspondance par fragments du nom de modele, insensible a la casse et
    aux espaces : "DJI OsmoPocket4", "Osmo Pocket 4" et "OSMO POCKET4" donnent
    la meme LUT.
    """
    if profile not in ("dlog", "dlog_m"):
        return None, "pas de LUT constructeur pour ce profil"
    d = luts_dir(directory)
    model = _norm(camera_model)
    for lut in OFFICIAL_LUTS:
        if lut.profile == profile and any(h in model for h in lut.hints):
            p = d / lut.filename
            if p.is_file():
                return p, f"LUT officielle DJI {lut.filename}"
            return None, f"LUT {lut.filename} attendue mais absente de {d}"
    if profile == "dlog_m":
        p = d / FALLBACK_DLOG_M
        if p.is_file():
            return p, f"modele inconnu : LUT D-Log M de substitution {FALLBACK_DLOG_M}"
        return None, f"aucune LUT D-Log M dans {d}"
    return None, "D-Log de modele inconnu : formule du whitepaper DJI"


def download_official_luts(
    dest: str | os.PathLike | None = None, *, overwrite: bool = False, timeout: float = 30.0
) -> list[Path]:
    """Telecharge les LUT officielles DJI dans `dest`. Retourne les fichiers presents.

    Requete minimale : un User-Agent de navigateur generique, rien d'autre —
    aucune information sur l'utilisateur ne quitte la machine. Un fichier deja
    present n'est pas retelecharge (sauf overwrite). Le contenu est verifie
    (en-tete LUT_3D_SIZE) avant d'etre accepte : une page d'erreur HTML ne
    doit jamais se faire passer pour une LUT.
    """
    d = luts_dir(dest)
    d.mkdir(parents=True, exist_ok=True)
    got: list[Path] = []
    for lut in OFFICIAL_LUTS:
        target = d / lut.filename
        if target.is_file() and not overwrite:
            got.append(target)
            continue
        req = urllib.request.Request(_CDN + lut.url_path, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - URL fixe
                data = resp.read()
        except OSError:
            continue
        if b"LUT_3D_SIZE" not in data[:4096]:
            continue
        tmp = target.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        got.append(target)
    return got
