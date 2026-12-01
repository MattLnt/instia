"""Conversion approchee d'un preset Lightroom (.xmp) en look RushCut.

Lightroom travaille sur une photo, en lumiere de scene, avec des outils
locaux (clarte, texture, masques) qu'une LUT ne peut pas reproduire. Ce qui
est global — tonalite, courbes, TSL, etalonnage couleur, etalonnage camera —
se transpose en revanche bien. On vise « la meme intention », pas l'identite
au pixel pres : le resultat est un dict de reglages Look, lisible et retouchable
a la main dans un YAML.

Les correspondances d'echelle (Contrast2012 +100 → contraste 0.6, etc.) sont
calibrees a l'oeil, pas issues d'une specification Adobe : il n'en existe pas.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from typing import Any

import numpy as np

from .curves import MonotoneCurve

_NS = {
    "x": "adobe:ns:meta/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "crs": "http://ns.adobe.com/camera-raw-settings/1.0/",
}
_CRS = "{%s}" % _NS["crs"]
_RDF = "{%s}" % _NS["rdf"]

_LR_BANDS = {
    "Red": "rouge", "Orange": "orange", "Yellow": "jaune", "Green": "vert",
    "Aqua": "aqua", "Blue": "bleu", "Purple": "violet", "Magenta": "magenta",
}


def _read_settings(path: str | os.PathLike) -> tuple[dict[str, str], dict[str, list[tuple[float, float]]], str]:
    """Lit les reglages crs:* qu'ils soient en attributs ou en elements, et les
    courbes (sequences rdf:li « x, y »)."""
    tree = ET.parse(path)
    scalars: dict[str, str] = {}
    curves: dict[str, list[tuple[float, float]]] = {}
    name = ""
    for el in tree.iter():
        for k, v in el.attrib.items():
            if k.startswith(_CRS):
                scalars[k[len(_CRS):]] = v
        if not el.tag.startswith(_CRS):
            continue
        tag = el.tag[len(_CRS):]
        if tag.startswith("ToneCurvePV2012"):
            pts = []
            for li in el.iter(_RDF + "li"):
                parts = (li.text or "").replace(" ", "").split(",")
                if len(parts) == 2:
                    try:
                        pts.append((float(parts[0]), float(parts[1])))
                    except ValueError:
                        pass
            if pts:
                curves[tag] = pts
        elif tag == "Name":
            li = el.find(f".//{_RDF}li")
            if li is not None and li.text:
                name = li.text.strip()
        elif len(el) == 0 and el.text and el.text.strip():
            scalars.setdefault(tag, el.text.strip())
    return scalars, curves, name


def _f(s: dict[str, str], key: str, default: float = 0.0) -> float:
    try:
        return float(str(s.get(key, default)).replace("+", ""))
    except ValueError:
        return default


def _tint(hue: float, sat: float) -> dict[str, float] | None:
    if sat <= 0:
        return None
    return {"teinte": round(hue % 360.0, 2), "force": round(min(sat / 100.0, 1.0), 4)}


def _vec_add(a: dict | None, b: dict | None) -> dict | None:
    if not a:
        return b
    if not b:
        return a
    va = a["force"] * np.exp(1j * np.radians(a["teinte"]))
    vb = b["force"] * np.exp(1j * np.radians(b["teinte"]))
    v = va + vb
    return {"teinte": round(float(np.degrees(np.angle(v)) % 360.0), 2),
            "force": round(float(min(abs(v), 1.0)), 4)}


def _tone_curve(s: dict[str, str], point_curve: list[tuple[float, float]] | None) -> list[list[float]] | None:
    """Combine les curseurs de tonalite, la courbe parametrique et la courbe
    a points en une seule courbe maitre echantillonnee (17 points), rendue
    monotone par construction."""
    xs = np.array([0.0, 0.06, 0.15, 0.30, 0.50, 0.70, 0.85, 0.94, 1.0])
    ys = xs.copy()

    blacks = _f(s, "Blacks2012") / 100.0
    shadows = _f(s, "Shadows2012") / 100.0
    highlights = _f(s, "Highlights2012") / 100.0
    whites = _f(s, "Whites2012") / 100.0
    # Noirs : negatif = densifie le bas, positif = releve le point noir.
    ys[0] += max(blacks, 0.0) * 0.05
    ys[1] += blacks * 0.03
    ys[2] += shadows * 0.045 + blacks * 0.01
    ys[3] += shadows * 0.035
    ys[5] += highlights * 0.025
    ys[6] += highlights * 0.04 + whites * 0.015
    ys[7] += highlights * 0.02 + whites * 0.03
    ys[8] += min(whites, 0.0) * 0.06

    # Courbe parametrique : quatre zones bornees par les « splits ».
    s1 = _f(s, "ParametricShadowSplit", 25) / 100.0
    s2 = _f(s, "ParametricMidtoneSplit", 50) / 100.0
    s3 = _f(s, "ParametricHighlightSplit", 75) / 100.0
    zones = [
        (s1 / 2, _f(s, "ParametricShadows")),
        ((s1 + s2) / 2, _f(s, "ParametricDarks")),
        ((s2 + s3) / 2, _f(s, "ParametricLights")),
        ((s3 + 1) / 2, _f(s, "ParametricHighlights")),
    ]
    width = 0.18
    for cx, amount in zones:
        if amount:
            ys += (amount / 100.0) * 0.12 * np.exp(-((xs - cx) / width) ** 2) * np.sin(np.pi * xs) ** 0.5

    base = MonotoneCurve(np.stack([xs, np.maximum.accumulate(np.clip(ys, 0, 1))], axis=1))
    grid = np.linspace(0.0, 1.0, 17)
    out = base(grid)
    if point_curve:
        pc = MonotoneCurve([(x / 255.0, y / 255.0) for x, y in point_curve])
        out = pc(out)
    out = np.maximum.accumulate(np.clip(out, 0.0, 1.0))
    if np.allclose(out, grid, atol=2e-3):
        return None
    return [[round(float(x), 4), round(float(y), 4)] for x, y in zip(grid, out)]


def _channel_curve(pts: list[tuple[float, float]] | None) -> list[list[float]] | None:
    if not pts:
        return None
    c = [[round(x / 255.0, 4), round(y / 255.0, 4)] for x, y in pts]
    if all(abs(a - b) < 1e-3 for a, b in c) and len(c) >= 2:
        return None
    return c


def look_from_xmp(path: str | os.PathLike) -> dict[str, Any]:
    """Preset Lightroom → dict compatible `Look.from_dict`.

    Cles ajoutees en plus des reglages Look :
      * `_nom` : nom du preset ;
      * `_finitions` : {"grain": 0..1, "vignette": 0..1}, a appliquer au rendu
        (ces effets dependent de l'image, pas de la couleur : pas de LUT possible).
    """
    s, curves, name = _read_settings(path)
    d: dict[str, Any] = {"_nom": name or os.path.splitext(os.path.basename(path))[0]}

    exposure = _f(s, "Exposure2012")
    if exposure:
        d["exposition"] = round(exposure * 0.8, 3)

    contrast = _f(s, "Contrast2012") / 100.0 * 0.6
    contrast += _f(s, "Clarity2012") / 100.0 * 0.12   # clarte : contraste local, approche globale
    contrast += _f(s, "Dehaze") / 100.0 * 0.25
    if contrast:
        d["contraste"] = round(float(np.clip(contrast, -1, 1)), 4)

    # Hautes lumieres tres baissees : c'est une epaule douce plus qu'une courbe.
    hl = _f(s, "Highlights2012")
    if hl < 0:
        d["roll_off"] = round(-hl / 100.0 * 0.5, 4)

    dehaze = _f(s, "Dehaze")
    vib = _f(s, "Vibrance") / 100.0
    sat = 1.0 + _f(s, "Saturation") / 100.0 + max(dehaze, 0.0) / 100.0 * 0.1
    # Etalonnage camera : la saturation du primaire bleu est l'astuce connue
    # pour densifier toutes les couleurs ; on la traduit en saturation globale.
    sat += _f(s, "BlueSaturation") / 100.0 * 0.12
    if vib:
        d["vibrance"] = round(vib, 4)
    if abs(sat - 1.0) > 1e-6:
        d["saturation"] = round(sat, 4)

    if "IncrementalTemperature" in s:
        d["temperature"] = round(float(np.clip(_f(s, "IncrementalTemperature") / 100.0 * 0.6, -1, 1)), 4)
    if "IncrementalTint" in s:
        d["teinte"] = round(float(np.clip(_f(s, "IncrementalTint") / 100.0 * 0.6, -1, 1)), 4)

    # TSL par bande, plus l'etalonnage camera (decalage des primaires) reparti
    # sur les bandes voisines.
    hsl: dict[str, dict[str, float]] = {}
    for lr, fr in _LR_BANDS.items():
        h = _f(s, f"HueAdjustment{lr}")
        sa = _f(s, f"SaturationAdjustment{lr}")
        lu = _f(s, f"LuminanceAdjustment{lr}")
        hsl[fr] = {"teinte": h, "saturation": sa, "luminance": lu}
    calib = {
        "Red": (("rouge", 0.5), ("orange", 0.25), ("magenta", 0.25)),
        "Green": (("vert", 0.5), ("jaune", 0.3), ("aqua", 0.2)),
        "Blue": (("bleu", 0.5), ("aqua", 0.25), ("violet", 0.25)),
    }
    for prim, targets in calib.items():
        ch = _f(s, f"{prim}Hue")
        cs = _f(s, f"{prim}Saturation")
        for band, w in targets:
            hsl[band]["teinte"] += ch * w * 0.6
            if prim != "Blue":
                hsl[band]["saturation"] += cs * w * 0.6
    hsl = {
        b: {k: round(float(np.clip(v, -100, 100)), 2) for k, v in vals.items()}
        for b, vals in hsl.items()
        if any(abs(v) > 1e-6 for v in vals.values())
    }
    if hsl:
        d["hsl"] = hsl

    # Etalonnage couleur (ColorGrade*) ; le virage partiel (SplitToning*) est
    # l'ancienne interface des memes reglages : on ne le prend qu'a defaut.
    def zone(cg: str, st: str | None) -> dict | None:
        t = _tint(_f(s, f"ColorGrade{cg}Hue"), _f(s, f"ColorGrade{cg}Sat"))
        if t is None and st:
            t = _tint(_f(s, f"SplitToning{st}Hue"), _f(s, f"SplitToning{st}Saturation"))
        return t

    glob = _tint(_f(s, "ColorGradeGlobalHue"), _f(s, "ColorGradeGlobalSat"))
    half = {"teinte": glob["teinte"], "force": glob["force"] * 0.5} if glob else None
    for key, cg, st in (("ombres", "Shadow", "Shadow"), ("tons_moyens", "Midtone", None),
                        ("hautes_lumieres", "Highlight", "Highlight")):
        t = _vec_add(zone(cg, st), glob if key == "tons_moyens" else half)
        if t:
            d[key] = t

    master = _tone_curve(s, curves.get("ToneCurvePV2012"))
    if master:
        d["courbe"] = master
    for tag, key in (("Red", "courbe_r"), ("Green", "courbe_v"), ("Blue", "courbe_b")):
        c = _channel_curve(curves.get(f"ToneCurvePV2012{tag}"))
        if c:
            d[key] = c

    grain = _f(s, "GrainAmount") / 100.0
    vignette = max(-_f(s, "PostCropVignetteAmount"), 0.0) / 100.0
    # « + 0.0 » : evite un -0.0 disgracieux dans le YAML.
    d["_finitions"] = {"grain": round(float(np.clip(grain, 0, 1)), 4) + 0.0,
                       "vignette": round(float(np.clip(vignette, 0, 1)), 4) + 0.0}
    return d
