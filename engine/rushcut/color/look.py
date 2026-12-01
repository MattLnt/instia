"""Le look : les reglages creatifs appliques apres la normalisation.

Un look travaille sur une image Rec.709 deja « normale » (sortie de la
transformation d'entree et de la correction de plan). Il ne sait rien de la
camera : le meme look donne le meme rendu sur un Pocket 4, un drone ou un
iPhone, et c'est tout son interet.

Principes tenus partout :
  * float64, aucun ecretage brutal : les hautes lumieres sont comprimees en
    douceur, une couleur hors gamut est desaturee vers sa luminance au lieu
    d'etre coupee canal par canal ;
  * aucune operation ne peut inverser les tons (courbes monotones, contraste
    a pente positive partout) ;
  * les tons chair sont proteges : saturation et vibrance epargnent la bande
    orange, la ou se trouve toute peau humaine, quelle que soit sa carnation ;
  * un look aux valeurs par defaut est l'identite (ecart < 1e-6).

Les cles sont en francais, identiques a celles des presets YAML.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from . import transfer as tf
from .curves import curve_or_none

BANDS: tuple[str, ...] = ("rouge", "orange", "jaune", "vert", "aqua", "bleu", "violet", "magenta")
# Centres des bandes (teinte TSV, en degres), ceux de Lightroom.
_BAND_CENTERS = np.array([0.0, 30.0, 60.0, 120.0, 180.0, 240.0, 270.0, 300.0])
# Decalage de teinte obtenu a ±100, par bande : environ la moitie de la
# distance au voisin, comme dans Lightroom (jaune -100 → vers l'orange).
_BAND_HUE_SPAN = np.array([20.0, 18.0, 28.0, 40.0, 40.0, 28.0, 18.0, 28.0])


@dataclass
class Teinte3:
    """Teinte ajoutee a une zone tonale : angle (degres TSV) et force 0..1."""

    teinte: float = 0.0
    force: float = 0.0

    @property
    def neutral(self) -> bool:
        return self.force == 0.0


@dataclass
class BandeHsl:
    """Reglage TSL d'une bande de couleur, echelle Lightroom -100..100."""

    teinte: float = 0.0
    saturation: float = 0.0
    luminance: float = 0.0

    @property
    def neutral(self) -> bool:
        return self.teinte == 0.0 and self.saturation == 0.0 and self.luminance == 0.0


def _num(v: Any, default: float) -> float:
    if v is None:
        return default
    return float(v)


@dataclass
class Look:
    """Reglages creatifs. Toutes les valeurs par defaut sont neutres."""

    exposition: float = 0.0          # IL
    contraste: float = 0.0           # -1..1
    pivot: float = 0.42              # point fixe du contraste (signal affiche)
    noirs: float = 0.0               # releve des noirs 0..0.15 (aspect « mat »)
    blancs: float = 1.0              # plafond des blancs 0.85..1
    roll_off: float = 0.0            # douceur de l'epaule 0..1
    saturation: float = 1.0
    vibrance: float = 0.0            # -1..1
    temperature: float = 0.0         # -1 froid .. +1 chaud
    teinte: float = 0.0              # -1 vert .. +1 magenta
    ombres: Teinte3 = field(default_factory=Teinte3)
    tons_moyens: Teinte3 = field(default_factory=Teinte3)
    hautes_lumieres: Teinte3 = field(default_factory=Teinte3)
    hsl: dict[str, BandeHsl] = field(default_factory=dict)
    courbe: list[list[float]] | None = None
    courbe_r: list[list[float]] | None = None
    courbe_v: list[list[float]] | None = None
    courbe_b: list[list[float]] | None = None
    teal_orange: float = 0.0         # 0..1
    melange: float = 1.0             # 0..1, intensite globale du look
    lut: str | None = None           # .cube creatif applique en fin de look

    # -- (de)serialisation ---------------------------------------------------
    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "Look":
        """Construit un look depuis un dict (YAML). Les cles inconnues et celles
        commencant par « _ » (metadonnees, finitions) sont ignorees : un preset
        peut porter un nom, une description, des finitions de rendu."""
        d = dict(d or {})
        lk = cls()
        for key in ("exposition", "contraste", "pivot", "noirs", "blancs", "roll_off",
                    "saturation", "vibrance", "temperature", "teinte", "teal_orange",
                    "melange"):
            if key in d and d[key] is not None:
                setattr(lk, key, float(d[key]))
        for key in ("ombres", "tons_moyens", "hautes_lumieres"):
            v = d.get(key)
            if isinstance(v, dict):
                setattr(lk, key, Teinte3(_num(v.get("teinte"), 0.0), _num(v.get("force"), 0.0)))
        hsl = d.get("hsl") or {}
        if isinstance(hsl, dict):
            for band, v in hsl.items():
                if band in BANDS and isinstance(v, dict):
                    lk.hsl[band] = BandeHsl(
                        _num(v.get("teinte"), 0.0),
                        _num(v.get("saturation"), 0.0),
                        _num(v.get("luminance"), 0.0),
                    )
        for key in ("courbe", "courbe_r", "courbe_v", "courbe_b"):
            v = d.get(key)
            if v:
                setattr(lk, key, [[float(p[0]), float(p[1])] for p in v])
        if d.get("lut"):
            lk.lut = str(d["lut"])
        return lk

    def to_dict(self) -> dict[str, Any]:
        """Dict complet et deterministe (sert aussi a l'empreinte de cache)."""
        out = asdict(self)
        out["hsl"] = {b: asdict(self.hsl[b]) for b in BANDS if b in self.hsl}
        return out

    @property
    def is_neutral(self) -> bool:
        return self.to_dict() == Look().to_dict()

    # -- application ---------------------------------------------------------
    def apply(self, rgb: np.ndarray) -> np.ndarray:
        """Applique le look a une image Rec.709 float (…, 3) en 0..1."""
        src = np.asarray(rgb, dtype=np.float64)
        x = src.copy()

        if self.exposition:
            x = _exposure(x, self.exposition)
        if self.temperature or self.teinte:
            x = _white_balance(x, self.temperature, self.teinte)
        if self.contraste:
            x = _contrast(x, self.contraste, self.pivot)
        x = _curves(x, self.courbe, self.courbe_r, self.courbe_v, self.courbe_b)
        # Noirs et blancs apres les courbes : ce sont les bornes finales du
        # signal, aucune courbe ne doit pouvoir les defaire.
        if self.noirs:
            n = float(np.clip(self.noirs, 0.0, 0.3))
            x = x + n * np.power(np.clip(1.0 - x, 0.0, 1.0), 3)
        if self.blancs < 1.0 or self.roll_off > 0.0:
            x = _shoulder(x, float(np.clip(self.blancs, 0.5, 1.0)),
                          float(np.clip(self.roll_off, 0.0, 1.0)))

        hue_shift, sat_gain, lum_gain = self._band_arrays()
        if np.any(hue_shift) or np.any(sat_gain) or np.any(lum_gain):
            x = _hsl(x, hue_shift, sat_gain, lum_gain)

        grades = [self.ombres, self.tons_moyens, self.hautes_lumieres]
        if self.teal_orange:
            a = float(np.clip(self.teal_orange, 0.0, 1.0))
            grades = [
                _add_tint(grades[0], Teinte3(190.0, 0.35 * a)),
                grades[1],
                _add_tint(grades[2], Teinte3(32.0, 0.22 * a)),
            ]
        if any(not g.neutral for g in grades):
            x = _color_grade(x, *grades)

        if self.saturation != 1.0 or self.vibrance:
            x = _saturation(x, self.saturation, self.vibrance)

        x = tf.gamut_compress(x)

        if self.lut:
            from .inputs import load_cube_cached  # import tardif : evite le cycle
            from .cube import apply_cube

            x = apply_cube(load_cube_cached(Path(self.lut)), x)
            x = tf.gamut_compress(x)

        m = float(np.clip(self.melange, 0.0, 1.0))
        if m < 1.0:
            x = src + (x - src) * m
        if np.issubdtype(np.asarray(rgb).dtype, np.floating):
            return x.astype(np.asarray(rgb).dtype, copy=False)
        return x

    def _band_arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Decalages par bande (degres, gain de saturation, gain de luminance),
        teal & orange compris : celui-ci n'est qu'une combinaison de reglages
        TSL classiques (verts et bleus vers le canard, jaunes vers l'orange)."""
        hue = np.zeros(8)
        sat = np.zeros(8)
        lum = np.zeros(8)
        for i, b in enumerate(BANDS):
            v = self.hsl.get(b)
            if v is not None:
                hue[i] = np.clip(v.teinte, -100, 100) / 100.0 * _BAND_HUE_SPAN[i]
                sat[i] = np.clip(v.saturation, -100, 100) / 100.0
                lum[i] = np.clip(v.luminance, -100, 100) / 100.0
        a = float(np.clip(self.teal_orange, 0.0, 1.0))
        if a:
            #            rouge orange jaune  vert  aqua  bleu violet magenta
            hue += a * np.array([4.0, 0.0, -14.0, 38.0, 8.0, -22.0, -10.0, 0.0])
            sat += a * np.array([0.0, 0.12, -0.05, -0.30, 0.05, 0.05, -0.25, -0.25])
            lum += a * np.array([0.0, 0.04, 0.0, -0.10, -0.05, -0.08, 0.0, 0.0])
        return hue, sat, lum


# ---------------------------------------------------------------------------
# Operations elementaires (toutes vectorisees, toutes monotones)


def _exposure(x: np.ndarray, stops: float) -> np.ndarray:
    """Exposition en lumiere lineaire ; l'epaule douce evite de bruler le ciel."""
    lin = tf.display_to_linear(x) * (2.0 ** stops)
    if stops > 0:
        lin = tf.soft_ceiling(lin, knee=0.8, ceiling=1.0)
    return tf.linear_to_display(lin)


def _highlight_guard(x: np.ndarray, lo: float = 0.88, hi: float = 0.99) -> np.ndarray:
    """Poids 0..1 des pixels presque blancs (tous canaux hauts).

    Une teinte globale ne doit pas colorer un blanc ecrete : un ciel brule
    reste blanc, sinon il vire au jaune pale ou au cyan et trahit le traitement.
    """
    return tf.smoothstep(lo, hi, np.min(x, axis=-1))[..., None]


def _white_balance(x: np.ndarray, temperature: float, tint: float) -> np.ndarray:
    """Temperature / teinte en lumiere lineaire, luminance conservee."""
    t = float(np.clip(temperature, -1.0, 1.0))
    m = float(np.clip(tint, -1.0, 1.0))
    gains = np.array([1.0 + 0.20 * t, 1.0 - 0.10 * m, 1.0 - 0.24 * t])
    gains = gains * np.array([1.0 + 0.03 * m, 1.0, 1.0 + 0.03 * m])
    gains = gains / float(tf.luma709(gains))
    lin = tf.display_to_linear(x)
    guard = _highlight_guard(x)
    eff = gains * (1.0 - guard) + guard
    out = lin * eff
    return tf.linear_to_display(tf.gamut_compress(out))


def _contrast(x: np.ndarray, c: float, pivot: float) -> np.ndarray:
    """Contraste autour du pivot.

    Positif : courbe en S a puissance (pente g au pivot, 0 et 1 fixes) —
    les noirs se densifient en douceur, les blancs s'arrondissent.
    Negatif : rapprochement lineaire vers le pivot (aspect « fade »), qui ne
    souleve pas le bruit des noirs comme le ferait une puissance < 1.
    """
    c = float(np.clip(c, -1.0, 1.0))
    p = float(np.clip(pivot, 0.05, 0.95))
    x = np.clip(x, 0.0, 1.0)
    if c > 0:
        g = 2.0 ** c
        lo = p * np.power(x / p, g)
        hi = 1.0 - (1.0 - p) * np.power((1.0 - x) / (1.0 - p), g)
        return np.where(x <= p, lo, hi)
    k = 1.0 + 0.5 * c
    return p + (x - p) * k


def _shoulder(x: np.ndarray, white: float, roll: float) -> np.ndarray:
    """Plafond des blancs avec epaule tanh : identite sous le genou, approche
    asymptotique du plafond au-dessus. Jamais de palier."""
    knee = white * (1.0 - (0.06 + 0.35 * roll))
    span = max(white - knee, 1e-6)
    over = (x - knee) / span
    return np.where(x <= knee, x, knee + span * np.tanh(np.maximum(over, 0.0)))


def _curves(x, master, cr, cg, cb) -> np.ndarray:
    m = curve_or_none(master)
    if m is not None:
        x = m(np.clip(x, 0.0, 1.0))
    chans = [curve_or_none(cr), curve_or_none(cg), curve_or_none(cb)]
    if any(c is not None for c in chans):
        x = x.copy()
        for i, c in enumerate(chans):
            if c is not None:
                x[..., i] = c(np.clip(x[..., i], 0.0, 1.0))
    return x


def rgb_to_hue_sat(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Teinte TSV (degres 0..360) et saturation TSV 0..1."""
    r, g, b = x[..., 0], x[..., 1], x[..., 2]
    mx = np.max(x, axis=-1)
    mn = np.min(x, axis=-1)
    d = mx - mn
    safe = np.where(d > 1e-9, d, 1.0)
    h = np.where(
        mx == r, ((g - b) / safe) % 6.0,
        np.where(mx == g, (b - r) / safe + 2.0, (r - g) / safe + 4.0),
    ) * 60.0
    h = np.where(d > 1e-9, h, 0.0)
    s = np.where(mx > 1e-9, d / np.where(mx > 1e-9, mx, 1.0), 0.0)
    return h % 360.0, s


def band_weights(h: np.ndarray) -> np.ndarray:
    """Poids (…, 8) des bandes TSL : cosinus sureleves entre centres voisins.
    Partition de l'unite — la somme vaut 1 en toute teinte, aucune couleur
    n'est oubliee ni comptee deux fois."""
    centers = np.append(_BAND_CENTERS, 360.0)
    w = np.zeros(h.shape + (8,))
    for i in range(8):
        a, b = centers[i], centers[i + 1]
        inside = (h >= a) & (h < b)
        t = np.where(inside, (h - a) / (b - a), 0.0)
        lo = np.cos(t * math.pi / 2) ** 2
        w[..., i] += np.where(inside, lo, 0.0)
        w[..., (i + 1) % 8] += np.where(inside, 1.0 - lo, 0.0)
    return w


def _rotate_hue(x: np.ndarray, deg: np.ndarray) -> np.ndarray:
    """Rotation de teinte autour de l'axe des gris (Rodrigues), luminance
    Rec.709 retablie ensuite. Angle positif = teinte TSV croissante."""
    theta = np.radians(deg)[..., None]
    mean = x.mean(axis=-1, keepdims=True)
    c = x - mean
    k = 1.0 / math.sqrt(3.0)
    cross = k * np.stack(
        [c[..., 2] - c[..., 1], c[..., 0] - c[..., 2], c[..., 1] - c[..., 0]], axis=-1
    )
    out = mean + c * np.cos(theta) + cross * np.sin(theta)
    dy = (tf.luma709(x) - tf.luma709(out))[..., None]
    return out + dy


def _hsl(x, hue_shift, sat_gain, lum_gain) -> np.ndarray:
    h, s = rgb_to_hue_sat(np.clip(x, 0.0, 1.0))
    w = band_weights(h)
    # Les gris n'ont pas de teinte : l'effet monte avec la saturation, sinon
    # le moindre bruit chromatique d'un mur blanc serait amplifie.
    chroma_w = tf.smoothstep(0.02, 0.20, s)
    dh = (w @ hue_shift) * chroma_w
    if np.any(dh):
        x = _rotate_hue(x, dh)
    ds = (w @ sat_gain) * chroma_w
    if np.any(ds):
        y = tf.luma709(x)[..., None]
        x = y + (x - y) * np.maximum(1.0 + ds, 0.0)[..., None]
    dl = (w @ lum_gain) * chroma_w * tf.smoothstep(0.0, 0.5, s)
    if np.any(dl):
        lin = tf.display_to_linear(np.clip(x, 0.0, None))
        lin = lin * (2.0 ** (1.1 * dl))[..., None]
        x = tf.linear_to_display(lin)
    return x


def hue_direction(deg: float) -> np.ndarray:
    """Vecteur RGB de luminance nulle pointant vers la teinte `deg`, norme max 1."""
    h = (deg % 360.0) / 60.0
    i = int(h) % 6
    f = h - int(h)
    rgb = [(1, f, 0), (1 - f, 1, 0), (0, 1, f), (0, 1 - f, 1), (f, 0, 1), (1, 0, 1 - f)][i]
    v = np.array(rgb, dtype=np.float64)
    v = v - float(tf.luma709(v))
    return v / max(float(np.max(np.abs(v))), 1e-9)


def _add_tint(a: Teinte3, b: Teinte3) -> Teinte3:
    """Somme vectorielle de deux teintes (angle, force)."""
    if a.neutral:
        return b
    if b.neutral:
        return a
    va = a.force * np.array([math.cos(math.radians(a.teinte)), math.sin(math.radians(a.teinte))])
    vb = b.force * np.array([math.cos(math.radians(b.teinte)), math.sin(math.radians(b.teinte))])
    v = va + vb
    return Teinte3(math.degrees(math.atan2(v[1], v[0])) % 360.0, float(np.hypot(*v)))


def _color_grade(x, shadows: Teinte3, mids: Teinte3, highs: Teinte3) -> np.ndarray:
    """Etalonnage trois zones : chaque zone recoit un decalage de chrominance
    de luminance nulle, pondere par un masque tonal doux (somme des masques = 1).

    Dans les noirs profonds l'effet s'attenue : une ombre teintee, oui ; un noir
    bleu, non."""
    L = np.clip(tf.luma709(np.clip(x, 0.0, 1.0)), 0.0, 1.0)
    ws = (1.0 - L) ** 2
    wh = L ** 2
    wm = 1.0 - ws - wh
    floor = 0.25 + 0.75 * tf.smoothstep(0.0, 0.18, L)
    # Un blanc brule n'a pas de couleur a teinter : un ciel ecrete reste blanc.
    white = _highlight_guard(x, 0.90, 0.995)[..., 0]
    offset = np.zeros_like(x)
    for wz, z in ((ws * floor, shadows), (wm, mids), (wh * (1.0 - white), highs)):
        if z.neutral:
            continue
        amount = 0.16 * float(np.clip(z.force, 0.0, 1.0))
        offset += (wz * amount)[..., None] * hue_direction(z.teinte)
    return x + offset


def _saturation(x, saturation: float, vibrance: float) -> np.ndarray:
    """Saturation globale et vibrance, avec protection des tons chair.

    La vibrance agit surtout sur les couleurs peu saturees (elle reveille un
    ciel pale sans transformer un tissu rouge en neon). Les deux epargnent la
    bande orange modérement saturee : c'est la ou vit la peau, et une peau
    sursaturee est le defaut le plus visible d'un etalonnage.
    """
    xc = np.clip(x, 0.0, 1.0)
    h, s = rgb_to_hue_sat(xc)
    # Tons chair : teinte ~10-45°, saturation moderee.
    skin = (tf.smoothstep(2.0, 14.0, h) * (1.0 - tf.smoothstep(38.0, 52.0, h))
            * tf.smoothstep(0.08, 0.2, s) * (1.0 - tf.smoothstep(0.55, 0.75, s)))
    v = float(np.clip(vibrance, -1.0, 1.0))
    if v >= 0:
        vib = 1.0 + v * 0.9 * (1.0 - s) ** 2
    else:
        vib = 1.0 + v * (0.4 + 0.6 * s)
    factor = float(saturation) * vib
    protect = np.where(factor > 1.0, 1.0 - 0.6 * skin, 1.0)
    factor = 1.0 + (factor - 1.0) * protect
    y = tf.luma709(x)[..., None]
    return y + (x - y) * np.maximum(factor, 0.0)[..., None]
