"""Analyse de la musique : tempo et temps forts.

Sert a caler les coupes du montage sur le rythme. On decode l'audio avec
FFmpeg, puis deux chemins :

  * **librosa**, s'il est installe (c'est le cas par defaut) : suivi de tempo
    dynamique, qui suit une musique reelle dont le tempo respire ;
  * **numpy seul**, en repli : flux spectral, autocorrelation, puis une grille
    ajustee finement (periode et phase) sur les attaques. Sans cet ajustement,
    une erreur de 2 % sur le tempo decale les coupes d'une demi-seconde au
    bout de vingt secondes — exactement ce qui fait « amateur ».

Les temps forts (un temps sur quatre) sont places sur la phase ou les basses
frappent le plus fort : c'est en general le premier temps de la mesure.
"""

from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..ffmpeg import ffmpeg_bin

SAMPLE_RATE = 22050
HOP = 512  # ~23 ms par fenetre
WINDOW = 1024

# Fourchette de tempo plausible pour de la musique de montage.
BPM_MIN, BPM_MAX = 70.0, 180.0


@dataclass
class Beats:
    """Resultat de l'analyse d'un morceau."""

    duration_s: float
    bpm: float
    beats_s: list[float]
    # Les temps forts (un sur quatre), ou poser les coupes marquantes.
    downbeats_s: list[float]
    # Instant ou l'energie monte franchement : le refrain, en general.
    build_s: float | None

    def next_beat(self, after_s: float) -> float | None:
        for b in self.beats_s:
            if b > after_s + 1e-6:
                return b
        return None

    def grid(self, start_s: float, step_beats: int) -> list[float]:
        """Temps espaces de `step_beats` pulsations a partir de `start_s`."""
        idx = next(
            (i for i, b in enumerate(self.beats_s) if b >= start_s - 1e-6), None
        )
        if idx is None:
            return []
        return self.beats_s[idx::step_beats]

    def shifted(self, offset_s: float) -> "Beats":
        """Les memes temps, exprimes depuis `offset_s` (debut du reel dans le
        morceau). Les temps anterieurs disparaissent."""
        keep = [round(b - offset_s, 4) for b in self.beats_s if b >= offset_s - 1e-6]
        down = [round(b - offset_s, 4) for b in self.downbeats_s if b >= offset_s - 1e-6]
        build = None if self.build_s is None else round(self.build_s - offset_s, 2)
        return Beats(
            duration_s=max(0.0, self.duration_s - offset_s),
            bpm=self.bpm,
            beats_s=keep,
            downbeats_s=down,
            build_s=build if build is not None and build >= 0 else None,
        )

    def best_offset(self, length_s: float, lead_beats: int = 2) -> float:
        """Ou demarrer le morceau pour un reel de `length_s` secondes.

        Si le morceau a une montee nette (refrain, drop), on demarre deux temps
        avant : l'accroche visuelle de la premiere seconde tombe alors sur
        l'energie de la musique. Sinon, sur le premier temps fort.
        """
        if not self.beats_s:
            return 0.0
        period = 60.0 / max(self.bpm, 1.0)
        if self.build_s is not None and self.build_s + length_s <= self.duration_s:
            # Le temps fort le plus proche de la montee, puis `lead_beats` avant.
            anchor = min(self.downbeats_s or self.beats_s, key=lambda b: abs(b - self.build_s))
            start = anchor - lead_beats * period
            starts = [b for b in self.beats_s if b <= start + 1e-3]
            if starts:
                return round(starts[-1], 4)
        first = (self.downbeats_s or self.beats_s)[0]
        return round(max(0.0, first - 0.02), 4) if first + length_s <= self.duration_s else 0.0

    @classmethod
    def virtual(cls, bpm: float, duration_s: float) -> "Beats":
        """Un tempo virtuel, pour monter en rythme sans musique."""
        period = 60.0 / bpm
        n = int(duration_s / period) + 2
        beats = [round((i + 1) * period, 4) for i in range(n)]
        return cls(duration_s=duration_s, bpm=bpm, beats_s=beats,
                   downbeats_s=beats[3::4], build_s=None)


def decode_audio(path: Path) -> np.ndarray:
    """Decode un fichier audio en mono float32, a SAMPLE_RATE."""
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-i", str(path),
        "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "f32le", "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(
            f"impossible de lire l'audio de {path.name} : "
            f"{res.stderr.decode('utf-8', 'replace').strip()[:200]}"
        )
    return np.frombuffer(res.stdout, dtype=np.float32)


def onset_strength(samples: np.ndarray) -> np.ndarray:
    """Flux spectral : l'energie qui apparait d'une fenetre a l'autre.

    Seules les augmentations comptent (rectification demi-onde) : une note qui
    s'eteint n'est pas une attaque.
    """
    n_frames = max(1, 1 + (len(samples) - WINDOW) // HOP)
    window = np.hanning(WINDOW).astype(np.float32)
    spectra = np.empty((n_frames, WINDOW // 2 + 1), dtype=np.float32)
    for i in range(n_frames):
        chunk = samples[i * HOP : i * HOP + WINDOW]
        if len(chunk) < WINDOW:
            chunk = np.pad(chunk, (0, WINDOW - len(chunk)))
        spectra[i] = np.abs(np.fft.rfft(chunk * window))

    # Compression logarithmique : sinon les basses ecrasent tout le reste.
    spectra = np.log1p(spectra)
    flux = np.diff(spectra, axis=0)
    flux = np.maximum(flux, 0.0).sum(axis=1)
    flux = np.concatenate([[0.0], flux])

    # On retire la tendance lente pour ne garder que les accents.
    smooth = _moving_average(flux, 21)
    return np.maximum(flux - smooth, 0.0)


def _moving_average(x: np.ndarray, size: int) -> np.ndarray:
    if size <= 1 or x.size == 0:
        return x
    kernel = np.ones(size, dtype=np.float64) / size
    return np.convolve(x, kernel, mode="same")


def estimate_bpm(strength: np.ndarray) -> float:
    """Tempo par autocorrelation du flux d'attaques."""
    if strength.size < 32:
        return 120.0
    x = strength - strength.mean()
    corr = np.correlate(x, x, mode="full")[len(x) - 1 :]

    frames_per_s = SAMPLE_RATE / HOP
    lo = int(frames_per_s * 60.0 / BPM_MAX)
    hi = min(int(frames_per_s * 60.0 / BPM_MIN), corr.size - 1)
    if hi <= lo:
        return 120.0

    lag = lo + int(np.argmax(corr[lo:hi]))
    # Interpolation parabolique autour du pic : le retard est connu au
    # centieme de fenetre pres au lieu de la fenetre entiere (23 ms).
    if lo < lag < hi - 1:
        a, b, c = corr[lag - 1], corr[lag], corr[lag + 1]
        denom = a - 2 * b + c
        if denom != 0:
            lag = lag + 0.5 * (a - c) / denom
    return float(np.clip(60.0 * frames_per_s / max(lag, 1), BPM_MIN, BPM_MAX))


def fit_grid(strength: np.ndarray, bpm: float) -> tuple[float, float]:
    """Ajuste finement la periode et la phase de la grille sur les attaques.

    On essaie des periodes a +/- 3 % autour de l'estimation et toutes les
    phases d'une periode, et l'on garde la grille qui tombe sur le plus
    d'energie d'attaque. Retourne (periode en s, premier temps en s).
    """
    frames_per_s = SAMPLE_RATE / HOP
    n = strength.size
    if n < 16:
        return 60.0 / bpm, 0.0
    # Un leger lissage tolere les attaques decalees d'une fenetre.
    s = _moving_average(strength.astype(np.float64), 3)
    best = (-1.0, 60.0 / bpm, 0.0)
    base = 60.0 / bpm
    for k in np.linspace(-0.03, 0.03, 61):
        period = base * (1.0 + k)
        step = period * frames_per_s
        count = int((n - 1) / step)
        if count < 4:
            continue
        for phase in np.arange(0.0, step, 0.5):
            idx = np.round(phase + step * np.arange(count)).astype(int)
            idx = idx[idx < n]
            score = float(s[idx].mean())
            if score > best[0]:
                best = (score, period, phase / frames_per_s)
    return best[1], best[2]


def _downbeat_phase(samples: np.ndarray, beats: list[float]) -> int:
    """Lequel des quatre temps est le premier de la mesure ? Celui ou les
    basses frappent le plus fort, en moyenne sur tout le morceau."""
    if len(beats) < 8:
        return 0
    win = int(0.08 * SAMPLE_RATE)
    energy = np.zeros(4)
    count = np.zeros(4)
    # Filtre passe-bas grossier : moyenne glissante sur ~5 ms (garde < 200 Hz).
    k = max(1, SAMPLE_RATE // 200)
    low = np.convolve(samples, np.ones(k, dtype=np.float32) / k, mode="same")
    for i, b in enumerate(beats):
        a = int(b * SAMPLE_RATE)
        seg = low[a : a + win]
        if seg.size:
            energy[i % 4] += float(np.sqrt(np.mean(seg * seg)))
            count[i % 4] += 1
    return int(np.argmax(energy / np.maximum(count, 1)))


def _beats_librosa(samples: np.ndarray) -> tuple[float, list[float]] | None:
    """Suivi de tempo par librosa, si disponible. Retourne (bpm, temps)."""
    try:
        import librosa
    except ImportError:
        return None
    try:
        tempo, frames = librosa.beat.beat_track(
            y=samples.astype(np.float32), sr=SAMPLE_RATE, hop_length=HOP,
            tightness=120, units="frames",
        )
        times = librosa.frames_to_time(frames, sr=SAMPLE_RATE, hop_length=HOP)
        bpm = float(np.atleast_1d(tempo)[0])
    except Exception:  # noqa: BLE001 - un echec de librosa ne doit rien bloquer
        return None
    if len(times) < 4 or not math.isfinite(bpm) or bpm <= 0:
        return None
    # Tempo effectif : pente de la droite temps = f(numero du temps), plus
    # fiable que l'estimation globale quantifiee a la fenetre pres.
    slope = float(np.polyfit(np.arange(len(times)), times, 1)[0])
    return 60.0 / slope, [round(float(t), 4) for t in times]


# Le flux spectral d'une fenetre mesure le changement depuis la precedente :
# l'attaque est donc reperee une fenetre trop tot. On compense.
_ONSET_LAG_S = HOP / SAMPLE_RATE


def grid_alignment(strength: np.ndarray, beats: list[float]) -> float:
    """Part des attaques franches qui tombent a moins de 60 ms d'un temps.
    Pres de 1 : la grille colle a la musique ; sous 0.5 : le tempo varie."""
    frames_per_s = SAMPLE_RATE / HOP
    if not beats or strength.size < 8:
        return 0.0
    thr = strength.mean() + 2 * strength.std()
    peaks = [
        i / frames_per_s + _ONSET_LAG_S
        for i in range(1, strength.size - 1)
        if strength[i] > thr and strength[i] >= strength[i - 1] and strength[i] >= strength[i + 1]
    ]
    if not peaks:
        return 0.0
    arr = np.asarray(beats)
    near = [np.min(np.abs(arr - p)) < 0.06 for p in peaks]
    return float(np.mean(near))


def analyze(path: Path, *, engine: str = "auto") -> Beats:
    """Analyse complete d'un morceau. `engine` : auto | librosa | numpy.

    En mode auto, on prend d'abord la grille reguliere ajustee (exacte sur la
    quasi-totalite des musiques de reels, a tempo fixe) ; si elle colle mal
    aux attaques — tempo qui respire, musique live —, on passe au suivi
    dynamique de librosa.
    """
    samples = decode_audio(path)
    duration = len(samples) / SAMPLE_RATE
    strength = onset_strength(samples)
    frames_per_s = SAMPLE_RATE / HOP

    beats: list[float] = []
    bpm = 120.0
    if engine in ("auto", "numpy"):
        bpm = estimate_bpm(strength)
        period, first = fit_grid(strength, bpm)
        first += _ONSET_LAG_S
        bpm = 60.0 / period
        n = int(max(0.0, duration - first) / period)
        beats = [round(float(first + i * period), 4) for i in range(n + 1)]

    if engine == "librosa" or (
        engine == "auto" and grid_alignment(strength, beats) < 0.5
    ):
        tracked = _beats_librosa(samples)
        if tracked is not None:
            bpm, beats = tracked

    # Montée en energie : la fenetre de 4 s dont l'energie depasse le plus la
    # moyenne du morceau. C'est en general l'entree du refrain.
    build = _find_build(strength, frames_per_s, duration)
    phase = _downbeat_phase(samples, beats)

    return Beats(
        duration_s=duration,
        bpm=round(bpm, 1),
        beats_s=beats,
        downbeats_s=beats[phase::4],
        build_s=build,
    )


def _find_build(
    strength: np.ndarray, frames_per_s: float, duration: float
) -> float | None:
    """Instant ou le morceau prend de l'ampleur."""
    width = int(frames_per_s * 4)
    if strength.size < width * 2:
        return None
    energy = _moving_average(strength, width)
    # On ignore le tout debut et la toute fin : une montee y est rarement
    # le vrai temps fort du morceau.
    lo, hi = int(frames_per_s * 3), max(int(frames_per_s * 3), strength.size - width)
    if hi <= lo:
        return None
    gain = np.diff(energy[lo:hi])
    if gain.size == 0:
        return None
    at = (lo + int(np.argmax(gain))) / frames_per_s
    return round(min(at, duration), 2) if math.isfinite(at) else None
