"""Lecture, ecriture et application de LUT au format .cube.

Le .cube (Adobe / Resolve) est le format qu'acceptent a la fois FFmpeg
(filtre lut3d), Resolve, Premiere et les fabricants. Ordre des entrees : le
rouge varie le plus vite, puis le vert, puis le bleu.

En memoire, une LUT 3D est un tableau `table[r, g, b, canal]` : l'indexation
suit l'ordre des canaux, ce qui evite toute gymnastique au moment d'interpoler.

L'interpolation tetraedrique est la meme que celle de FFmpeg
(`lut3d=interp=tetrahedral`) : c'est ce qui permet de verifier en numpy, au
1/255 pres, ce que le rendu final produira.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


@dataclass
class Cube:
    """Une LUT chargee. `table` est 3D (N,N,N,3) ou 1D (N,3)."""

    table: np.ndarray
    domain_min: np.ndarray = field(default_factory=lambda: np.zeros(3))
    domain_max: np.ndarray = field(default_factory=lambda: np.ones(3))
    title: str = ""

    @property
    def size(self) -> int:
        return int(self.table.shape[0])

    @property
    def is_3d(self) -> bool:
        return self.table.ndim == 4

    def __call__(self, rgb: np.ndarray, interp: str = "tetrahedral") -> np.ndarray:
        return apply_cube(self, rgb, interp=interp)


def read_cube(path: str | os.PathLike) -> Cube:
    """Charge un .cube 1D ou 3D. Tolere tabulations, commentaires et lignes vides."""
    size_3d = size_1d = 0
    dmin = np.zeros(3)
    dmax = np.ones(3)
    title = ""
    values: list[list[float]] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            head = line.split(None, 1)[0].upper()
            if head == "TITLE":
                title = line[5:].strip().strip('"')
            elif head == "LUT_3D_SIZE":
                size_3d = int(line.split()[1])
            elif head == "LUT_1D_SIZE":
                size_1d = int(line.split()[1])
            elif head == "DOMAIN_MIN":
                dmin = np.array([float(v) for v in line.split()[1:4]])
            elif head == "DOMAIN_MAX":
                dmax = np.array([float(v) for v in line.split()[1:4]])
            elif head[0].isdigit() or head[0] in "-+.":
                parts = line.split()
                if len(parts) >= 3:
                    values.append([float(parts[0]), float(parts[1]), float(parts[2])])
            # autres mots-cles (LUT_3D_INPUT_RANGE, ...) : ignores
    data = np.asarray(values, dtype=np.float64)
    if size_3d:
        if data.shape[0] != size_3d**3:
            raise ValueError(
                f"{Path(path).name} : {data.shape[0]} valeurs pour une LUT {size_3d}³"
            )
        # Fichier : r le plus rapide → reshape en [b, g, r] → on transpose.
        table = data.reshape(size_3d, size_3d, size_3d, 3).transpose(2, 1, 0, 3)
        return Cube(np.ascontiguousarray(table), dmin, dmax, title)
    if size_1d:
        if data.shape[0] != size_1d:
            raise ValueError(f"{Path(path).name} : LUT 1D incomplete")
        return Cube(data, dmin, dmax, title)
    raise ValueError(f"{Path(path).name} : ni LUT_3D_SIZE ni LUT_1D_SIZE")


def write_cube(path: str | os.PathLike, cube: Cube | np.ndarray, *,
               title: str = "", comments: list[str] | None = None) -> Path:
    """Ecrit une LUT 3D (N,N,N,3 indexee [r,g,b]) au format .cube.

    Ecriture atomique (fichier temporaire puis renommage) : un rendu lance en
    parallele ne lit jamais une LUT a moitie ecrite.
    """
    if isinstance(cube, np.ndarray):
        cube = Cube(cube, title=title)
    table = np.asarray(cube.table, dtype=np.float64)
    if table.ndim != 4:
        raise ValueError("write_cube n'ecrit que des LUT 3D")
    n = table.shape[0]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# {c}" for c in (comments or [])]
    if cube.title or title:
        lines.append(f'TITLE "{cube.title or title}"')
    lines.append(f"LUT_3D_SIZE {n}")
    lines.append("DOMAIN_MIN {:.6f} {:.6f} {:.6f}".format(*cube.domain_min))
    lines.append("DOMAIN_MAX {:.6f} {:.6f} {:.6f}".format(*cube.domain_max))
    flat = np.clip(table.transpose(2, 1, 0, 3).reshape(-1, 3), -1e3, 1e3)
    body = "\n".join(f"{r:.6f} {g:.6f} {b:.6f}" for r, g, b in flat)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text("\n".join(lines) + "\n" + body + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def identity_table(size: int) -> np.ndarray:
    """Grille d'entree d'une LUT : table[r,g,b] = (r,g,b)/(N-1)."""
    axis = np.linspace(0.0, 1.0, size)
    r, g, b = np.meshgrid(axis, axis, axis, indexing="ij")
    return np.stack([r, g, b], axis=-1)


def apply_cube(cube: Cube, rgb: np.ndarray, *, interp: str = "tetrahedral") -> np.ndarray:
    """Applique une LUT a une image float (…,3). Entree hors domaine bornee."""
    rgb = np.asarray(rgb, dtype=np.float64)
    shape = rgb.shape
    x = rgb.reshape(-1, 3)
    span = np.where(cube.domain_max - cube.domain_min == 0, 1.0,
                    cube.domain_max - cube.domain_min)
    x = np.clip((x - cube.domain_min) / span, 0.0, 1.0)
    if not cube.is_3d:
        return _apply_1d(cube.table, x).reshape(shape)
    if interp == "tetrahedral":
        out = _tetrahedral(cube.table, x)
    elif interp == "trilinear":
        out = _trilinear(cube.table, x)
    else:
        raise ValueError(f"interpolation inconnue : {interp}")
    return out.reshape(shape)


def _apply_1d(table: np.ndarray, x: np.ndarray) -> np.ndarray:
    n = table.shape[0]
    pos = np.linspace(0.0, 1.0, n)
    return np.stack([np.interp(x[:, c], pos, table[:, c]) for c in range(3)], axis=-1)


def _split(table: np.ndarray, x: np.ndarray):
    n = table.shape[0]
    s = x * (n - 1)
    i0 = np.clip(np.floor(s).astype(np.int64), 0, n - 2)
    f = s - i0
    return i0, f


def _trilinear(table: np.ndarray, x: np.ndarray) -> np.ndarray:
    i0, f = _split(table, x)
    r, g, b = i0[:, 0], i0[:, 1], i0[:, 2]
    fr, fg, fb = (f[:, k : k + 1] for k in range(3))
    c = lambda dr, dg, db: table[r + dr, g + dg, b + db]  # noqa: E731
    c00 = c(0, 0, 0) * (1 - fr) + c(1, 0, 0) * fr
    c10 = c(0, 1, 0) * (1 - fr) + c(1, 1, 0) * fr
    c01 = c(0, 0, 1) * (1 - fr) + c(1, 0, 1) * fr
    c11 = c(0, 1, 1) * (1 - fr) + c(1, 1, 1) * fr
    c0 = c00 * (1 - fg) + c10 * fg
    c1 = c01 * (1 - fg) + c11 * fg
    return c0 * (1 - fb) + c1 * fb


def _tetrahedral(table: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Interpolation tetraedrique, memes six cas et memes inegalites que
    `interp_tetrahedral` de FFmpeg (libavfilter/vf_lut3d.c)."""
    i0, f = _split(table, x)
    r, g, b = i0[:, 0], i0[:, 1], i0[:, 2]
    fr, fg, fb = f[:, 0:1], f[:, 1:2], f[:, 2:3]
    c000 = table[r, g, b]
    c111 = table[r + 1, g + 1, b + 1]
    out = np.empty_like(c000)

    def case(mask, a_idx, b_idx, w0, w1, w2, w3):
        if not mask.any():
            return
        m = mask
        ca = table[r[m] + a_idx[0], g[m] + a_idx[1], b[m] + a_idx[2]]
        cb = table[r[m] + b_idx[0], g[m] + b_idx[1], b[m] + b_idx[2]]
        out[m] = w0[m] * c000[m] + w1[m] * ca + w2[m] * cb + w3[m] * c111[m]

    fr1, fg1, fb1 = fr[:, 0], fg[:, 0], fb[:, 0]
    rg, gb, rb = fr1 > fg1, fg1 > fb1, fr1 > fb1
    # FFmpeg : if (r>g) { if (g>b) ..; else if (r>b) ..; else .. }
    #          else     { if (b>g) ..; else if (b>r) ..; else .. }
    m1 = rg & gb
    m2 = rg & ~gb & rb
    m3 = rg & ~gb & ~rb
    bg = fb1 > fg1
    br = fb1 > fr1
    m4 = ~rg & bg
    m5 = ~rg & ~bg & br
    m6 = ~rg & ~bg & ~br
    case(m1, (1, 0, 0), (1, 1, 0), 1 - fr, fr - fg, fg - fb, fb)
    case(m2, (1, 0, 0), (1, 0, 1), 1 - fr, fr - fb, fb - fg, fg)
    case(m3, (0, 0, 1), (1, 0, 1), 1 - fb, fb - fr, fr - fg, fg)
    case(m4, (0, 0, 1), (0, 1, 1), 1 - fb, fb - fg, fg - fr, fr)
    case(m5, (0, 1, 0), (0, 1, 1), 1 - fg, fg - fb, fb - fr, fr)
    case(m6, (0, 1, 0), (1, 1, 0), 1 - fg, fg - fr, fr - fb, fb)
    return out
