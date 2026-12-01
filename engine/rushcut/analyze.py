"""Analyse d'image d'un rush : decoupage en plans et mesures de qualite.

Un seul passage de decodage produit tout :

  * la detection des plans, par difference de contenu entre images ;
  * la nettete, par variance du laplacien ;
  * le mouvement de camera et le tremblement, par correlation de phase entre
    images consecutives — le mouvement est le deplacement median (un panoramique
    propre en a beaucoup), le tremblement est la secousse de ce deplacement
    (un panoramique propre n'en a aucune). Les confondre ferait rejeter tous
    les beaux mouvements de drone ;
  * l'exposition, par histogramme (pixels brules, pixels bouches) ;
  * une empreinte perceptuelle par plan, pour la detection de doublons ;
  * la detection d'un profil log, que les metadonnees ne declarent pas.

Les images sont decodees en 480x270 : suffisant pour toutes ces mesures, et
assez leger pour traiter 200 Go de rushs sans saturer le disque.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .config import Settings
from .ffmpeg import read_frames
from .probe import RushMeta


@dataclass
class FrameMetrics:
    """Mesures accumulees image par image, en tableaux paralleles."""

    sharpness: list[float] = field(default_factory=list)
    content_delta: list[float] = field(default_factory=list)
    shift: list[float] = field(default_factory=list)   # deplacement, en fraction de largeur
    luma_mean: list[float] = field(default_factory=list)
    luma_std: list[float] = field(default_factory=list)
    clip_high: list[float] = field(default_factory=list)
    clip_low: list[float] = field(default_factory=list)
    sat_mean: list[float] = field(default_factory=list)
    edge_spread: list[float] = field(default_factory=list)
    colorfulness: list[float] = field(default_factory=list)
    hashes: list[np.ndarray] = field(default_factory=list)  # 32x32 gris, pour le phash
    # Pour la detection de profil (voir rushcut.color.profiles), en niveaux 8 bits :
    luma_low: list[float] = field(default_factory=list)   # percentile 0,5 % de luma
    rgb_peak: list[float] = field(default_factory=list)   # percentile 99,9 % du max RGB
    peak_pile: list[float] = field(default_factory=list)  # part de pixels a moins de 3 niveaux du pic

    def __len__(self) -> int:
        return len(self.sharpness)


@dataclass
class ShotWindow:
    """Un plan detecte, avec ses mesures agregees."""

    idx: int
    start_s: float
    end_s: float
    sharpness: float
    stability: float
    exposure: float
    composition: float
    motion: float
    shake_raw: float
    clip_high: float
    clip_low: float
    luma_mean: float
    luma_std: float
    phash: str
    flags: list[str]
    # Fenetres exploitables a l'interieur du plan : debut / fin de prise
    # retires, duree plafonnee, placees la ou l'image est la meilleure. Une
    # longue prise continue en fournit plusieurs, par ordre chronologique.
    windows: list[tuple[float, float]] = field(default_factory=list)

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s

    @property
    def best_start_s(self) -> float:
        return self.windows[0][0] if self.windows else self.start_s

    @property
    def best_end_s(self) -> float:
        return self.windows[0][1] if self.windows else self.start_s

    @property
    def best_duration_s(self) -> float:
        """Duree de la plus longue fenetre retenue.

        C'est elle qui decide si le plan est exploitable : un plan dont aucune
        fenetre n'atteint la duree minimale est rejete.
        """
        return max((e - s for s, e in self.windows), default=0.0)

    @property
    def kept_duration_s(self) -> float:
        return sum(e - s for s, e in self.windows)


@dataclass
class Analysis:
    """Resultat complet de l'analyse d'un rush."""

    shots: list[ShotWindow]
    n_frames: int
    is_log: bool
    color_profile: str          # "rec709" | "dlog" | "dlog_m" | "hlg" | "pq"
    thumb_at_s: float
    color_confidence: str = "basse"
    color_reasons: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Mesures par image


def _hann(shape: tuple[int, int]) -> np.ndarray:
    """Fenetre de Hann 2D : evite que les bords de l'image ne polluent la
    correlation de phase (un bord franc se comporte comme un faux motif)."""
    h, w = shape
    return np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)


def _edge_spread(gray: np.ndarray) -> float:
    """Repartition de l'energie de contours sur une grille 3x3, normalisee 0..1.

    Proxy de composition, pas une analyse esthetique : une image uniformement
    plate (ciel, mur, image floue) tombe vers 0, une image dont le sujet
    occupe une partie du cadre monte vers 1. Une image ou tout est concentre
    dans un seul coin est penalisee.
    """
    sob = cv2.Sobel(gray, cv2.CV_32F, 1, 1, ksize=3)
    energy = np.abs(sob)
    h, w = energy.shape
    cells = np.array(
        [
            energy[y : y + h // 3, x : x + w // 3].mean()
            for y in range(0, h - h // 3 + 1, h // 3)
            for x in range(0, w - w // 3 + 1, w // 3)
        ][:9],
        dtype=np.float64,
    )
    total = cells.sum()
    if total <= 1e-6:
        return 0.0
    p = cells / total
    # Entropie normalisee : 1 = energie bien repartie, 0 = tout dans une cellule.
    nz = p[p > 0]
    return float(-(nz * np.log(nz)).sum() / math.log(9))


def _colorfulness(rgb: np.ndarray) -> float:
    """Indice de Hasler-Susstrunk, 0..~110. Separe une image riche d'une image
    delavee (brume, log non etalonne, sous-exposition)."""
    r, g, b = (rgb[:, :, i].astype(np.float32) for i in range(3))
    rg = r - g
    yb = 0.5 * (r + g) - b
    return float(
        math.hypot(rg.std(), yb.std()) + 0.3 * math.hypot(rg.mean(), yb.mean())
    )


def _phash(gray32: np.ndarray) -> str:
    """Empreinte perceptuelle 64 bits par DCT, resistante au recadrage leger,
    au changement d'exposition et au reencodage."""
    dct = cv2.dct(gray32.astype(np.float32))
    block = dct[:8, :8].copy()
    block[0, 0] = 0.0  # la composante continue ne porte que la luminosite moyenne
    med = np.median(block)
    bits = (block > med).flatten()
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return f"{value:016x}"


def collect_metrics(path: Path, settings: Settings) -> FrameMetrics:
    """Decode le rush une fois et accumule toutes les mesures par image."""
    stream = read_frames(
        path,
        fps=settings.analysis_fps,
        width=settings.analysis_width,
        height=settings.analysis_height,
        hwaccel=settings.hwaccel,
    )
    m = FrameMetrics()
    win = _hann((settings.analysis_height, settings.analysis_width))
    prev_gray_f: np.ndarray | None = None
    prev_hsv: np.ndarray | None = None

    for rgb in stream.frames:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        gray_f = gray.astype(np.float32)

        m.sharpness.append(float(cv2.Laplacian(gray, cv2.CV_64F).var()))
        m.luma_mean.append(float(gray.mean()))
        m.luma_std.append(float(gray.std()))
        n = gray.size
        m.clip_high.append(float(np.count_nonzero(gray >= 250)) / n)
        m.clip_low.append(float(np.count_nonzero(gray <= 5)) / n)
        m.sat_mean.append(float(hsv[:, :, 1].mean()))
        m.edge_spread.append(_edge_spread(gray))
        m.colorfulness.append(_colorfulness(rgb))
        m.hashes.append(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA))
        # Plafond des hautes lumieres : en D-Log le capteur sature vers
        # 215/255, et les pixels satures s'empilent juste sous ce plafond.
        chan_max = rgb.max(axis=2)
        peak = float(np.percentile(chan_max, 99.9))
        m.luma_low.append(float(np.percentile(gray, 0.5)))
        m.rgb_peak.append(peak)
        m.peak_pile.append(float(np.count_nonzero(chan_max >= peak - 3.0)) / n)

        if prev_hsv is None:
            m.content_delta.append(0.0)
            m.shift.append(0.0)
        else:
            # Difference de contenu : moyenne des ecarts absolus sur H, S, V.
            # C'est la mesure qui detecte un changement de plan.
            delta = np.abs(hsv.astype(np.int16) - prev_hsv.astype(np.int16))
            m.content_delta.append(float(delta.mean()))
            # Deplacement global entre les deux images.
            (dx, dy), _ = cv2.phaseCorrelate(prev_gray_f, gray_f, win)
            m.shift.append(math.hypot(dx, dy) / settings.analysis_width)

        prev_gray_f = gray_f
        prev_hsv = hsv

    return m


# ---------------------------------------------------------------------------
# Decoupage en plans


def detect_cuts(m: FrameMetrics, settings: Settings) -> list[int]:
    """Indices d'images ou commence un nouveau plan (le premier est toujours 0).

    Le seuil est adaptatif : un rush tres agite a une difference de contenu de
    base elevee, et un seuil fixe le decouperait en confettis. On exige donc
    d'etre a la fois au-dessus du seuil absolu et nettement au-dessus du bruit
    de fond du rush.
    """
    if len(m) < 2:
        return [0]
    deltas = np.asarray(m.content_delta, dtype=np.float64)
    baseline = float(np.median(deltas))
    spread = float(np.median(np.abs(deltas - baseline))) or 1e-6
    adaptive = baseline + 6.0 * spread
    threshold = max(settings.shot_threshold, adaptive)

    min_gap = max(2, int(round(settings.shot_min_duration_s * settings.analysis_fps)))
    cuts = [0]
    for i in range(1, len(deltas)):
        if deltas[i] >= threshold and i - cuts[-1] >= min_gap:
            cuts.append(i)
    return cuts


def _normalize_sharpness(values: np.ndarray) -> float:
    """Ramene la variance du laplacien sur une echelle 0..100 lisible.

    La variance brute depend du contenu et peut aller de 5 a 3000. On utilise
    une compression logarithmique calee pour qu'un plan net tourne autour de
    70-90 et un plan franchement flou sous 25.
    """
    v = float(np.percentile(values, 75)) if values.size else 0.0
    return float(np.clip(28.0 * math.log10(1.0 + v), 0.0, 100.0))


def _frame_quality(m: FrameMetrics, start: int, end: int) -> np.ndarray:
    """Qualite image par image sur un intervalle, pour choisir la fenetre a garder.

    Volontairement grossier mais local : seule la forme relative de la courbe
    compte, puisqu'on cherche seulement ou se trouve le meilleur passage.
    """
    sl = slice(start, end)
    sharp = np.asarray(m.sharpness[sl], dtype=np.float64)
    q = 28.0 * np.log10(1.0 + np.maximum(sharp, 0.0))
    shift = np.asarray(m.shift[sl], dtype=np.float64)
    if shift.size >= 2:
        jerk = np.concatenate([[0.0], np.abs(np.diff(shift))])
        q -= np.clip(jerk * 600.0, 0.0, 45.0)
    q -= np.clip(np.asarray(m.clip_high[sl]) * 150.0, 0.0, 30.0)
    q -= np.clip(np.asarray(m.clip_low[sl]) * 150.0, 0.0, 30.0)
    return q


def _best_window(
    quality: np.ndarray, length: int
) -> tuple[int, int]:
    """Fenetre de `length` images maximisant la qualite moyenne (somme glissante)."""
    n = quality.size
    if length >= n:
        return 0, n
    cumulative = np.concatenate([[0.0], np.cumsum(quality)])
    sums = cumulative[length:] - cumulative[:-length]
    best = int(np.argmax(sums))
    return best, best + length


def _best_windows(
    quality: np.ndarray, length: int, count: int, gap: int
) -> list[tuple[int, int]]:
    """Les `count` meilleures fenetres disjointes, par choix glouton.

    On prend la meilleure fenetre, on la retire du candidat (elle et un
    intervalle de garde de part et d'autre), puis on recommence. C'est ce qui
    permet d'extraire plusieurs bons moments d'une longue prise continue au
    lieu d'un seul : une prise de 3 minutes contient plusieurs plans
    exploitables, meme s'il n'y a aucune coupe dedans.
    """
    n = quality.size
    if length >= n or count <= 1:
        return [_best_window(quality, length)]

    remaining = quality.astype(np.float64).copy()
    taken: list[tuple[int, int]] = []
    # Les zones deja prises sont neutralisees avec une valeur tres basse, ce
    # qui les rend inchoisissables sans compliquer l'indexation.
    blocked = float(remaining.min() - 1e6)

    for _ in range(count):
        cumulative = np.concatenate([[0.0], np.cumsum(remaining)])
        sums = cumulative[length:] - cumulative[:-length]
        if sums.size == 0:
            break
        start = int(np.argmax(sums))
        if sums[start] <= blocked * length / 2:  # il ne reste que du bloque
            break
        taken.append((start, start + length))
        lo = max(0, start - gap)
        hi = min(n, start + length + gap)
        remaining[lo:hi] = blocked

    taken.sort()
    return taken or [_best_window(quality, length)]


def _aggregate(
    m: FrameMetrics,
    start: int,
    end: int,
    settings: Settings,
    is_log: bool,
    *,
    is_first: bool = False,
    is_last: bool = False,
    is_slowmo: bool = False,
) -> ShotWindow | None:
    """Agrege les mesures d'un intervalle d'images en un plan."""
    if end - start < 1:
        return None
    sl = slice(start, end)
    sharp = np.asarray(m.sharpness[sl])
    shift = np.asarray(m.shift[sl])
    clip_hi = float(np.mean(m.clip_high[sl]))
    clip_lo = float(np.mean(m.clip_low[sl]))
    luma = float(np.mean(m.luma_mean[sl]))
    luma_sd = float(np.mean(m.luma_std[sl]))

    sharpness = _normalize_sharpness(sharp)

    # Mouvement : deplacement median, ramene sur 0..100. Un panoramique ample
    # deplace environ 1 a 3 % de la largeur par image a 8 i/s.
    motion_raw = float(np.median(shift)) if shift.size else 0.0
    motion = float(np.clip(motion_raw * 2500.0, 0.0, 100.0))

    # Tremblement : variation du deplacement d'une image a l'autre. Un
    # mouvement regulier a une derivee quasi nulle meme s'il est rapide.
    if shift.size >= 3:
        jerk = np.abs(np.diff(shift))
        shake_raw = float(np.percentile(jerk, 80))
    else:
        shake_raw = 0.0
    stability = float(np.clip(100.0 - shake_raw / settings.sev.shake_max * 60.0, 0.0, 100.0))

    # Exposition : on penalise le clipping et on vise une luminance moyenne
    # autour de 112/255. En log, l'image est volontairement plate et terne :
    # la juger comme du Rec.709 rejetterait de tres bons plans.
    target = 95.0 if is_log else 112.0
    tolerance = 70.0 if is_log else 55.0
    off = abs(luma - target) / tolerance
    exposure = 100.0
    exposure -= min(off, 1.0) * 45.0
    exposure -= min(clip_hi / max(settings.sev.clipping_max, 1e-6), 1.0) * 35.0
    exposure -= min(clip_lo / max(settings.sev.dark_max, 1e-6), 1.0) * 30.0
    exposure = float(np.clip(exposure, 0.0, 100.0))

    # Composition : repartition des contours + richesse de couleur.
    spread = float(np.mean(m.edge_spread[sl]))
    color = float(np.mean(m.colorfulness[sl]))
    color_norm = float(np.clip(color / (30.0 if is_log else 45.0), 0.0, 1.0))
    composition = float(np.clip(70.0 * spread + 30.0 * color_norm, 0.0, 100.0))

    # Empreinte sur l'image la plus nette du plan : la plus representative,
    # et la plus stable d'un encodage a l'autre.
    best = start + int(np.argmax(sharp)) if sharp.size else start
    phash = _phash(m.hashes[best])

    flags: list[str] = []
    if sharpness < settings.sev.sharpness_min:
        flags.append("flou")
    if shake_raw > settings.sev.shake_max:
        flags.append("tremble")
    if clip_hi > settings.sev.clipping_max:
        flags.append("surexpose")
    if clip_lo > settings.sev.dark_max:
        flags.append("sousexpose")
    # Objectif masque / camera rangee en train de filmer : tres sombre et
    # quasiment sans structure.
    if luma < 22.0 and luma_sd < 14.0:
        flags.append("objectif_masque")
    if luma > 235.0 and luma_sd < 14.0:
        flags.append("image_blanche")

    fps = settings.analysis_fps

    # --- Fenetre exploitable ------------------------------------------------
    # Le debut et la fin de prise (appui sur REC) ne sont retires qu'aux
    # extremites du rush, pas a chaque changement de plan interne.
    head = int(round(settings.trim_rec_head_s * fps)) if is_first else 0
    tail = int(round(settings.trim_rec_tail_s * fps)) if is_last else 0
    u_start, u_end = start + head, end - tail
    if u_end - u_start < 1:  # plan entierement mange par le rognage
        u_start, u_end = start, end
        flags.append("trop_court")

    usable = u_end - u_start
    if is_slowmo and settings.keep_slowmo_whole:
        # Un plan 50p est garde entier : c'est la matiere du ralenti, et le
        # couper reviendrait a jeter la moitie du mouvement.
        windows = [(u_start, u_end)]
    else:
        target = min(int(round(settings.segment_max_duration_s * fps)), usable)
        # Un segment par tranche de `segment_every_s` de matiere, plafonne.
        count = max(
            1,
            min(
                settings.max_segments_per_shot,
                int(usable / fps // settings.segment_every_s),
            ),
        )
        quality = _frame_quality(m, u_start, u_end)
        windows = [
            (u_start + a, u_start + b)
            for a, b in _best_windows(
                quality,
                target,
                count,
                gap=int(round(settings.segment_gap_s * fps)),
            )
        ]

    if max((e - s for s, e in windows), default=0) / fps < settings.segment_min_duration_s:
        flags.append("trop_court")

    return ShotWindow(
        idx=0,  # renumerote par l'appelant
        start_s=start / fps,
        end_s=end / fps,
        windows=[(s / fps, e / fps) for s, e in windows],
        sharpness=round(sharpness, 2),
        stability=round(stability, 2),
        exposure=round(exposure, 2),
        composition=round(composition, 2),
        motion=round(motion, 2),
        shake_raw=round(shake_raw, 6),
        clip_high=round(clip_hi, 5),
        clip_low=round(clip_lo, 5),
        luma_mean=round(luma, 2),
        luma_std=round(luma_sd, 2),
        phash=phash,
        flags=flags,
    )


def detect_log_profile(m: FrameMetrics, meta: RushMeta | None = None) -> bool:
    """Alias retrocompatible : le rush est-il en log ?

    Avec les metadonnees, delegue a `rushcut.color.detect_profile` (regles
    completes : 8 bits, camera DJI, plafond des hautes lumieres). Sans elles,
    juge sur l'histogramme seul — noirs leves, contraste plat, saturation
    basse, pas de blancs brules, et plafond sous 225/255 si mesure.
    """
    from .color.profiles import detect_profile, legacy_log_signature

    if meta is not None:
        return detect_profile(meta, m).is_log
    return legacy_log_signature(m)


def analyze_rush(path: Path, meta: RushMeta, settings: Settings) -> Analysis:
    """Analyse complete d'un rush : plans, mesures, profil colorimetrique."""
    from .color.profiles import detect_profile

    m = collect_metrics(path, settings)
    if len(m) == 0:
        raise RuntimeError(f"aucune image decodable dans {path.name}")

    guess = detect_profile(meta, m)
    is_log = guess.is_log
    color_profile = guess.profile

    cuts = detect_cuts(m, settings)
    bounds = list(zip(cuts, cuts[1:] + [len(m)]))

    shots: list[ShotWindow] = []
    for i, (start, end) in enumerate(bounds):
        shot = _aggregate(
            m, start, end, settings, is_log,
            is_first=(i == 0),
            is_last=(i == len(bounds) - 1),
            is_slowmo=meta.is_slowmo,
        )
        if shot is None:
            continue
        shot.idx = len(shots) + 1
        shots.append(shot)

    # La derniere image analysee ne couvre pas forcement toute la duree reelle
    # (fps d'echantillonnage oblige) : on etire le dernier plan jusqu'au bout.
    if shots and meta.duration_s > shots[-1].end_s:
        grown = meta.duration_s - shots[-1].end_s
        shots[-1].end_s = meta.duration_s
        if meta.is_slowmo and settings.keep_slowmo_whole and shots[-1].windows:
            start_s, end_s = shots[-1].windows[-1]
            shots[-1].windows[-1] = (
                start_s,
                end_s + max(0.0, grown - settings.trim_rec_tail_s),
            )

    thumb_at = shots[0].start_s + min(1.0, shots[0].duration_s / 2) if shots else 0.0
    return Analysis(
        shots=shots,
        n_frames=len(m),
        is_log=is_log,
        color_profile=color_profile,
        thumb_at_s=thumb_at,
        color_confidence=guess.confidence,
        color_reasons=list(guess.reasons),
    )


def shot_to_row(shot: ShotWindow) -> dict:
    """Convertit un plan en colonnes de la table `shots`."""
    return {
        "idx": shot.idx,
        "start_s": shot.start_s,
        "end_s": shot.end_s,
        "sharpness": shot.sharpness,
        "stability": shot.stability,
        "exposure": shot.exposure,
        "composition": shot.composition,
        "motion": shot.motion,
        "shake_raw": shot.shake_raw,
        "clip_high": shot.clip_high,
        "clip_low": shot.clip_low,
        "luma_mean": shot.luma_mean,
        "luma_std": shot.luma_std,
        "phash": shot.phash,
        "flags": json.dumps(sorted(set(shot.flags)), ensure_ascii=False),
    }
