"""Transformation d'entree : ce que contient le fichier → Rec.709 affichable.

Chaque profil est decrit en deux temps :

  * `scene(code)`  : du code du fichier vers une lumiere de scene (ou, pour les
    profils log rendus par LUT DJI, la lumiere « D-Log » equivalente) ;
  * `render(lin)`  : de cette lumiere vers le signal Rec.709 affiche.

La separation n'est pas decorative : c'est entre les deux que s'applique la
correction de plan (exposition, balance des blancs). Corriger avant le rendu,
dans la lumiere, plutot qu'apres sur l'image deja tonemappee, c'est ce qui
permet de baisser l'exposition d'un ciel sans le rendre gris — l'information
est encore la, dans le log.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import transfer as tf
from .cube import Cube, apply_cube, read_cube
from .official import find_official_lut

PROFILES: tuple[str, ...] = ("rec709", "dlog", "dlog_m", "hlg", "pq")

_DGAMUT_TO_709 = tf.gamut_matrix("dgamut", "bt709")
_BT2020_TO_709 = tf.gamut_matrix("bt2020", "bt709")


@lru_cache(maxsize=16)
def _load_cube(path: str, mtime: float) -> Cube:
    return read_cube(path)


def load_cube_cached(path: str | os.PathLike) -> Cube:
    """Lecture memorisee : une LUT DJI fait 1,4 Mo de texte, on ne la reparse pas
    pour chaque plan."""
    p = Path(path)
    return _load_cube(str(p.resolve()), p.stat().st_mtime)


def desaturate_negatives(lin: np.ndarray) -> np.ndarray:
    """Ramene les couleurs hors gamut (canal negatif apres changement de
    primaires) vers leur luminance, juste assez pour annuler le negatif.

    Un simple max(0, x) ferait tourner la teinte des couleurs tres saturees
    (un bleu neon BT.2020 virerait au violet).
    """
    y = np.maximum(tf.luma709(lin), 0.0)[..., None]
    d = lin - y
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(d < -1e-12, -y / d, np.inf)
    t = np.clip(np.min(t, axis=-1, keepdims=True), 0.0, 1.0)
    return y + d * t


@dataclass
class InputTransform:
    """Transformation d'entree d'un profil donne, decomposee en deux etapes."""

    profile: str
    description: str
    lut_path: Path | None = None
    # Seuils (en code) au-dela desquels un pixel est considere comme ecrete par
    # le capteur : la balance des blancs ne doit pas le teinter (un ciel brule
    # doit rester blanc, pas devenir bleu ou orange).
    clip_lo: float = 0.90
    clip_hi: float = 0.98
    _cube: Cube | None = field(default=None, repr=False)

    # -- etape 1 -------------------------------------------------------------
    def scene(self, code: np.ndarray) -> np.ndarray:
        code = np.asarray(code, dtype=np.float64)
        p = self.profile
        if p in ("dlog", "dlog_m"):
            lin = tf.dlog_decode(code)
            if self._cube is None:
                # Formule : on passe tout de suite en primaires Rec.709.
                lin = desaturate_negatives(tf.apply_matrix(lin, _DGAMUT_TO_709))
            return lin
        if p == "hlg":
            lin = tf.hlg_inverse_oetf(code) / tf.HLG_REF_WHITE
            return desaturate_negatives(tf.apply_matrix(lin, _BT2020_TO_709))
        if p == "pq":
            lin = tf.pq_eotf(code) / tf.PQ_REF_WHITE_NITS
            return desaturate_negatives(tf.apply_matrix(lin, _BT2020_TO_709))
        return tf.display_to_linear(code)

    # -- etape 2 -------------------------------------------------------------
    def render(self, lin: np.ndarray, *, roll_off: bool = False) -> np.ndarray:
        lin = np.asarray(lin, dtype=np.float64)
        p = self.profile
        if p in ("dlog", "dlog_m"):
            if self._cube is not None:
                # La LUT DJI attend du code D-Log : on reencode et on la laisse
                # faire tout le rendu (gamut, contraste, couleur maison).
                return apply_cube(self._cube, tf.dlog_encode(lin))
            return tf.bt709_oetf(tf.tone_map_rgb(lin))
        if p in ("hlg", "pq"):
            # Le blanc du rendu est place a la crete reelle du signal : ~3,8x
            # le blanc de reference en HLG, ~5x en PQ telephone (1000 cd/m²).
            # Garder la marge de +6,8 IL d'un log gaspillerait la dynamique
            # et rendrait des blancs ternes.
            return tf.bt709_oetf(tf.tone_map_rgb(lin, hdr_max=4.2 if p == "hlg" else 6.0))
        # Rec.709 : identite exacte tant qu'on ne pousse rien au-dessus de 1.
        if roll_off:
            lin = tf.soft_ceiling(lin, knee=0.8, ceiling=1.0)
        return tf.linear_to_display(np.clip(lin, 0.0, None))

    def __call__(self, code: np.ndarray) -> np.ndarray:
        return self.render(self.scene(code))


def build_input(
    profile: str, camera_model: str | None = None, luts_dir: str | os.PathLike | None = None
) -> InputTransform:
    """Construit la transformation d'entree d'un profil (voir input_transform)."""
    if profile not in PROFILES:
        raise ValueError(f"profil inconnu : {profile} (attendu : {', '.join(PROFILES)})")
    if profile in ("dlog", "dlog_m"):
        # Saturation capteur mesuree sur Pocket 4 en D-Log : code 0.843
        # (215/255). Pour le D-Log M des drones, DJI ne publie rien : on
        # prend une fenetre plus haute, prudente.
        lo, hi = (0.74, 0.82) if profile == "dlog" else (0.82, 0.90)
        path, why = find_official_lut(profile, camera_model, luts_dir)
        if path is not None:
            return InputTransform(profile, why, path, clip_lo=lo, clip_hi=hi,
                                  _cube=load_cube_cached(path))
        return InputTransform(
            profile,
            why if profile == "dlog" else f"{why} — approximation par la formule D-Log",
            clip_lo=lo, clip_hi=hi,
        )
    if profile == "hlg":
        return InputTransform(profile, "HLG BT.2100 → Rec.709, rendu filmique",
                              clip_lo=0.88, clip_hi=0.97)
    if profile == "pq":
        return InputTransform(profile, "PQ ST 2084 → Rec.709, rendu filmique",
                              clip_lo=0.70, clip_hi=0.80)
    return InputTransform("rec709", "Rec.709 : identite")


def input_transform(
    profile: str, camera_model: str | None = None, luts_dir: str | os.PathLike | None = None
) -> Callable[[np.ndarray], np.ndarray]:
    """RGB encode 0..1 (plein range, tel que produit par FFmpeg) → Rec.709 affiche 0..1.

    * `dlog` / `dlog_m` : LUT officielle DJI du modele si elle est trouvee ;
      D-Log M de modele inconnu → LUT Mini 4 Pro ; D-Log inconnu → formule
      du whitepaper, D-Gamut → Rec.709, rendu filmique doux.
    * `hlg` / `pq` : decodage HDR, BT.2020 → BT.709, rendu filmique, OETF BT.709.
    * `rec709` : identite.
    """
    return build_input(profile, camera_model, luts_dir)
