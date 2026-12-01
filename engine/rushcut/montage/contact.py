"""Planche contact : une vignette par plan retenu, avec son timecode.

C'est l'outil de validation rapide : en un coup d'œil, on voit les plans
dans l'ordre, cadrés et étalonnés exactement comme dans le rendu (même
recadrage, même LUT), avec leur place dans le reel et leur source. On peut
alors demander « remplace le plan 3 » sans avoir regardé la vidéo.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from .models import Edl
from .render import band_size, frame_command

THUMB_W = 270
COLUMNS = 6
PAD = 14
LABEL_H = 64
BG = (18, 18, 20)
FG = (236, 233, 226)
DIM = (150, 150, 150)
ACCENT = (106, 179, 216)  # doré, en BGR


def _tc(seconds: float) -> str:
    m, s = divmod(max(0.0, seconds), 60)
    return f"{int(m):02d}:{s:05.2f}"


def _ascii(text: str) -> str:
    """OpenCV n'affiche que l'ASCII : on retire les accents proprement."""
    import unicodedata

    norm = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in norm if ord(ch) < 128)


def _text(img: np.ndarray, text: str, org: tuple[int, int], scale: float,
          color: tuple[int, int, int], thick: int = 1) -> None:
    cv2.putText(img, _ascii(text), org, cv2.FONT_HERSHEY_SIMPLEX, scale, color,
                thick, cv2.LINE_AA)


def make_contact_sheet(
    edl: Edl,
    root: Path,
    out: Path,
    *,
    luts: list[Path | None] | None = None,
    title: str = "",
) -> Path:
    """Fabrique la planche contact JPEG du montage et retourne son chemin."""
    luts = luts or [None] * len(edl.clips)
    bw, bh = band_size(edl)
    thumb_h = int(round(THUMB_W * bh / bw))
    n = len(edl.clips)
    cols = min(COLUMNS, max(1, n))
    rows = (n + cols - 1) // cols
    header = 70
    sheet = np.full(
        (header + rows * (thumb_h + LABEL_H + PAD) + PAD,
         cols * (THUMB_W + PAD) + PAD, 3),
        BG, dtype=np.uint8,
    )
    _text(sheet, title or f"{edl.name} - {edl.style}", (PAD, 34), 0.8, FG, 2)
    _text(
        sheet,
        f"{n} plans - {edl.duration_s:.1f} s - {edl.width}x{edl.height} {edl.fps:g} i/s",
        (PAD, 58), 0.5, DIM,
    )

    t = 0.0
    with tempfile.TemporaryDirectory() as tmp:
        for i, clip in enumerate(edl.clips):
            png = Path(tmp) / f"p{i}.png"
            cmd = frame_command(clip, edl, root, png, lut=luts[i])
            res = subprocess.run(cmd, capture_output=True)
            img = cv2.imread(str(png)) if res.returncode == 0 and png.is_file() else None
            if img is None:
                img = np.full((thumb_h, THUMB_W, 3), 60, dtype=np.uint8)
                _text(img, "image indisponible", (10, thumb_h // 2), 0.45, FG)
            img = cv2.resize(img, (THUMB_W, thumb_h), interpolation=cv2.INTER_AREA)

            r, c = divmod(i, cols)
            x = PAD + c * (THUMB_W + PAD)
            y = header + r * (thumb_h + LABEL_H + PAD)
            sheet[y : y + thumb_h, x : x + THUMB_W] = img

            # Numéro du plan, bien visible : c'est lui qu'on cite pour retoucher.
            cv2.rectangle(sheet, (x, y), (x + 34, y + 26), (0, 0, 0), -1)
            _text(sheet, str(i + 1), (x + 6, y + 19), 0.6, ACCENT, 2)

            start = t
            dur = clip.timeline_duration_s
            # Le fondu d'entrée chevauche le plan précédent.
            if i > 0 and clip.transition != "cut":
                start -= min(clip.transition_s, dur * 0.5)
            t = start + dur
            ly = y + thumb_h + 18
            flags = []
            if clip.speed < 1:
                flags.append(f"ralenti x{clip.speed:g}")
            if clip.punch:
                flags.append("zoom sec")
            elif abs(clip.zoom1 - clip.zoom0) > 1e-3:
                flags.append("zoom lent")
            _text(sheet, f"{_tc(start)} > {_tc(t)}  ({dur:.1f} s)", (x, ly), 0.45, FG)
            _text(sheet, Path(clip.source).name[:32], (x, ly + 18), 0.4, DIM)
            _text(sheet, " - ".join(flags) or clip.profile, (x, ly + 36), 0.4, DIM)

    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return out
