"""Conversion d'un profil log vers Rec.709.

Les rushs tournes en log sont volontairement plats : il faut les ramener vers
un rendu normal avant diffusion, sinon la video parait delavee.

Deux chemins, dans cet ordre de preference :

  1. **Votre LUT.** Posez un fichier `.cube` dans `<projet>/.rushcut/luts/` et
     il est utilise tel quel. C'est la bonne solution : le LUT officiel du
     fabricant est toujours plus juste qu'une approximation.
  2. **Un LUT genere ici.** A defaut, on fabrique une conversion analytique
     a partir de la courbe log. C'est une approximation honnete, pas le LUT
     constructeur : elle redonne du contraste et de la saturation sans
     pretendre reproduire exactement le rendu DJI.

Le LUT genere est ecrit sur disque une fois puis reutilise, parce que FFmpeg
veut un fichier et qu'on ne va pas le recalculer a chaque rendu.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

LUT_SIZE = 33  # taille classique d'un .cube ; 33³ = 35 937 entrees


# Constantes de la courbe D-Log publiee par DJI (encodage lumiere → code).
#   lin <= 0.0078 : code = 6.025 * lin + 0.0929
#   sinon         : code = log10(lin * 0.9892 + 0.0052) * 0.2556 + 0.4555
_DLOG_CUT_CODE = 6.025 * 0.0078 + 0.0929
_WHITE = 40.0  # lumiere correspondant au code 1.0, soit le blanc diffus


def _log_to_scene_linear(x: np.ndarray) -> np.ndarray:
    """Code D-Log → lumiere de la scene.

    Le resultat depasse largement 1 dans les hautes lumieres : c'est normal,
    une scene reelle a bien plus de dynamique qu'un ecran. C'est tout l'interet
    du log, et c'est ce qu'il ne faut surtout pas ecreter ici.
    """
    x = np.clip(x, 0.0, 1.0)
    return np.where(
        x <= _DLOG_CUT_CODE,
        (x - 0.0929) / 6.025,
        (np.power(10.0, (x - 0.4555) / 0.2556) - 0.0052) / 0.9892,
    )


def _tone_map(lin: np.ndarray) -> np.ndarray:
    """Compresse la dynamique de la scene vers celle d'un ecran.

    Reinhard etendu : lineaire dans les tons moyens, compression progressive
    vers le blanc. Un simple ecretage brulerait les ciels, qui sont ce qu'on
    perd en premier et qu'on ne recupere jamais.
    """
    lin = np.maximum(lin, 0.0)
    return np.clip(lin * (1.0 + lin / (_WHITE**2)) / (1.0 + lin), 0.0, 1.0)


def _oetf(x: np.ndarray) -> np.ndarray:
    """Lumiere → code Rec.709 (approximation par gamma 2.2)."""
    return np.clip(np.power(np.clip(x, 0.0, 1.0), 1.0 / 2.2), 0.0, 1.0)


def _log_to_linear(x: np.ndarray) -> np.ndarray:
    """Alias conserve pour la lisibilite des tests."""
    return _log_to_scene_linear(x)


def _tone_curve(x: np.ndarray) -> np.ndarray:
    """Lumiere de scene → code ecran."""
    return _oetf(_tone_map(x))


def _saturate(rgb: np.ndarray, amount: float) -> np.ndarray:
    """Ressature autour de la luminance Rec.709."""
    luma = (
        0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]
    )[..., None]
    return np.clip(luma + (rgb - luma) * amount, 0.0, 1.0)


def build_cube(path: Path, *, saturation: float = 1.28) -> Path:
    """Genere un .cube de conversion log → Rec.709."""
    axis = np.linspace(0.0, 1.0, LUT_SIZE, dtype=np.float64)
    # Dans un .cube, le canal rouge varie le plus vite.
    b, g, r = np.meshgrid(axis, axis, axis, indexing="ij")
    rgb = np.stack([r, g, b], axis=-1)

    out = _oetf(_tone_map(_log_to_scene_linear(rgb)))
    out = _saturate(out, saturation)

    lines = [
        "# Conversion log vers Rec.709 generee par RushCut.",
        "# Approximation : remplacez ce fichier par le LUT officiel de votre",
        "# camera pour un rendu exact.",
        f"LUT_3D_SIZE {LUT_SIZE}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        "",
    ]
    flat = out.reshape(-1, 3)
    lines.extend(f"{v[0]:.6f} {v[1]:.6f} {v[2]:.6f}" for v in flat)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def resolve(lut_dir: Path) -> tuple[Path, bool]:
    """Retourne (chemin du LUT, est_fourni_par_l_utilisateur).

    Un `.cube` depose par l'utilisateur gagne toujours ; sinon on genere le
    notre, une seule fois.
    """
    lut_dir.mkdir(parents=True, exist_ok=True)
    user = sorted(
        p for p in lut_dir.glob("*.cube") if p.name != "rushcut-log-rec709.cube"
    )
    if user:
        return user[0], True

    generated = lut_dir / "rushcut-log-rec709.cube"
    if not generated.is_file():
        build_cube(generated)
    return generated, False
