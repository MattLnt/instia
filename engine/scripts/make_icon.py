"""Génère l'icône de RushCut (engine/assets/rushcut.ico).

Un cadre vertical 9:16 doré avec un triangle de lecture, sur fond sombre
arrondi. Dessiné en 1024 px puis réduit (anticrénelage propre), et écrit en
ICO multi-tailles à entrées PNG (format accepté par Windows depuis Vista).
"""
import struct
import sys
from pathlib import Path

import cv2
import numpy as np

GOLD = (106, 179, 216)   # BGR de #D8B36A
BG = (26, 22, 22)


def draw(size: int = 1024) -> np.ndarray:
    img = np.zeros((size, size, 4), np.uint8)
    r = int(size * 0.2)
    m = int(size * 0.04)
    mask = np.zeros((size, size), np.uint8)
    cv2.rectangle(mask, (m + r, m), (size - m - r, size - m), 255, -1)
    cv2.rectangle(mask, (m, m + r), (size - m, size - m - r), 255, -1)
    for cx, cy in ((m + r, m + r), (size - m - r, m + r), (m + r, size - m - r),
                   (size - m - r, size - m - r)):
        cv2.circle(mask, (cx, cy), r, 255, -1, cv2.LINE_AA)
    img[..., :3] = BG
    img[..., 3] = mask
    # Cadre 9:16
    fh = int(size * 0.66)
    fw = int(fh * 9 / 16)
    x0, y0 = (size - fw) // 2, (size - fh) // 2
    t = max(2, size // 26)
    cv2.rectangle(img, (x0, y0), (x0 + fw, y0 + fh), (*GOLD, 255), t, cv2.LINE_AA)
    # Triangle de lecture
    cx, cy, s = size // 2 + size // 60, size // 2, int(size * 0.12)
    pts = np.array([[cx - s // 2, cy - s], [cx - s // 2, cy + s], [cx + s, cy]], np.int32)
    cv2.fillPoly(img, [pts], (*GOLD, 255), cv2.LINE_AA)
    return img


def write_ico(path: Path, big: np.ndarray, sizes=(256, 64, 48, 32, 16)) -> None:
    blobs = []
    for s in sizes:
        small = cv2.resize(big, (s, s), interpolation=cv2.INTER_AREA)
        ok, png = cv2.imencode(".png", small)
        blobs.append((s, png.tobytes()))
    header = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    entries, data = b"", b""
    for s, png in blobs:
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        data += png
    path.write_bytes(header + entries + data)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "assets" / "rushcut.ico"
    img = draw()
    write_ico(out, img)
    cv2.imwrite(str(out.with_suffix(".png")), cv2.resize(img, (256, 256), interpolation=cv2.INTER_AREA))
    print(out)
