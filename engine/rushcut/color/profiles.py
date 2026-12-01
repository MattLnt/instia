"""Detection du profil colorimetrique d'un rush.

Le probleme : DJI ne declare pas le D-Log dans le fichier. Un rush Pocket 4
en D-Log porte `color_transfer=bt709`, exactement comme un rush en mode
normal. Il faut donc regarder l'image.

La signature d'un log (mesuree sur de vrais rushs Pocket 4, image 8 bits
plein range) :
  * noirs releves — le noir D-Log est code a 0.093, soit ~24/255 ; on mesure
    un percentile 0,5 % entre 29 et 70, jamais sous 8 ;
  * contraste plat (ecart-type de luma 17-34) et saturation basse ;
  * surtout, un **plafond des hautes lumieres** : le capteur sature a un code
    D-Log d'environ 0.84, soit ~215/255. Un ciel brule s'arrete pile la.

Les trois premiers criteres seuls confondent le log avec une scene de brume
filmee en mode normal ; le plafond tranche : en Rec.709, la meme brume monte
au-dela de 235. C'est le discriminant anti faux positif.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .inputs import PROFILES

LOG_PROFILES = ("dlog", "dlog_m")

# Seuils, en niveaux 8 bits plein range.
LIFTED_BLACK_MIN = 12.0     # percentile 0,5 % minimal d'un log
FLAT_STD_MAX = 46.0
LOW_SAT_MAX = 62.0
CEILING_MAX = 225.0         # au-dessus : il y a de vrais blancs, ce n'est pas du log
CEILING_CLEAR = 235.0       # au-dessus : Rec.709 sans ambiguite
PLATEAU_RANGE = (200.0, 224.0)
PLATEAU_MIN_SHARE = 0.03    # part des pixels empiles sous le plafond (naturel : 0,2-3 %)


@dataclass
class ProfileGuess:
    """Profil retenu, niveau de confiance, et les raisons en clair."""

    profile: str
    confidence: str          # "haute" | "moyenne" | "basse"
    reasons: list[str] = field(default_factory=list)

    @property
    def is_log(self) -> bool:
        return self.profile in LOG_PROFILES


def _series(metrics: Any, name: str) -> np.ndarray:
    v = getattr(metrics, name, None) if metrics is not None else None
    if not v:
        return np.zeros(0)
    return np.asarray(v, dtype=np.float64)


def camera_is_dji(meta: Any) -> bool:
    model = (getattr(meta, "camera_model", "") or "").lower()
    camera = getattr(meta, "camera", "") or ""
    return "dji" in model or camera in ("OSMO", "DRONE")


def _is_handheld(meta: Any) -> bool:
    model = "".join(c for c in (getattr(meta, "camera_model", "") or "").lower() if c.isalnum())
    return getattr(meta, "camera", "") == "OSMO" or "pocket" in model or "osmo" in model


@dataclass
class LogSignature:
    """Mesures agregees sur tout le rush (niveaux 8 bits)."""

    n: int
    black: float | None      # mediane du percentile 0,5 % de luma
    std: float               # mediane de l'ecart-type de luma
    sat: float               # mediane de la saturation TSV moyenne
    ceiling: float | None    # plafond : 95e centile, sur les images, du pic RGB
    plateau: float | None    # part de pixels empiles sous le plafond (max sur les images)
    clip_low: float

    @property
    def lifted(self) -> bool:
        if self.black is not None:
            return self.black >= LIFTED_BLACK_MIN and self.clip_low < 0.0004
        return self.clip_low < 0.0004

    @property
    def flat(self) -> bool:
        return self.std < FLAT_STD_MAX

    @property
    def desaturated(self) -> bool:
        return self.sat < LOW_SAT_MAX

    @property
    def capped(self) -> bool:
        return self.ceiling is not None and self.ceiling < CEILING_MAX

    @property
    def clear_plateau(self) -> bool:
        return (
            self.ceiling is not None and self.plateau is not None
            and PLATEAU_RANGE[0] <= self.ceiling <= PLATEAU_RANGE[1]
            and self.plateau >= PLATEAU_MIN_SHARE
        )

    @property
    def looks_log(self) -> bool:
        return self.lifted and self.capped and (self.flat or self.desaturated)


def log_signature(metrics: Any) -> LogSignature:
    peaks = _series(metrics, "rgb_peak")
    piles = _series(metrics, "peak_pile")
    lows = _series(metrics, "luma_low")
    return LogSignature(
        n=len(_series(metrics, "luma_std")),
        black=float(np.median(lows)) if lows.size else None,
        std=float(np.median(_series(metrics, "luma_std"))) if len(_series(metrics, "luma_std")) else 255.0,
        sat=float(np.median(_series(metrics, "sat_mean"))) if len(_series(metrics, "sat_mean")) else 255.0,
        ceiling=float(np.percentile(peaks, 95)) if peaks.size else None,
        plateau=float(np.max(piles)) if piles.size else None,
        clip_low=float(np.median(_series(metrics, "clip_low"))) if len(_series(metrics, "clip_low")) else 1.0,
    )


def legacy_log_signature(metrics: Any) -> bool:
    """Ancien critere (histogramme seul), conserve pour les mesures qui n'ont
    pas les percentiles : noirs sans ecretage, contraste plat, saturation
    basse, pas de hautes lumieres brulees."""
    if metrics is None or len(_series(metrics, "luma_std")) < 4:
        return False
    sig = log_signature(metrics)
    no_highlights = float(np.median(_series(metrics, "clip_high"))) < 0.0025
    if sig.ceiling is not None:
        return sig.looks_log
    return sig.clip_low < 0.0004 and sig.flat and sig.desaturated and no_highlights


def detect_profile(meta: Any, metrics: Any) -> ProfileGuess:
    """Combine metadonnees (RushMeta) et histogramme (FrameMetrics).

    Ordre des regles :
      1. transfert HLG / PQ declare → c'est lui, confiance haute ;
      2. 8 bits → jamais log (aucune de ces cameras n'enregistre de log en 8 bits) ;
      3. 10 bits DJI + signature log → `dlog` (Pocket 4 / Osmo) ou `dlog_m`
         (drones et autres DJI) ; confiance haute si le plafond est net ;
      4. sinon Rec.709.
    """
    declared = (getattr(meta, "color_profile", "") or "").lower()
    bits = int(getattr(meta, "bit_depth", 8) or 8)
    reasons: list[str] = []

    if declared in ("hlg", "pq"):
        label = "HLG (ARIB STD-B67)" if declared == "hlg" else "PQ (SMPTE ST 2084)"
        return ProfileGuess(declared, "haute", [f"transfert {label} declare dans le fichier"])

    if bits < 10:
        reasons.append(f"{bits} bits : un profil log exige du 10 bits")
        conf = "haute" if declared == "rec709" else "moyenne"
        if declared == "rec709":
            reasons.append("transfert BT.709 declare")
        return ProfileGuess("rec709", conf, reasons)

    sig = log_signature(metrics)
    if sig.n < 1:
        return ProfileGuess("rec709", "basse", ["trop peu d'images analysees pour juger"])

    def lvl(v: float | None) -> str:
        return "?" if v is None else f"{v:.0f}"

    facts = [
        f"noirs p0,5 = {lvl(sig.black)}/255" + (" (releves)" if sig.lifted else ""),
        f"contraste (ecart-type) = {sig.std:.0f}" + (" (plat)" if sig.flat else ""),
        f"saturation = {sig.sat:.0f}" + (" (basse)" if sig.desaturated else ""),
        f"plafond = {lvl(sig.ceiling)}/255",
    ]

    if sig.looks_log:
        if not camera_is_dji(meta):
            return ProfileGuess(
                "rec709", "basse",
                ["signature log, mais camera non DJI : courbe inconnue, traite en Rec.709", *facts],
            )
        profile = "dlog" if _is_handheld(meta) else "dlog_m"
        model = getattr(meta, "camera_model", "") or getattr(meta, "camera", "")
        reasons.append(f"10 bits DJI ({model}) avec signature log")
        reasons.extend(facts)
        if sig.clear_plateau:
            reasons.append(
                f"hautes lumieres empilees sous {sig.ceiling:.0f}/255 : saturation capteur en log"
            )
            return ProfileGuess(profile, "haute", reasons)
        reasons.append("pas de plafond net (aucune haute lumiere saturee) : confiance moyenne")
        return ProfileGuess(profile, "moyenne", reasons)

    reasons.extend(facts)
    if sig.ceiling is not None and sig.ceiling >= CEILING_CLEAR:
        reasons.insert(0, "hautes lumieres au-dela de 235/255 : pas de plafond log")
        return ProfileGuess("rec709", "haute", reasons)
    if sig.black is not None and sig.black < 8:
        reasons.insert(0, "vrais noirs presents : pas un log")
        return ProfileGuess("rec709", "haute", reasons)
    reasons.insert(0, "signature log incomplete")
    return ProfileGuess("rec709", "moyenne", reasons)


def effective_profile(row: Any) -> str:
    """Profil a utiliser : le choix manuel s'il existe, sinon la detection.

    Accepte une ligne sqlite3.Row, un dict ou tout objet a attributs. L'ancienne
    valeur « log » (bases anterieures) est lue comme du D-Log.
    """
    def get(key: str):
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return getattr(row, key, None)

    value = get("user_color_profile") or get("color_profile") or "rec709"
    if value == "log":
        return "dlog"
    return value if value in PROFILES else "rec709"
