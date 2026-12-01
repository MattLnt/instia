"""Courbes de transfert, matrices de gamut et rendu filmique.

Tout ce qui relie une valeur de code (ce que contient le fichier) a une
quantite de lumiere (ce que la camera a vu), et inversement. Fonctions pures,
numpy, float64 : elles servent a fabriquer des LUT, pas a traiter de la video
en temps reel, la precision prime donc sur la vitesse.

Conventions :
  * « code » = valeur RGB plein range 0..1, telle que FFmpeg la produit a partir
    du YUV limite du fichier (c'est aussi ce que recoit le filtre lut3d) ;
  * « lineaire scene » = lumiere relative de la scene, gris 18 % = 0.18,
    pouvant largement depasser 1 dans les hautes lumieres ;
  * « affiche » = signal Rec.709 0..1 pret a etre encode.
"""

from __future__ import annotations

import numpy as np

# ---------------------------------------------------------------------------
# D-Log (DJI, whitepaper officiel)
#
#   lin <= 0.0078 : code = 6.025 * lin + 0.0929
#   sinon         : code = log10(lin * 0.9892 + 0.0108) * 0.256663 + 0.584555
#
# La cassure cote code tombe a 6.025 * 0.0078 + 0.0929 = 0.14 : c'est la valeur
# que DJI donne pour la fonction inverse. Les deux branches se raccordent a
# 1e-4 pres, ce qui est le mieux qu'on puisse faire avec les constantes publiees.

DLOG_LIN_CUT = 0.0078
DLOG_CODE_CUT = 0.14


def dlog_encode(lin: np.ndarray) -> np.ndarray:
    """Lumiere de scene → code D-Log."""
    lin = np.asarray(lin, dtype=np.float64)
    safe = np.maximum(lin * 0.9892 + 0.0108, 1e-10)
    return np.where(
        lin <= DLOG_LIN_CUT,
        6.025 * lin + 0.0929,
        np.log10(safe) * 0.256663 + 0.584555,
    )


def dlog_decode(code: np.ndarray) -> np.ndarray:
    """Code D-Log → lumiere de scene.

    Pas d'ecretage en entree : un code au-dessus de 1 (rare, super-blancs)
    donne simplement une lumiere encore plus forte, et c'est le rendu qui
    decidera comment la comprimer. Ecreter ici, c'est perdre le ciel.
    """
    code = np.asarray(code, dtype=np.float64)
    return np.where(
        code <= DLOG_CODE_CUT,
        (code - 0.0929) / 6.025,
        (np.power(10.0, (code - 0.584555) / 0.256663) - 0.0108) / 0.9892,
    )


# ---------------------------------------------------------------------------
# HLG (ARIB STD-B67 / BT.2100) et PQ (SMPTE ST 2084)

_HLG_A = 0.17883277
_HLG_B = 1.0 - 4.0 * _HLG_A
_HLG_C = 0.5 - _HLG_A * np.log(4.0 * _HLG_A)


def hlg_oetf(lin: np.ndarray) -> np.ndarray:
    """Lumiere de scene 0..1 → signal HLG (sert aux tests et a la mire)."""
    lin = np.maximum(np.asarray(lin, dtype=np.float64), 0.0)
    return np.where(
        lin <= 1.0 / 12.0,
        np.sqrt(3.0 * lin),
        _HLG_A * np.log(np.maximum(12.0 * lin - _HLG_B, 1e-12)) + _HLG_C,
    )


def hlg_inverse_oetf(sig: np.ndarray) -> np.ndarray:
    """Signal HLG → lumiere de scene 0..1 (1.0 = crete du signal)."""
    sig = np.clip(np.asarray(sig, dtype=np.float64), 0.0, 1.0)
    return np.where(
        sig <= 0.5,
        sig * sig / 3.0,
        (np.exp((sig - _HLG_C) / _HLG_A) + _HLG_B) / 12.0,
    )


_PQ_M1 = 2610.0 / 16384.0
_PQ_M2 = 2523.0 / 4096.0 * 128.0
_PQ_C1 = 3424.0 / 4096.0
_PQ_C2 = 2413.0 / 4096.0 * 32.0
_PQ_C3 = 2392.0 / 4096.0 * 32.0


def pq_eotf(sig: np.ndarray) -> np.ndarray:
    """Signal PQ → luminance absolue en cd/m² (0..10000)."""
    sig = np.clip(np.asarray(sig, dtype=np.float64), 0.0, 1.0)
    p = np.power(sig, 1.0 / _PQ_M2)
    num = np.maximum(p - _PQ_C1, 0.0)
    den = _PQ_C2 - _PQ_C3 * p
    return 10000.0 * np.power(num / den, 1.0 / _PQ_M1)


def pq_inverse_eotf(nits: np.ndarray) -> np.ndarray:
    """Luminance en cd/m² → signal PQ (tests)."""
    y = np.clip(np.asarray(nits, dtype=np.float64) / 10000.0, 0.0, 1.0)
    p = np.power(y, _PQ_M1)
    return np.power((_PQ_C1 + _PQ_C2 * p) / (1.0 + _PQ_C3 * p), _PQ_M2)


# Niveaux de reference BT.2408 : le blanc diffus HLG est a 75 % du signal, et
# le blanc de reference PQ a 203 cd/m². On les ramene a 1.0 en lineaire scene
# pour que tous les profils partagent la meme echelle (gris 18 % ≈ 0.18).
HLG_REF_WHITE = float(hlg_inverse_oetf(np.array(0.75)))
PQ_REF_WHITE_NITS = 203.0


# ---------------------------------------------------------------------------
# Rec.709


def bt709_oetf(lin: np.ndarray) -> np.ndarray:
    """Lumiere → code Rec.709 (OETF camera, avec son segment lineaire)."""
    lin = np.maximum(np.asarray(lin, dtype=np.float64), 0.0)
    return np.where(lin < 0.018, 4.5 * lin, 1.099 * np.power(lin, 0.45) - 0.099)


def bt709_inverse_oetf(code: np.ndarray) -> np.ndarray:
    code = np.maximum(np.asarray(code, dtype=np.float64), 0.0)
    return np.where(code < 0.081, code / 4.5, np.power((code + 0.099) / 1.099, 1.0 / 0.45))


def display_to_linear(code: np.ndarray) -> np.ndarray:
    """Signal affiche → lumiere ecran (BT.1886, gamma 2.4).

    C'est le domaine ou une exposition ou une balance des blancs se comportent
    comme le ferait la lumiere : un gain, et non une deformation de la courbe.
    """
    return np.power(np.maximum(np.asarray(code, dtype=np.float64), 0.0), 2.4)


def linear_to_display(lin: np.ndarray) -> np.ndarray:
    return np.power(np.maximum(np.asarray(lin, dtype=np.float64), 0.0), 1.0 / 2.4)


# ---------------------------------------------------------------------------
# Gamuts

_D65 = (0.3127, 0.3290)
_PRIMARIES = {
    "bt709": ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
    "bt2020": ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)),
    # D-Gamut, whitepaper DJI D-Log.
    "dgamut": ((0.71, 0.31), (0.21, 0.88), (0.09, -0.08)),
}


def _rgb_to_xyz(name: str) -> np.ndarray:
    prim = _PRIMARIES[name]
    cols = np.array([[x / y, 1.0, (1.0 - x - y) / y] for x, y in prim]).T
    wx, wy = _D65
    white = np.array([wx / wy, 1.0, (1.0 - wx - wy) / wy])
    scale = np.linalg.solve(cols, white)
    return cols * scale


def gamut_matrix(src: str, dst: str = "bt709") -> np.ndarray:
    """Matrice 3x3 lineaire src → dst (meme blanc D65, pas d'adaptation)."""
    return np.linalg.inv(_rgb_to_xyz(dst)) @ _rgb_to_xyz(src)


def apply_matrix(rgb: np.ndarray, m: np.ndarray) -> np.ndarray:
    return np.einsum("...c,dc->...d", rgb, m)


def luma709(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


# ---------------------------------------------------------------------------
# Rendu filmique : lumiere de scene → affichage


def _lottes_params(a: float, d: float, mid_in: float, mid_out: float, hdr_max: float):
    """Constantes b, c de la courbe de Lottes (GDC 2016) y = x^a / (x^(a·d)·b + c).

    Elle passe exactement par (mid_in, mid_out) et (hdr_max, 1) : on fixe le
    gris et le point blanc, et seuls le contraste (a) et la forme de l'epaule
    (d) restent a choisir. Contrairement a Reinhard, la pente au gris reste
    proche de a : les tons moyens gardent leur contraste au lieu de se delaver.
    """
    ma, ha = mid_in**a, hdr_max**a
    mad, had = ma**d, ha**d
    den = (had - mad) * mid_out
    b = (-ma + ha * mid_out) / den
    c = (had * ma - ha * mad * mid_out) / den
    return b, c


# Parametres ajustes par moindres carres sur l'axe neutre de la LUT officielle
# DJI Pocket 4 D-Log → Rec.709 (codes 0.16..0.86) : ecart RMS 0.004, soit
# 1/255. Le rendu par formule (D-Log de modele inconnu, HLG, PQ) a donc la
# meme echelle de tons que le rendu constructeur. Gris 0.18 → 0.18, soit
# ~0.41 une fois encode en Rec.709 ; blanc atteint vers +6,8 IL.
TONEMAP_CONTRAST = 1.06
TONEMAP_SHOULDER = 0.93
TONEMAP_HDR_MAX = 20.0
TONEMAP_MID = 0.18


def filmic_curve(x: np.ndarray, *, contrast: float = TONEMAP_CONTRAST,
                 shoulder: float = TONEMAP_SHOULDER, hdr_max: float = TONEMAP_HDR_MAX,
                 mid: float = TONEMAP_MID) -> np.ndarray:
    """Courbe filmique scalaire, lineaire scene → lineaire « affiche » 0..1.

    Au-dela de hdr_max la courbe de Lottes continuerait doucement au-dessus
    de 1 : on la referme par une compression exponentielle, continue et de
    pente decroissante, plutot que par un ecretage.
    """
    x = np.maximum(np.asarray(x, dtype=np.float64), 0.0)
    b, c = _lottes_params(contrast, shoulder, mid, mid, hdr_max)
    xa = np.power(x, contrast)
    y = xa / (np.power(xa, shoulder) * b + c)
    return soft_ceiling(y, knee=0.9, ceiling=1.0)


def soft_ceiling(y: np.ndarray, *, knee: float = 0.9, ceiling: float = 1.0) -> np.ndarray:
    """Identite sous `knee`, puis approche asymptotique de `ceiling`.

    De classe C1 au raccord (pente 1 des deux cotes) : aucune cassure visible
    dans un degrade de ciel.
    """
    y = np.asarray(y, dtype=np.float64)
    span = max(ceiling - knee, 1e-6)
    over = np.maximum(y - knee, 0.0)
    return np.where(y <= knee, y, knee + span * (1.0 - np.exp(-over / span)))


def tone_map_rgb(lin: np.ndarray, *, hdr_max: float = TONEMAP_HDR_MAX) -> np.ndarray:
    """Rendu filmique d'une image en lumiere de scene Rec.709 → lineaire affiche.

    Deux chemins melanges :
      * courbe appliquee a la luminance, rapports RGB conserves : la teinte
        tient (un mur ocre reste ocre, il ne vire pas au jaune) ;
      * courbe appliquee canal par canal : les tres hautes lumieres se
        desaturent vers le blanc, comme sur un film ; un soleil n'est jamais
        orange fluo.
    On passe du premier au second a mesure qu'on monte dans les hautes lumieres.
    """
    lin = np.maximum(np.asarray(lin, dtype=np.float64), 0.0)
    y = np.maximum(luma709(lin), 1e-9)
    y_t = filmic_curve(y, hdr_max=hdr_max)
    ratio = (y_t / y)[..., None]
    hue_kept = lin * ratio
    per_chan = filmic_curve(lin, hdr_max=hdr_max)
    w = smoothstep(0.55, 1.0, y_t)[..., None]
    out = hue_kept * (1.0 - w) + per_chan * w
    return gamut_compress(out)


def smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((np.asarray(x, dtype=np.float64) - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def gamut_compress(rgb: np.ndarray) -> np.ndarray:
    """Ramene dans [0, 1] une couleur hors gamut en la desaturant vers sa
    luminance, au lieu d'ecreter chaque canal (ce qui ferait tourner la teinte).

    Les pixels deja valides ne sont pas touches : l'operation est l'identite
    sur une image legale, condition pour qu'un look neutre le reste.
    """
    rgb = np.asarray(rgb, dtype=np.float64)
    y = np.clip(luma709(rgb), 0.0, 1.0)[..., None]
    d = rgb - y
    # Facteur t max tel que y + t·d reste dans [0, 1] sur chaque canal.
    with np.errstate(divide="ignore", invalid="ignore"):
        t_hi = np.where(d > 1e-12, (1.0 - y) / d, np.inf)
        t_lo = np.where(d < -1e-12, (0.0 - y) / d, np.inf)
    t = np.minimum(np.min(t_hi, axis=-1), np.min(t_lo, axis=-1))[..., None]
    t = np.clip(t, 0.0, 1.0)
    return np.clip(y + d * t, 0.0, 1.0)
