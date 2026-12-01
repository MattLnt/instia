"""Planches de demonstration de la chaine couleur.

Pour chaque rush : une image extraite, puis
    log brut | normalise (entree + correction de plan) | look 1 | look 2 | look 3
Chaque colonne « look » passe par le vrai chemin de rendu : LUT de plan cuite
par `bake_clip_lut`, appliquee en numpy (interpolation tetraedrique identique
a celle de FFmpeg).

Usage :
    python scripts/demo_couleur.py <dossier_rushs> <dossier_sortie> [--xmp preset.xmp ...]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rushcut.analyze import collect_metrics  # noqa: E402
from rushcut.color import (  # noqa: E402
    Look,
    apply_cube,
    bake_clip_lut,
    build_input,
    detect_profile,
    look_from_xmp,
    read_cube,
    solve_balance,
)
from rushcut.color.balance import sample_frames  # noqa: E402
from rushcut.config import Settings  # noqa: E402
from rushcut.probe import read_meta  # noqa: E402

# Looks d'exemple : la syntaxe est exactement celle des presets YAML.
LOOKS: dict[str, dict] = {
    "Naturel": {
        "contraste": 0.12,
        "vibrance": 0.18,
        "roll_off": 0.25,
        "temperature": 0.04,
    },
    "Ocre cinema": {
        "contraste": 0.22,
        "noirs": 0.02,
        "roll_off": 0.4,
        "teal_orange": 0.45,
        "saturation": 0.95,
        "vibrance": 0.1,
        "temperature": 0.08,
        "hsl": {"orange": {"saturation": 8, "luminance": 6}},
    },
    "Film doux": {
        "contraste": 0.1,
        "noirs": 0.045,
        "blancs": 0.95,
        "roll_off": 0.6,
        "saturation": 0.88,
        "temperature": 0.1,
        "ombres": {"teinte": 205, "force": 0.18},
        "hautes_lumieres": {"teinte": 40, "force": 0.15},
        "courbe": [[0, 0], [0.25, 0.22], [0.5, 0.5], [0.75, 0.78], [1, 1]],
    },
}


def to_u8(rgb: np.ndarray) -> np.ndarray:
    return (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)


def label(img: np.ndarray, text: str) -> np.ndarray:
    out = img.copy()
    cv2.rectangle(out, (0, 0), (out.shape[1], 30), (0, 0, 0), -1)
    cv2.putText(out, text, (8, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("rushes", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--xmp", type=Path, nargs="*", default=[])
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--cols", type=int, default=3)
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    cache = args.out / "luts"
    looks = {k: Look.from_dict(v) for k, v in LOOKS.items()}
    for x in args.xmp:
        d = look_from_xmp(x)
        looks[f"XMP {d.get('_nom', x.stem)}"] = Look.from_dict(d)

    w = args.width
    h = int(round(w * 9 / 16))
    settings = Settings()
    for path in sorted(args.rushes.glob("DJI_*.MP4")):
        meta = read_meta(path)
        guess = detect_profile(meta, collect_metrics(path, settings))
        it = build_input(guess.profile, meta.camera_model)
        frames = sample_frames(path, 0.0, meta.duration_s, samples=4, width=w, height=h)
        if not frames:
            print(f"{path.name} : aucune image")
            continue
        balance, details = solve_balance(frames, it, strength=0.6)
        code = frames[len(frames) // 2]

        tiles = [label(to_u8(code), f"brut ({guess.profile}, {guess.confidence})")]
        norm_lut = bake_clip_lut(cache, profile=guess.profile, camera_model=meta.camera_model,
                                 balance=balance)
        tiles.append(label(to_u8(apply_cube(read_cube(norm_lut), code)),
                           f"normalise  e={balance.exposure:+.2f}"))
        for name, lk in looks.items():
            p = bake_clip_lut(cache, profile=guess.profile, camera_model=meta.camera_model,
                              balance=balance, look=lk)
            tiles.append(label(to_u8(apply_cube(read_cube(p), code)), name))

        cols = args.cols
        rows = []
        blank = np.zeros_like(tiles[0])
        for i in range(0, len(tiles), cols):
            row = tiles[i:i + cols] + [blank] * (cols - len(tiles[i:i + cols]))
            rows.append(np.concatenate(row, axis=1))
        sheet = np.concatenate(rows, axis=0)
        out = args.out / f"{path.stem}.png"
        cv2.imwrite(str(out), cv2.cvtColor(sheet, cv2.COLOR_RGB2BGR))
        print(f"{path.name}: {guess.profile}/{guess.confidence} gains={balance.gains} "
              f"e={balance.exposure:+.2f} {details} -> {out}")


if __name__ == "__main__":
    main()
