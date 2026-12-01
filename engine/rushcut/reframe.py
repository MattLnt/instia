"""Recadrage intelligent d'un plan vers une bande de ratio donne (9:16 surtout).

Passer un plan 16:9 en 9:16 ne garde qu'une bande verticale d'environ 32 % de
la largeur. Prendre le centre betement coupe la moitie des sujets : la
personne au telephone sur le bord, le charmeur de serpents assis a droite. On
cherche donc, sur quelques images basse resolution du plan, ou se trouve
l'interet, puis on en deduit un cadrage fixe ou un panoramique lent et lineaire.

Une carte d'interet par image, somme de distributions normalisees :

  * **visages** (poids fort) : Haar si OpenCV le fournit (OpenCV 4), sinon le
    detecteur YuNet de OpenCV 5 s'il trouve son modele ONNX. OpenCV 5 headless
    ne livre plus ni cascades Haar ni HOG : sans modele, on s'en passe et on
    s'appuie sur le reste plutot que d'echouer ;
  * **saillance spectrale residuelle** (Hou & Zhang 2007), en numpy : ce qui
    se detache statistiquement du « spectre moyen » d'une image naturelle ;
  * **mouvement local** : difference entre images successives *apres*
    compensation du mouvement global de camera. Ce qui bouge independamment
    de la camera (passant, scooter, oiseau) est interessant ; un panoramique
    de drone ne l'est pas en soi ;
  * un **biais central** large, pour rester au centre quand rien ne ressort.

Plutot qu'un argmax bruite ou un barycentre (que deux sujets aux deux bords
tirent vers le vide du milieu), on cherche la position de la *fenetre de
recadrage elle-meme* qui contient le plus d'interet — c'est exactement la
question posee — puis on affine par le barycentre a l'interieur de cette
fenetre. La concentration obtenue (masse dans la fenetre rapportee a ce
qu'une carte uniforme y mettrait) donne la confiance.

Dans le temps : regression lineaire robuste et ponderee des centres, ce qui
lisse et donne directement le debut et la fin du panoramique. Zone morte,
vitesse plafonnee et retour progressif au centre quand la confiance est
faible evitent l'effet « camera qui chasse ». Les grands paysages de drone,
sans sujet net, ont une carte diffuse : ils restent centres et stables.
"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from .ffmpeg import read_frames

# --- Reglages -----------------------------------------------------------------

ANALYSIS_LONG_SIDE = 640   # images decodees : assez pour un visage de ~20 px
MAP_LONG_SIDE = 160        # cartes d'interet : la recherche de fenetre y est rapide
DEAD_ZONE = 0.04           # en dessous, le panoramique n'est qu'une derive : plan fixe
MAX_PAN_SPEED = 0.12       # fraction de la dimension source par seconde
CONF_CENTER = 0.2          # sous cette confiance, on reste au centre
CONF_FULL = 0.55           # au-dessus, on suit pleinement ; entre les deux, on amortit

W_FACE = 4.0
W_SALIENCY = 1.0
W_MOTION = 2.0
W_BIAS = 0.35
MOTION_ENERGY_REF = 0.5    # energie moyenne (niveaux/pixel) d'un mouvement franc

# Emplacements du modele YuNet (OpenCV 5), le premier present gagne.
YUNET_NAME = "face_detection_yunet_2023mar.onnx"


@dataclass
class Framing:
    """Cadrage d'un plan : centre de la fenetre au debut et a la fin.

    Coordonnees normalisees 0..1 sur la source *apres autorotation*. Entre
    debut et fin, le rendu fait un panoramique lineaire adouci (smoothstep).
    """

    cx0: float
    cx1: float
    cy0: float
    cy1: float
    confidence: float
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Framing":
        return cls(
            cx0=float(d.get("cx0", 0.5)),
            cx1=float(d.get("cx1", d.get("cx0", 0.5))),
            cy0=float(d.get("cy0", 0.5)),
            cy1=float(d.get("cy1", d.get("cy0", 0.5))),
            confidence=float(d.get("confidence", 0.0)),
            reason=str(d.get("reason", "")),
        )

    @classmethod
    def center(cls, reason: str = "centre (rien de saillant)", confidence: float = 0.0) -> "Framing":
        return cls(0.5, 0.5, 0.5, 0.5, confidence, reason)


# --- Geometrie de la fenetre --------------------------------------------------


def _even_floor(v: float) -> int:
    return max(2, int(v) // 2 * 2)


def crop_window(
    framing: Framing, src_w: int, src_h: int, out_aspect: float, zoom: float = 1.0
) -> tuple[int, int]:
    """Taille (w, h) de la fenetre de recadrage dans la source, en pixels pairs.

    La plus grande fenetre au ratio demande qui tienne dans l'image, divisee
    par `zoom` (>= 1). Le cadrage n'influe pas sur la taille : il est la pour
    garder une signature stable si un zoom adaptatif s'y ajoute un jour.
    """
    del framing
    zoom = max(float(zoom), 1.0)
    if src_w / src_h > out_aspect:
        h = src_h
        w = h * out_aspect
    else:
        w = src_w
        h = w / out_aspect
    w, h = w / zoom, h / zoom
    return min(_even_floor(w), src_w // 2 * 2), min(_even_floor(h), src_h // 2 * 2)


def _window_fraction(src_w: int, src_h: int, out_aspect: float) -> tuple[float, float]:
    w, h = crop_window(Framing.center(), src_w, src_h, out_aspect)
    return w / src_w, h / src_h


def _clamp_center(c: float, frac: float) -> float:
    """Borne un centre pour que la fenetre de largeur `frac` reste dans l'image."""
    if frac >= 1.0:
        return 0.5
    return float(min(max(c, frac / 2), 1 - frac / 2))


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


def _axis_expr(c0: float, c1: float, size: int, win: int, duration_s: float) -> str:
    """Expression FFmpeg de la position (coin haut-gauche) sur un axe.

    Panoramique de c0 a c1 avec un smoothstep (depart et arrivee en douceur,
    pas d'a-coup a la coupe), borne dans [0, size - win] par securite.
    """
    span = size - win
    p0 = min(max(c0 * size - win / 2, 0.0), span)
    p1 = min(max(c1 * size - win / 2, 0.0), span)
    if span <= 0:
        return "0"
    if abs(p1 - p0) < 1.0 or duration_s <= 0:
        return _fmt(round((p0 + p1) / 2))
    u = f"clip(t/{duration_s:.3f},0,1)"
    return f"'clip({_fmt(p0)}+({_fmt(p1 - p0)})*{u}*{u}*(3-2*{u}),0,{span})'"


def crop_filter(
    framing: Framing, src_w: int, src_h: int, out_aspect: float, duration_s: float
) -> str:
    """Filtre FFmpeg `crop=W:H:X:Y` suivant le cadrage, X et Y fonctions de `t`.

    `t` est le temps depuis le debut du plan (deja trime, setpts=PTS-STARTPTS).
    Si un ralenti dilate le temps, passer la duree *apres* ralenti. Les
    expressions sont entre apostrophes (elles contiennent des virgules) et
    s'inserent telles quelles dans un filter_complex.
    """
    w, h = crop_window(framing, src_w, src_h, out_aspect)
    x = _axis_expr(framing.cx0, framing.cx1, src_w, w, duration_s)
    y = _axis_expr(framing.cy0, framing.cy1, src_h, h, duration_s)
    return f"crop={w}:{h}:{x}:{y}"


# --- Detecteurs ---------------------------------------------------------------


class _FaceDetector:
    """Visages, avec ce que l'installation d'OpenCV permet.

    OpenCV 4 : cascades Haar (face + profil). OpenCV 5 : YuNet, si le modele
    ONNX est trouve (variable RUSHCUT_FACE_MODEL, ou ~/.rushcut/models/).
    Sinon, aucun visage n'est detecte et l'analyse continue sans.
    """

    def __init__(self) -> None:
        self.kind = "aucun"
        self._haar: list = []
        self._yunet = None
        if hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "data"):
            for name in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
                p = Path(cv2.data.haarcascades) / name
                if p.is_file():
                    c = cv2.CascadeClassifier(str(p))
                    if not c.empty():
                        self._haar.append(c)
            if self._haar:
                self.kind = "haar"
                return
        model = _yunet_model()
        if model is not None and hasattr(cv2, "FaceDetectorYN"):
            try:
                self._yunet = cv2.FaceDetectorYN.create(str(model), "", (320, 320), 0.75, 0.3, 50)
                self.kind = "yunet"
            except cv2.error:
                self._yunet = None

    def detect(self, rgb: np.ndarray) -> list[tuple[float, float, float, float, float]]:
        """Retourne des (x, y, w, h, score) en pixels de l'image donnee."""
        h, w = rgb.shape[:2]
        out: list[tuple[float, float, float, float, float]] = []
        if self._yunet is not None:
            self._yunet.setInputSize((w, h))
            _, faces = self._yunet.detect(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
            if faces is not None:
                for f in faces:
                    out.append((float(f[0]), float(f[1]), float(f[2]), float(f[3]), float(f[-1])))
        elif self._haar:
            gray = cv2.equalizeHist(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
            for c in self._haar:
                for (x, y, fw, fh) in c.detectMultiScale(gray, 1.1, 6, minSize=(20, 20)):
                    out.append((float(x), float(y), float(fw), float(fh), 0.8))
        return out


def _yunet_model() -> Path | None:
    candidates = []
    env = os.environ.get("RUSHCUT_FACE_MODEL")
    if env:
        candidates.append(Path(env))
    candidates.append(Path.home() / ".rushcut" / "models" / YUNET_NAME)
    for c in candidates:
        if c.is_file():
            return c
    return None


@lru_cache(maxsize=1)
def _face_detector() -> _FaceDetector:
    return _FaceDetector()


# --- Cartes d'interet ---------------------------------------------------------


def _normalize(m: np.ndarray) -> np.ndarray | None:
    """Ramene une carte a une distribution (somme 1), ou None si elle est vide."""
    s = float(m.sum())
    if not math.isfinite(s) or s <= 1e-9:
        return None
    return (m / s).astype(np.float32)


def _above_percentile(m: np.ndarray, q: float) -> np.ndarray:
    """Ne garde que ce qui depasse le q-ieme centile : on retire le plancher de
    bruit, sinon une saillance diffuse pese autant qu'un vrai sujet."""
    return np.maximum(m - np.percentile(m, q), 0.0)


def spectral_residual(gray: np.ndarray, out_shape: tuple[int, int]) -> np.ndarray:
    """Saillance spectrale residuelle (Hou & Zhang, 2007).

    Le log-spectre d'amplitude des images naturelles suit une courbe lisse ;
    ce qui s'en ecarte (le residu) correspond a ce qui « surprend » dans
    l'image. On le calcule sur une vignette de 64 px de large, comme l'article.
    """
    h, w = gray.shape
    sw = 64
    sh = max(8, round(sw * h / w))
    small = cv2.resize(gray.astype(np.float32), (sw, sh), interpolation=cv2.INTER_AREA)
    spec = np.fft.fft2(small)
    log_amp = np.log(np.abs(spec) + 1e-6)
    phase = np.angle(spec)
    residual = log_amp - cv2.blur(log_amp.astype(np.float32), (3, 3))
    sal = np.abs(np.fft.ifft2(np.exp(residual + 1j * phase))) ** 2
    sal = cv2.GaussianBlur(sal.astype(np.float32), (0, 0), 2.5)
    return cv2.resize(sal, (out_shape[1], out_shape[0]), interpolation=cv2.INTER_LINEAR)


def _global_shift(prev: np.ndarray, cur: np.ndarray) -> tuple[float, float]:
    """Mouvement global de camera : flux optique median.

    Pas de correlation de phase ici : sur un fond uniforme, son pic suit le
    seul objet qui bouge, et la compensation effacerait justement le sujet.
    Le median du flux, lui, suit la majorite des pixels, donc le decor.
    """
    flow = cv2.calcOpticalFlowFarneback(prev, cur, None, 0.5, 3, 15, 3, 5, 1.2, 0)
    return float(np.median(flow[..., 0])), float(np.median(flow[..., 1]))


def _motion_map(prev: np.ndarray, cur: np.ndarray) -> np.ndarray:
    """Difference apres compensation du mouvement global, bords exclus."""
    dx, dy = _global_shift(prev, cur)
    m = np.float32([[1, 0, dx], [0, 1, dy]])
    h, w = cur.shape
    warped = cv2.warpAffine(prev, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    diff = cv2.absdiff(cur, warped).astype(np.float32)
    diff = cv2.GaussianBlur(diff, (0, 0), 1.5)
    bx, by = int(abs(dx)) + 3, int(abs(dy)) + 3
    diff[:, :bx] = 0
    diff[:, w - bx:] = 0
    diff[:by, :] = 0
    diff[h - by:, :] = 0
    # Seuil de bruit : compression et grain donnent quelques niveaux partout.
    noise = max(6.0, 3.0 * float(np.median(diff)))
    return np.maximum(diff - noise, 0.0)


def _face_map(faces, scale: float, shape: tuple[int, int]) -> np.ndarray:
    """Un noyau gaussien par visage, decale vers le bas pour inclure le buste."""
    h, w = shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    m = np.zeros(shape, np.float32)
    for (x, y, fw, fh, score) in faces:
        cx = (x + fw / 2) * scale
        cy = (y + fh * 0.9) * scale
        s = max(fw * scale, 1.5)
        m += score * math.sqrt(fw * fh) * np.exp(
            -(((xx - cx) / (1.2 * s)) ** 2 + ((yy - cy) / (1.8 * s)) ** 2) / 2
        )
    return m


@lru_cache(maxsize=8)
def _bias_map(h: int, w: int) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    g = np.exp(-(((xx / w - 0.5) / 0.3) ** 2 + ((yy / h - 0.5) / 0.3) ** 2) / 2)
    return (g / g.sum()).astype(np.float32)


@dataclass
class _FrameReading:
    t: float
    cx: float
    cy: float
    conf: float
    shares: dict


def _best_window(m: np.ndarray, ww: int, wh: int) -> tuple[float, float, float]:
    """Position de la fenetre (ww x wh) contenant le plus de masse.

    Retourne (cx, cy, masse) avec cx, cy normalises, affines par le barycentre
    de la carte a l'interieur de la meilleure fenetre.
    """
    h, w = m.shape
    ii = cv2.integral(m.astype(np.float64))
    sums = ii[wh:, ww:] - ii[:-wh, ww:] - ii[wh:, :-ww] + ii[:-wh, :-ww]
    # Departage des egalites (carte plate) au profit du centre.
    yy, xx = np.mgrid[0:sums.shape[0], 0:sums.shape[1]]
    ccx, ccy = (sums.shape[1] - 1) / 2, (sums.shape[0] - 1) / 2
    tie = -1e-9 * ((xx - ccx) ** 2 + (yy - ccy) ** 2)
    iy, ix = np.unravel_index(int(np.argmax(sums + tie)), sums.shape)
    mass = float(sums[iy, ix])
    sub = m[iy:iy + wh, ix:ix + ww]
    tot = float(sub.sum())
    if tot > 0:
        sy, sx = np.mgrid[0:wh, 0:ww]
        cx = (ix + float((sub * sx).sum()) / tot + 0.5) / w
        cy = (iy + float((sub * sy).sum()) / tot + 0.5) / h
    else:
        cx, cy = (ix + ww / 2) / w, (iy + wh / 2) / h
    return cx, cy, mass


def _analysis_size(src_w: int, src_h: int, long_side: int) -> tuple[int, int]:
    if src_w >= src_h:
        w = long_side
        h = max(2, round(long_side * src_h / src_w / 2) * 2)
    else:
        h = long_side
        w = max(2, round(long_side * src_w / src_h / 2) * 2)
    return w, h


# --- Analyse ------------------------------------------------------------------


def analyze_framing(
    path: Path,
    start_s: float,
    end_s: float,
    *,
    src_w: int,
    src_h: int,
    out_aspect: float,
    samples: int = 8,
) -> Framing:
    """Cherche ou cadrer le plan [start_s, end_s] pour une sortie de ratio `out_aspect`.

    `src_w`/`src_h` sont les dimensions apres autorotation, celles que FFmpeg
    decode — `read_frames` lit les images dans ce meme sens.
    """
    fw, fh = _window_fraction(src_w, src_h, out_aspect)
    if fw >= 0.999 and fh >= 0.999:
        return Framing.center("ratio identique, pas de recadrage", 1.0)

    duration = max(end_s - start_s, 0.1)
    # Environ deux images par echantillon : chaque echantillon a sa voisine
    # pour mesurer le mouvement, sans ecart trop grand pour le flux optique.
    fps = min(max(2.0 * samples / duration, 2.0), 12.0)
    aw, ah = _analysis_size(src_w, src_h, ANALYSIS_LONG_SIDE)
    mw, mh = _analysis_size(src_w, src_h, MAP_LONG_SIDE)
    try:
        stream = read_frames(path, fps=fps, width=aw, height=ah, start_s=start_s, duration_s=duration)
        frames = list(stream.frames)
    except Exception:  # FFmpeg absent ou fichier illisible : on ne bloque pas le montage
        frames = []
    if not frames:
        return Framing.center("centre (lecture impossible)")

    ww = min(mw, max(1, round(fw * mw)))
    wh = min(mh, max(1, round(fh * mh)))
    detector = _face_detector()
    face_every = max(1, len(frames) // max(samples, 1))
    bias = _bias_map(mh, mw)

    readings: list[_FrameReading] = []
    prev_small: np.ndarray | None = None
    for i, rgb in enumerate(frames):
        gray_full = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        small = cv2.resize(gray_full, (mw, mh), interpolation=cv2.INTER_AREA)
        comps: dict[str, tuple[np.ndarray, float]] = {}

        # Saillance, sur une image etiree en contraste : les profils log sont
        # tres plats, sans cet etirement tout parait uniforme. Une image
        # vraiment uniforme (etendue < 8 niveaux) n'a pas de saillance. Les
        # centiles 1 et 99,5 laissent compter un petit sujet sur fond uni.
        lo, hi = np.percentile(small, (1, 99.5))
        if hi - lo >= 8:
            stretched = np.clip((small.astype(np.float32) - lo) / (hi - lo), 0, 1)
            sal = _normalize(_above_percentile(spectral_residual(stretched, (mh, mw)), 60))
            if sal is not None:
                comps["saillance"] = (sal, W_SALIENCY)

        if prev_small is not None:
            # Meme etirement pour les deux images : un profil log plat ne doit
            # pas faire passer un vrai passant sous le seuil de bruit.
            k = 255.0 / max(hi - lo, 8.0)

            def _st(g: np.ndarray) -> np.ndarray:
                return np.clip((g.astype(np.float32) - lo) * k, 0, 255).astype(np.uint8)

            mot = _motion_map(_st(prev_small), _st(small))
            spread = float(np.mean(mot > 0))
            energy = float(mot.mean())
            nm = _normalize(mot)
            if nm is not None:
                # Le poids suit l'energie du mouvement : quelques pixels de
                # parallaxe en marchant le long d'un mur (energie ~0,05) ne
                # doivent pas peser comme un scooter qui traverse (~5).
                wgt = W_MOTION * min(energy / MOTION_ENERGY_REF, 1.0)
                # Si « tout bouge » malgre la compensation (parallaxe forte,
                # rotation), le mouvement n'indique plus un sujet : on l'attenue.
                if spread > 0.5:
                    wgt *= 0.3
                if wgt > 0.02:
                    comps["mouvement"] = (nm, wgt)
        prev_small = small

        if detector.kind != "aucun" and i % face_every == 0:
            faces = detector.detect(rgb)
            if faces:
                fm = _normalize(_face_map(faces, mw / aw, (mh, mw)))
                if fm is not None:
                    comps["visage"] = (fm, W_FACE)

        interest = np.zeros((mh, mw), np.float32)
        for m, wgt in comps.values():
            interest += wgt * m
        total_w = sum(wgt for _, wgt in comps.values())
        combined = interest + W_BIAS * max(total_w, 1.0) * bias
        cx, cy, _ = _best_window(combined, ww, wh)

        # Confiance : concentration de l'interet (sans le biais) dans la fenetre
        # retenue, rapportee a ce qu'une carte uniforme y mettrait.
        conf = 0.0
        shares: dict[str, float] = {}
        if total_w > 0:
            ix = int(round(cx * mw - ww / 2))
            iy = int(round(cy * mh - wh / 2))
            ix = min(max(ix, 0), mw - ww)
            iy = min(max(iy, 0), mh - wh)
            inside = interest[iy:iy + wh, ix:ix + ww].sum()
            ratio = float(inside) / (total_w * (ww * wh) / (mw * mh))
            max_ratio = (mw * mh) / (ww * wh)
            conf = float(np.clip((ratio - 1.1) / (0.45 * (max_ratio - 1)), 0, 1))
            for name, (m, wgt) in comps.items():
                shares[name] = float(wgt * m[iy:iy + wh, ix:ix + ww].sum())
        t = i / fps
        readings.append(_FrameReading(t, cx, cy, conf, shares))

    return _summarize(readings, duration, fw, fh)


def _robust_line(ts: np.ndarray, vs: np.ndarray, ws: np.ndarray) -> tuple[float, float]:
    """Droite v = a + b t ponderee, avec re-ponderation de Huber (3 passes) :
    une image aberrante (faux visage, passant fugace) ne tord pas le cadrage."""
    w = ws.copy()
    a, b = float(np.average(vs, weights=w)), 0.0
    for _ in range(3):
        if w.sum() <= 0:
            break
        if len(ts) >= 3 and np.ptp(ts) > 0:
            tm = np.average(ts, weights=w)
            vm = np.average(vs, weights=w)
            var = np.average((ts - tm) ** 2, weights=w)
            b = float(np.average((ts - tm) * (vs - vm), weights=w) / var) if var > 0 else 0.0
            a = float(vm - b * tm)
        else:
            a, b = float(np.average(vs, weights=w)), 0.0
        res = np.abs(vs - (a + b * ts))
        k = max(1.5 * float(np.median(res)), 0.03)
        w = ws * np.where(res <= k, 1.0, k / np.maximum(res, 1e-9))
    return a, b


def _side_word(cx: float, cy: float, fw: float, fh: float) -> str:
    if fw < 1.0:
        return "à gauche" if cx < 0.42 else "à droite" if cx > 0.58 else "au centre"
    return "en haut" if cy < 0.42 else "en bas" if cy > 0.58 else "au centre"


def _summarize(readings: list[_FrameReading], duration: float, fw: float, fh: float) -> Framing:
    """Passe des lectures image par image au cadrage du plan."""
    ts = np.array([r.t for r in readings])
    cxs = np.array([r.cx for r in readings])
    cys = np.array([r.cy for r in readings])
    confs = np.array([r.conf for r in readings])
    confidence = float(np.mean(confs)) if len(confs) else 0.0
    if confidence < CONF_CENTER or confs.sum() <= 0:
        return Framing.center(confidence=round(confidence, 3))

    ws = confs + 1e-3

    def axis(vs: np.ndarray, frac: float) -> tuple[float, float]:
        if frac >= 0.999:
            return 0.5, 0.5
        a, b = _robust_line(ts, vs, ws)
        # t = 0 au debut du plan ; la pente mesuree s'etend jusqu'a la fin.
        v0, v1 = a, a + b * duration
        # Confiance moyenne : on ramene vers le centre en douceur.
        k = min(1.0, (confidence - CONF_CENTER) / (CONF_FULL - CONF_CENTER))
        v0 = 0.5 + (v0 - 0.5) * k
        v1 = 0.5 + (v1 - 0.5) * k
        v0, v1 = _clamp_center(v0, frac), _clamp_center(v1, frac)
        # Vitesse plafonnee, autour du milieu du trajet.
        max_span = MAX_PAN_SPEED * duration
        if abs(v1 - v0) > max_span:
            mid = (v0 + v1) / 2
            half = math.copysign(max_span / 2, v1 - v0)
            v0, v1 = mid - half, mid + half
        # Zone morte : une derive minime devient un plan fixe.
        if abs(v1 - v0) < DEAD_ZONE:
            v0 = v1 = (v0 + v1) / 2
        return _clamp_center(v0, frac), _clamp_center(v1, frac)

    cx0, cx1 = axis(cxs, fw)
    cy0, cy1 = axis(cys, fh)

    totals: dict[str, float] = {}
    for r in readings:
        for k, v in r.shares.items():
            totals[k] = totals.get(k, 0.0) + v * r.conf
    main = max(totals, key=totals.get) if totals else "saillance"
    label = {"visage": "visage", "mouvement": "mouvement principal", "saillance": "zone saillante"}[main]
    reason = f"{label} {_side_word((cx0 + cx1) / 2, (cy0 + cy1) / 2, fw, fh)}"
    moving = (cx1 - cx0) if fw < 1.0 else (cy1 - cy0)
    if abs(moving) > 1e-6:
        if fw < 1.0:
            reason += ", panoramique vers la droite" if moving > 0 else ", panoramique vers la gauche"
        else:
            reason += ", panoramique vers le bas" if moving > 0 else ", panoramique vers le haut"
    return Framing(
        cx0=round(cx0, 4), cx1=round(cx1, 4), cy0=round(cy0, 4), cy1=round(cy1, 4),
        confidence=round(confidence, 3), reason=reason,
    )
