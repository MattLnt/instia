"""Analyse de la musique : tempo et temps forts.

Sert a caler les coupes du montage sur le rythme. Volontairement sans
dependance lourde (pas de librosa) : on decode l'audio avec FFmpeg, puis on
calcule tout en numpy.

La chaine est classique :
  1. flux spectral — a quel point le spectre change d'une fenetre a l'autre.
     Une attaque de batterie produit un pic ;
  2. autocorrelation de ce flux pour trouver la periode qui revient le plus,
     c'est-a-dire le tempo ;
  3. placement d'une grille de temps calee sur le premier pic franc.

On ne cherche pas la precision d'un logiciel de DJ : il suffit que les coupes
tombent sur la pulsation.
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
    return float(np.clip(60.0 * frames_per_s / max(lag, 1), BPM_MIN, BPM_MAX))


def analyze(path: Path) -> Beats:
    """Analyse complete d'un morceau."""
    samples = decode_audio(path)
    duration = len(samples) / SAMPLE_RATE
    strength = onset_strength(samples)
    bpm = estimate_bpm(strength)

    frames_per_s = SAMPLE_RATE / HOP
    period = 60.0 / bpm

    # Point de depart de la grille : le premier accent franc, pour ne pas
    # decaler tout le montage d'une demi-pulsation.
    threshold = strength.mean() + strength.std()
    first = next(
        (i for i, v in enumerate(strength) if v > threshold),
        0,
    )
    offset = first / frames_per_s

    n = int(max(0.0, duration - offset) / period)
    beats = [round(offset + i * period, 4) for i in range(n + 1)]

    # Montée en energie : la fenetre de 4 s dont l'energie depasse le plus la
    # moyenne du morceau. C'est en general l'entree du refrain.
    build = _find_build(strength, frames_per_s, duration)

    return Beats(
        duration_s=duration,
        bpm=round(bpm, 1),
        beats_s=beats,
        downbeats_s=beats[::4],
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
