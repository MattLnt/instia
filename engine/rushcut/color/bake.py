"""Cuisson d'une LUT 3D par plan : entree → correction → look, en un seul fichier.

FFmpeg applique une LUT 3D en une passe (`lut3d=file=...:interp=tetrahedral`),
quel que soit le nombre d'operations qu'elle resume. Composer toute la chaine
couleur d'un plan dans une seule LUT, c'est donc un rendu aussi rapide qu'un
simple LUT constructeur, et une seule interpolation (une seule source d'erreur)
au lieu d'une par etape.

Le fichier est nomme par l'empreinte de tous ses parametres (y compris le
contenu des LUT utilisees) : deux plans aux reglages identiques partagent le
meme fichier, et une LUT deja cuite n'est jamais recalculee.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

import numpy as np

from .balance import Balance, render_clip
from .cube import identity_table, write_cube
from .inputs import build_input
from .look import Look

# A incrementer des que le calcul change : invalide toutes les LUT en cache.
BAKE_VERSION = "rushcut-color-1"


def _file_digest(path: str | os.PathLike | None) -> str | None:
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return f"absent:{p.name}"
    st = p.stat()
    return f"{p.name}:{st.st_size}:{int(st.st_mtime)}"


def clip_transform(
    *, profile: str, camera_model: str | None = None,
    luts_dir: str | os.PathLike | None = None,
    look: Look | None = None, balance: Balance | None = None,
) -> Callable[[np.ndarray], np.ndarray]:
    """La chaine complete d'un plan, en numpy : code du fichier → image finale."""
    it = build_input(profile, camera_model, luts_dir)

    def run(code: np.ndarray) -> np.ndarray:
        out = render_clip(it, np.asarray(code, dtype=np.float64), balance)
        if look is not None and not look.is_neutral:
            out = look.apply(out)
        return np.clip(out, 0.0, 1.0)

    run.input = it  # type: ignore[attr-defined]
    return run


def bake_clip_lut(
    cache_dir: str | os.PathLike, *, profile: str, camera_model: str | None = None,
    luts_dir: str | os.PathLike | None = None, look: Look | None = None,
    balance: Balance | None = None, size: int = 33,
) -> Path:
    """Ecrit (ou retrouve) la LUT .cube d'un plan. Retourne son chemin.

    Taille 33 par defaut (l'erreur d'interpolation reste sous 1/255 sur une
    chaine DJI + look raisonnable) ; 65 pour un look tres pentu.
    """
    it = build_input(profile, camera_model, luts_dir)
    key = {
        "v": BAKE_VERSION,
        "profile": profile,
        "input": it.description,
        "input_lut": _file_digest(it.lut_path),
        "balance": (balance or Balance()).to_dict(),
        "look": (look or Look()).to_dict(),
        "look_lut": _file_digest(look.lut) if look and look.lut else None,
        "size": int(size),
    }
    digest = hashlib.blake2b(
        json.dumps(key, sort_keys=True, ensure_ascii=True).encode(), digest_size=10
    ).hexdigest()
    out = Path(cache_dir) / f"clip-{profile}-{digest}.cube"
    if out.is_file():
        return out

    f = clip_transform(profile=profile, camera_model=camera_model, luts_dir=luts_dir,
                       look=look, balance=balance)
    grid = identity_table(int(size))
    table = f(grid.reshape(-1, 3)).reshape(grid.shape)
    comments = [
        "LUT de plan generee par RushCut (rushcut.color.bake_clip_lut).",
        f"Entree : {it.description}",
        f"Correction : {json.dumps(key['balance'])}",
        f"Empreinte : {digest} ({BAKE_VERSION})",
    ]
    return write_cube(out, table, title=f"RushCut {profile} {digest}", comments=comments)
