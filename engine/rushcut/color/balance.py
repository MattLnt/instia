"""Correction de plan : exposition et balance des blancs, mesurees sur l'image.

But : que deux plans consecutifs se raccordent. Pas de neutraliser la
lumiere — un coucher de soleil doit rester chaud, une ruelle a l'ombre peut
rester un peu froide. D'ou une correction volontairement partielle (`strength`)
et des garde-fous qui la reduisent encore quand la dominante est manifestement
voulue.

Ou s'applique la correction : dans la lumiere, entre les deux etapes de la
transformation d'entree (voir inputs.py). Pour un rush D-Log, cela veut dire
avant la LUT DJI : baisser d'un demi-diaphragme un ciel encore present dans
le log le recupere, alors que le faire apres la LUT le griserait.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import transfer as tf
from .inputs import InputTransform, build_input

TARGET_MID = 0.42          # luminance mediane visee (signal affiche)
MAX_EXPOSURE = 1.0         # IL
EXPOSURE_SHARE = 0.75      # part de l'ecart corrigee : on garde l'intention high/low key
MAX_GAIN = 1.18            # borne d'un gain de balance des blancs (≈ ±0.24 IL)
HIGHLIGHT_CAP = 0.90       # centile 99 de luminance a ne pas depasser en eclaircissant


@dataclass
class Balance:
    """Gains RGB (luminance unitaire) et exposition en IL."""

    gains: tuple[float, float, float] = (1.0, 1.0, 1.0)
    exposure: float = 0.0

    @property
    def is_neutral(self) -> bool:
        return self.exposure == 0.0 and all(abs(g - 1.0) < 1e-9 for g in self.gains)

    def multipliers(self) -> np.ndarray:
        return np.asarray(self.gains, dtype=np.float64) * (2.0 ** self.exposure)

    def to_dict(self) -> dict:
        return {"gains": [round(float(g), 6) for g in self.gains],
                "exposure": round(float(self.exposure), 6)}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Balance":
        if not d:
            return cls()
        g = d.get("gains") or (1.0, 1.0, 1.0)
        return cls(tuple(float(v) for v in g), float(d.get("exposure") or 0.0))

    def apply_scene(self, lin: np.ndarray, code: np.ndarray, it: InputTransform) -> np.ndarray:
        """Applique la correction dans la lumiere de l'etape 1 d'une
        transformation d'entree.

        Les pixels ecretes par le capteur n'ont plus d'information de couleur
        fiable : les canaux saturent a des niveaux un peu differents, et une
        fois assombris ils prennent une teinte (un sol brule vire au rose
        peche). On les ramene donc vers un blanc neutre, et une exposition
        negative ne les assombrit pas : un ciel brule reste un ciel blanc,
        pas une plaque grise. La transition est progressive (2/3 de
        diaphragme environ en D-Log) et reste monotone.
        """
        if self.is_neutral:
            return lin
        mult = self.multipliers()
        neutral = 2.0 ** max(self.exposure, 0.0)
        guard = tf.smoothstep(it.clip_lo, it.clip_hi, np.min(code, axis=-1))[..., None]
        white = np.max(lin, axis=-1, keepdims=True) * neutral
        return lin * mult * (1.0 - guard) + white * guard

    def apply(self, rgb: np.ndarray) -> np.ndarray:
        """Applique la correction a une image Rec.709 affichee (…, 3).

        Version autonome, pour une image deja normalisee : lumiere BT.1886,
        gains, epaule douce si l'on eclaircit, reencodage.
        """
        rgb = np.asarray(rgb, dtype=np.float64)
        if self.is_neutral:
            return rgb.copy()
        it = build_input("rec709")
        lin = self.apply_scene(it.scene(rgb), rgb, it)
        return it.render(lin, roll_off=bool(np.max(self.multipliers()) > 1.0))


def render_clip(it: InputTransform, code: np.ndarray, balance: Balance | None) -> np.ndarray:
    """Code du fichier → Rec.709 affiche, correction de plan comprise."""
    lin = it.scene(code)
    roll = False
    if balance is not None and not balance.is_neutral:
        lin = balance.apply_scene(lin, code, it)
        roll = bool(np.max(balance.multipliers()) > 1.0)
    return it.render(lin, roll_off=roll)


# ---------------------------------------------------------------------------
# Echantillonnage


def sample_frames(
    path: str | os.PathLike, start_s: float, end_s: float, *, samples: int = 6,
    width: int = 320, height: int = 180,
) -> list[np.ndarray]:
    """Quelques images du plan, en RGB 16 bits (les 10 bits du fichier sont
    conserves), converties en float 0..1.

    La conversion YUV → RGB est celle de FFmpeg pilotee par les metadonnees
    du fichier : exactement celle que recevra lut3d au rendu.
    """
    from ..ffmpeg import ffmpeg_bin

    start = max(float(start_s), 0.0)
    dur = max(float(end_s) - start, 0.04)
    # On evite les bords du plan (appui sur REC, coupe).
    margin = dur * 0.08
    start, dur = start + margin, max(dur - 2 * margin, 0.04)
    rate = max(samples / dur, 0.01)
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{start:.3f}", "-i", str(path), "-t", f"{dur:.3f}",
        "-an", "-sn", "-dn",
        "-vf", f"fps={rate:.6f},scale={width}:{height}:flags=area",
        "-frames:v", str(samples),
        "-pix_fmt", "rgb48le", "-f", "rawvideo", "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True)
    frame = width * height * 3 * 2
    buf = res.stdout
    frames = []
    for i in range(len(buf) // frame):
        a = np.frombuffer(buf[i * frame:(i + 1) * frame], dtype="<u2").reshape(height, width, 3)
        frames.append(a.astype(np.float64) / 65535.0)
    if not frames:
        # Plan trop court pour le filtre fps : on prend la premiere image.
        cmd2 = [
            ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{max(float(start_s), 0.0):.3f}", "-i", str(path), "-frames:v", "1",
            "-vf", f"scale={width}:{height}:flags=area",
            "-pix_fmt", "rgb48le", "-f", "rawvideo", "pipe:1",
        ]
        buf = subprocess.run(cmd2, capture_output=True).stdout
        if len(buf) >= frame:
            a = np.frombuffer(buf[:frame], dtype="<u2").reshape(height, width, 3)
            frames.append(a.astype(np.float64) / 65535.0)
    return frames


# ---------------------------------------------------------------------------
# Mesure


def _center_weights(h: int, w: int) -> np.ndarray:
    """Le centre de l'image compte plus que les bords : c'est la que se trouve
    le sujet, et les bords portent souvent ciel ou vignettage."""
    y = np.linspace(-1, 1, h)[:, None]
    x = np.linspace(-1, 1, w)[None, :]
    return np.exp(-(x**2 + y**2) / (2 * 0.55**2))


def _weighted_quantile(v: np.ndarray, w: np.ndarray, q: float) -> float:
    order = np.argsort(v)
    cw = np.cumsum(w[order])
    if cw[-1] <= 0:
        return float(np.quantile(v, q))
    i = min(int(np.searchsorted(cw, cw[-1] * q)), v.size - 1)
    return float(v[order][i])


def _weighted_median(v: np.ndarray, w: np.ndarray) -> float:
    return _weighted_quantile(v, w, 0.5)


def _norm_gains(g: np.ndarray) -> np.ndarray:
    g = np.clip(g, 1.0 / MAX_GAIN, MAX_GAIN)
    return g / float(tf.luma709(g))


def solve_balance(
    frames: list[np.ndarray], it: InputTransform, *, strength: float = 0.6,
) -> tuple[Balance, dict]:
    """Calcule la correction sur des images encodees. Retourne (balance, details).

    Separee de l'echantillonnage pour etre testable sans video.
    """
    if not frames:
        return Balance(), {"raison": "aucune image"}
    code = np.concatenate([f.reshape(-1, 3) for f in frames])
    weights = np.concatenate([_center_weights(*f.shape[:2]).reshape(-1) for f in frames])
    # 40 000 pixels suffisent largement a une mediane et a une moyenne ; la
    # bisection d'exposition repasse une vingtaine de fois dans la LUT.
    step = max(1, code.shape[0] // 40000)
    code, weights = code[::step], weights[::step]

    base = render_clip(it, code, None)
    Y = tf.luma709(base)
    _, sat = _hue_sat(base)

    # --- balance des blancs : « gray world » sur les tons moyens peu satures
    usable = (Y > 0.12) & (Y < 0.85) & (np.max(base, axis=-1) < 0.97)
    details: dict = {}
    gains = np.ones(3)
    k_conf = 0.0
    if usable.sum() > 200:
        thr = np.quantile(sat[usable], 0.35)
        cand = usable & (sat <= thr)
        cand_chroma = float(np.average(sat[cand], weights=weights[cand]))
        # Si meme les pixels les plus gris sont nettement colores, il n'y a
        # pas de neutre dans l'image (mur ocre, foret) : on ne corrige presque
        # rien, plutot que de « blanchir » la couleur du lieu.
        k_conf = 1.0 - float(tf.smoothstep(0.14, 0.40, cand_chroma))
        full = np.ones(3)
        for _ in range(4):
            out = render_clip(it, code[cand], Balance(tuple(full), 0.0))
            lin = tf.display_to_linear(out)
            m = np.average(lin, axis=0, weights=weights[cand])
            target = float(tf.luma709(m))
            full = _norm_gains(full * (target / np.maximum(m, 1e-6)) ** 0.8)
        # Dominante forte ET image saturee : lumiere voulue (coucher de
        # soleil, heure bleue, neons) → on garde l'ambiance.
        lin_all = tf.display_to_linear(base)
        mean_all = np.average(lin_all, axis=0, weights=weights)
        warmth = float(np.log2(max(mean_all[0], 1e-6) / max(mean_all[2], 1e-6)))
        sat_med = _weighted_median(sat, weights)
        mood = float(tf.smoothstep(0.45, 1.3, abs(warmth)) * tf.smoothstep(0.15, 0.35, sat_med))
        k_mood = 1.0 - 0.85 * mood
        k = float(np.clip(strength, 0.0, 1.0)) * k_conf * k_mood
        gains = _norm_gains(np.power(full, k))
        details.update(gris_complet=[round(float(v), 4) for v in full],
                       confiance_neutres=round(k_conf, 3), dominante=round(warmth, 3),
                       ambiance=round(mood, 3), force=round(k, 3))

    # --- exposition : mediane ponderee vers TARGET_MID (bisection)
    def median_for(e: float) -> float:
        out = render_clip(it, code, Balance(tuple(gains), e))
        return _weighted_median(tf.luma709(out), weights)

    m0 = median_for(0.0)
    lo, hi = -MAX_EXPOSURE / EXPOSURE_SHARE, MAX_EXPOSURE / EXPOSURE_SHARE
    if median_for(lo) > TARGET_MID:
        e_full = lo
    elif median_for(hi) < TARGET_MID:
        e_full = hi
    else:
        for _ in range(18):
            mid = (lo + hi) / 2
            if median_for(mid) < TARGET_MID:
                lo = mid
            else:
                hi = mid
        e_full = (lo + hi) / 2
    exposure = float(np.clip(e_full * EXPOSURE_SHARE, -MAX_EXPOSURE, MAX_EXPOSURE))

    # Eclaircir un interieur sombre ne doit pas bruler la fenetre : on borne
    # l'exposition positive pour que les hautes lumieres utiles (centile 99)
    # ne depassent pas HIGHLIGHT_CAP — sauf si elles y etaient deja.
    if exposure > 0:
        def p99(e: float) -> float:
            out = render_clip(it, code, Balance(tuple(gains), e))
            return _weighted_quantile(tf.luma709(out), weights, 0.99)

        cap = max(HIGHLIGHT_CAP, p99(0.0))
        if p99(exposure) > cap:
            lo, hi = 0.0, exposure
            for _ in range(14):
                mid = (lo + hi) / 2
                if p99(mid) > cap:
                    hi = mid
                else:
                    lo = mid
            details["exposition_bornee_par_hautes_lumieres"] = round(exposure, 3)
            exposure = lo
    details.update(mediane_avant=round(m0, 4), exposition_pleine=round(e_full, 3))
    return Balance(tuple(round(float(g), 6) for g in gains), round(exposure, 4)), details


def _hue_sat(rgb: np.ndarray):
    from .look import rgb_to_hue_sat

    return rgb_to_hue_sat(np.clip(rgb, 0.0, 1.0))


def measure_balance(
    path: str | os.PathLike, start_s: float, end_s: float, *, profile: str,
    camera_model: str | None = None, luts_dir: str | os.PathLike | None = None,
    samples: int = 6, strength: float = 0.6,
) -> Balance:
    """Mesure la correction d'un plan [start_s, end_s] d'un rush.

    Echantillonne `samples` images (rgb48le, 320x180), les fait passer par la
    transformation d'entree, puis calcule exposition et balance des blancs
    (voir solve_balance). En cas d'echec de lecture : correction neutre.
    """
    it = build_input(profile, camera_model, luts_dir)
    frames = sample_frames(Path(path), start_s, end_s, samples=samples)
    balance, _ = solve_balance(frames, it, strength=strength)
    return balance
