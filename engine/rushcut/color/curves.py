"""Courbes de tonalite a interpolation monotone.

Une courbe d'etalonnage est donnee par quelques points [x, y]. Une spline
cubique classique passerait par ces points mais deborderait entre eux : une
courbe montante pourrait redescendre localement, ce qui inverse les tons (un
gris plus clair devient plus sombre que son voisin) et cree des aplats
solarises. L'interpolation de Fritsch-Carlson (PCHIP) garantit qu'entre deux
points la courbe reste entre leurs deux valeurs : jamais de depassement,
jamais d'inversion si les points sont croissants.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np


def _pchip_slopes(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    h = np.diff(x)
    delta = np.diff(y) / h
    n = x.size
    d = np.zeros(n)
    if n == 2:
        d[:] = delta[0]
        return d
    for k in range(1, n - 1):
        if delta[k - 1] * delta[k] <= 0:
            d[k] = 0.0
        else:
            # Moyenne harmonique ponderee (Fritsch-Butland) : borne la pente
            # par 3 fois la plus petite des secantes voisines.
            w1 = 2 * h[k] + h[k - 1]
            w2 = h[k] + 2 * h[k - 1]
            d[k] = (w1 + w2) / (w1 / delta[k - 1] + w2 / delta[k])

    def end(h0, h1, d0, d1):
        s = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
        if np.sign(s) != np.sign(d0):
            return 0.0
        if np.sign(d0) != np.sign(d1) and abs(s) > abs(3 * d0):
            return 3 * d0
        return s

    d[0] = end(h[0], h[1], delta[0], delta[1])
    d[-1] = end(h[-1], h[-2], delta[-1], delta[-2])
    return d


class MonotoneCurve:
    """Courbe y = f(x) sur [0, 1] passant par les points donnes.

    Hors des points extremes, la courbe est prolongee a plat (une courbe
    qui commence en (0.05, 0.1) renvoie 0.1 pour x < 0.05), comme le font
    Lightroom et Resolve.
    """

    def __init__(self, points: Sequence[Sequence[float]]):
        pts = sorted((float(p[0]), float(p[1])) for p in points)
        # Points de meme abscisse : on garde le dernier.
        dedup: dict[float, float] = {}
        for px, py in pts:
            dedup[round(px, 9)] = py
        xs = np.array(sorted(dedup))
        ys = np.array([dedup[k] for k in sorted(dedup)])
        if xs.size == 0:
            xs, ys = np.array([0.0, 1.0]), np.array([0.0, 1.0])
        elif xs.size == 1:
            xs = np.array([0.0, 1.0])
            ys = np.array([ys[0], ys[0]])
        self.x = xs
        self.y = ys
        self.d = _pchip_slopes(xs, ys)

    def __call__(self, v: np.ndarray) -> np.ndarray:
        v = np.asarray(v, dtype=np.float64)
        x, y, d = self.x, self.y, self.d
        vc = np.clip(v, x[0], x[-1])
        k = np.clip(np.searchsorted(x, vc, side="right") - 1, 0, x.size - 2)
        h = x[k + 1] - x[k]
        t = (vc - x[k]) / h
        t2, t3 = t * t, t * t * t
        h00 = 2 * t3 - 3 * t2 + 1
        h10 = t3 - 2 * t2 + t
        h01 = -2 * t3 + 3 * t2
        h11 = t3 - t2
        return h00 * y[k] + h10 * h * d[k] + h01 * y[k + 1] + h11 * h * d[k + 1]

    @property
    def is_identity(self) -> bool:
        return bool(np.allclose(self.x, self.y, atol=1e-6)
                    and self.x[0] <= 1e-6 and self.x[-1] >= 1 - 1e-6)


def curve_or_none(points) -> MonotoneCurve | None:
    """Courbe utile, ou None si absente ou identite (on evite un calcul inutile)."""
    if not points:
        return None
    c = MonotoneCurve(points)
    return None if c.is_identity else c
