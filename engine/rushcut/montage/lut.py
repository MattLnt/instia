"""Conversion d'un profil log vers Rec.709 — facade vers `rushcut.color`.

Toute la science couleur vit desormais dans `rushcut.color` (courbe D-Log
officielle, LUT constructeur DJI, rendu filmique, looks, LUT par plan). Ce
module garde l'interface historique du rendu :

  1. **Votre LUT.** Un `.cube` pose dans `<projet>/.rushcut/luts/` gagne
     toujours, il est utilise tel quel.
  2. **Sinon, une LUT D-Log → Rec.709 generee** par `rushcut.color` : la LUT
     officielle DJI du Pocket 4 si elle est installee (engine/luts/dji), a
     defaut la formule du whitepaper DJI et un rendu filmique cale sur elle.

Les anciennes constantes D-Log de ce fichier etaient fausses ; la LUT generee
change donc de nom (`rushcut-dlog-rec709-v2.cube`) pour que les projets
existants ne reutilisent pas l'ancienne.

Pour un etalonnage par plan (profil detecte, correction, look), utiliser
`rushcut.color.bake_clip_lut`.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..color import transfer as _tf
from ..color.bake import clip_transform
from ..color.cube import identity_table, write_cube
from ..color.look import Look

LUT_SIZE = 33  # taille classique d'un .cube ; 33³ = 35 937 entrees

GENERATED_NAME = "rushcut-dlog-rec709-v2.cube"
# Noms de LUT generees par RushCut, a ne jamais prendre pour une LUT utilisateur.
_GENERATED = {"rushcut-log-rec709.cube", GENERATED_NAME}
_DEFAULT_CAMERA = "DJI OsmoPocket4"


def _log_to_scene_linear(x: np.ndarray) -> np.ndarray:
    """Code D-Log → lumiere de la scene (formule officielle DJI)."""
    return _tf.dlog_decode(np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0))


def _log_to_linear(x: np.ndarray) -> np.ndarray:
    """Alias conserve pour la lisibilite des tests."""
    return _log_to_scene_linear(x)


def _tone_map(lin: np.ndarray) -> np.ndarray:
    """Lumiere de scene → lumiere affichee (rendu filmique de rushcut.color)."""
    return _tf.filmic_curve(lin)


def _oetf(x: np.ndarray) -> np.ndarray:
    """Lumiere → code Rec.709 (OETF BT.709)."""
    return np.clip(_tf.bt709_oetf(x), 0.0, 1.0)


def _tone_curve(x: np.ndarray) -> np.ndarray:
    """Lumiere de scene → code ecran."""
    return _oetf(_tone_map(x))


def _saturate(rgb: np.ndarray, amount: float) -> np.ndarray:
    """Ressature autour de la luminance Rec.709."""
    luma = _tf.luma709(rgb)[..., None]
    return np.clip(luma + (rgb - luma) * amount, 0.0, 1.0)


def build_cube(path: Path, *, saturation: float = 1.0, camera_model: str = _DEFAULT_CAMERA) -> Path:
    """Genere un .cube de conversion D-Log → Rec.709.

    `saturation` est un supplement creatif applique apres la conversion
    (1.0 = rendu constructeur). Il valait 1.28 par defaut quand la conversion
    ignorait le gamut D-Gamut ; ce n'est plus necessaire.
    """
    look = Look(saturation=float(saturation)) if saturation != 1.0 else None
    f = clip_transform(profile="dlog", camera_model=camera_model, look=look)
    grid = identity_table(LUT_SIZE)
    table = f(grid.reshape(-1, 3)).reshape(grid.shape)
    return write_cube(
        path, table,
        comments=[
            "Conversion D-Log vers Rec.709 generee par RushCut.",
            f"Entree : {f.input.description}",  # type: ignore[attr-defined]
        ],
    )


def resolve(lut_dir: Path) -> tuple[Path, bool]:
    """Retourne (chemin du LUT, est_fourni_par_l_utilisateur).

    Un `.cube` depose par l'utilisateur gagne toujours ; sinon on genere le
    notre, une seule fois.
    """
    lut_dir.mkdir(parents=True, exist_ok=True)
    user = sorted(p for p in lut_dir.glob("*.cube") if p.name not in _GENERATED)
    if user:
        return user[0], True

    generated = lut_dir / GENERATED_NAME
    if not generated.is_file():
        build_cube(generated)
    return generated, False
