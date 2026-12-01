"""Tests de la science couleur (rushcut.color).

Toutes les donnees sont synthetiques : mires lineaires encodees en D-Log,
signatures d'histogramme fabriquees, preset XMP ecrit a la main. Les tests
marques `ffmpeg` verifient en plus, avec le vrai FFmpeg, que la LUT cuite
donne en rendu ce que numpy predit.
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from rushcut.analyze import FrameMetrics, detect_log_profile
from rushcut.color import (
    PROFILES,
    Balance,
    Look,
    ProfileGuess,
    apply_cube,
    bake_clip_lut,
    build_input,
    detect_profile,
    effective_profile,
    find_official_lut,
    input_transform,
    look_from_xmp,
    measure_balance,
    read_cube,
    solve_balance,
    write_cube,
)
from rushcut.color import transfer as tf
from rushcut.color.cube import Cube, identity_table
from rushcut.color.curves import MonotoneCurve
from rushcut.color.official import OFFICIAL_LUTS

RNG = np.random.default_rng(1234)


# ---------------------------------------------------------------------------
# Courbes de transfert


def test_dlog_roundtrip_on_a_linear_ramp():
    lin = np.concatenate([np.linspace(0.0, 0.0078, 50), np.geomspace(0.0079, 40.0, 400)])
    code = tf.dlog_encode(lin)
    assert np.all(np.diff(code) > 0), "la courbe D-Log doit etre strictement croissante"
    np.testing.assert_allclose(tf.dlog_decode(code), lin, rtol=1e-9, atol=1e-12)


def test_dlog_matches_the_whitepaper_constants():
    # Noir a 0.0929, gris 18 % a ~0.399, raccord des branches a 0.14.
    assert float(tf.dlog_encode(np.array(0.0))) == pytest.approx(0.0929)
    assert float(tf.dlog_encode(np.array(0.18))) == pytest.approx(0.3988, abs=5e-4)
    lin_branch = 6.025 * 0.0078 + 0.0929
    log_branch = np.log10(0.0078 * 0.9892 + 0.0108) * 0.256663 + 0.584555
    assert lin_branch == pytest.approx(0.14, abs=2e-4)
    assert log_branch == pytest.approx(lin_branch, abs=2e-4)


def test_hlg_and_pq_roundtrip():
    lin = np.linspace(0.0, 1.0, 200)
    np.testing.assert_allclose(tf.hlg_inverse_oetf(tf.hlg_oetf(lin)), lin, atol=1e-9)
    nits = np.geomspace(0.01, 10000.0, 200)
    np.testing.assert_allclose(tf.pq_eotf(tf.pq_inverse_eotf(nits)), nits, rtol=1e-6)


def test_filmic_curve_is_monotone_and_soft():
    x = np.geomspace(1e-4, 1e3, 2000)
    y = tf.filmic_curve(x)
    assert np.all(np.diff(y) >= -1e-12)
    assert y.max() <= 1.0 and y.min() >= 0.0
    # Le gris 18 % reste a 18 %, soit ~0.41 en signal Rec.709.
    assert float(tf.bt709_oetf(tf.filmic_curve(np.array(0.18)))) == pytest.approx(0.41, abs=0.02)


def test_gamut_compress_is_identity_on_legal_colors():
    rgb = RNG.random((500, 3))
    np.testing.assert_allclose(tf.gamut_compress(rgb), rgb, atol=1e-12)
    out = tf.gamut_compress(np.array([[1.4, 0.5, -0.2]]))
    assert out.min() >= 0.0 and out.max() <= 1.0
    assert out[0, 0] > out[0, 1] > out[0, 2], "la teinte doit etre conservee"


# ---------------------------------------------------------------------------
# Transformations d'entree


def test_rec709_input_is_identity():
    rgb = RNG.random((64, 64, 3))
    np.testing.assert_allclose(input_transform("rec709")(rgb), rgb, atol=1e-12)


def test_dlog_formula_renders_a_neutral_ramp_sensibly(tmp_path):
    # Dossier de LUT vide : on force la formule du whitepaper.
    f = input_transform("dlog", "camera inconnue", tmp_path)
    lin = np.geomspace(0.002, 20.0, 64)
    code = np.repeat(tf.dlog_encode(lin)[:, None], 3, axis=1)
    out = f(code)
    assert np.all(np.diff(out[:, 1]) > 0)
    np.testing.assert_allclose(out[:, 0], out[:, 1], atol=1e-6)  # neutre reste neutre
    gray = f(np.full((1, 3), float(tf.dlog_encode(np.array(0.18)))))
    assert gray[0, 1] == pytest.approx(0.41, abs=0.03)
    assert out.max() <= 1.0


def test_hlg_input_transform():
    f = input_transform("hlg")
    # Gris 18 % du blanc de reference HLG (75 %).
    sig_gray = float(tf.hlg_oetf(np.array(0.18 * tf.HLG_REF_WHITE)))
    sig = np.linspace(0.0, 1.0, 101)
    out = f(np.repeat(sig[:, None], 3, axis=1))
    assert np.all(np.diff(out[:, 1]) >= -1e-12)
    assert f(np.full((1, 3), sig_gray))[0, 1] == pytest.approx(0.41, abs=0.03)
    # Le blanc diffus HLG (75 %) doit etre clair sans etre ecrete, la crete proche de 1.
    assert 0.72 < f(np.full((1, 3), 0.75))[0, 1] < 0.92
    assert f(np.full((1, 3), 1.0))[0, 1] > 0.97
    # Un rouge BT.2020 pur sort dans le gamut 709, sans canal negatif.
    red = f(np.array([[0.75, 0.0, 0.0]]))
    assert red.min() >= 0.0 and red[0, 0] > 0.5


def test_pq_input_transform_maps_reference_white():
    f = input_transform("pq")
    ref = float(tf.pq_inverse_eotf(np.array(203.0)))
    out = f(np.full((1, 3), ref))[0, 1]
    assert 0.68 < out < 0.9


def test_unknown_profile_is_refused():
    with pytest.raises(ValueError):
        input_transform("slog3")


def test_official_lut_lookup(tmp_path):
    for lut in OFFICIAL_LUTS:
        (tmp_path / lut.filename).write_text("LUT_3D_SIZE 2\n", encoding="utf-8")
    pick = lambda p, m: find_official_lut(p, m, tmp_path)[0]  # noqa: E731
    assert pick("dlog", "DJI OsmoPocket4").name == "osmo-pocket-4_dlog_rec709.cube"
    assert pick("dlog", "Osmo Pocket 4").name == "osmo-pocket-4_dlog_rec709.cube"
    assert pick("dlog_m", "DJI Mini 4 Pro").name == "mini-4-pro_dlogm_rec709.cube"
    assert pick("dlog_m", "DJI Air 3S").name == "air-3s_dlogm_rec709.cube"
    assert pick("dlog_m", "DJI Mavic 4 Pro").name == "mavic-4-pro_dlogm_rec709.cube"
    assert pick("dlog", "DJI Mavic 4 Pro").name == "mavic-4-pro_dlog_rec709.cube"
    # D-Log M inconnu : meilleur substitut. D-Log inconnu : formule.
    assert pick("dlog_m", "DJI Avata 2").name == "mini-4-pro_dlogm_rec709.cube"
    assert pick("dlog", "DJI Avata 2") is None
    assert pick("rec709", "DJI OsmoPocket4") is None


# ---------------------------------------------------------------------------
# .cube


def _random_cube(n: int = 9) -> Cube:
    grid = identity_table(n)
    # Fonction non lineaire mais reguliere, pour que l'interpolation compte.
    table = np.stack(
        [grid[..., 0] ** 0.8, 0.5 * grid[..., 1] + 0.5 * grid[..., 0] * grid[..., 2],
         np.sqrt(grid[..., 2]) * (0.6 + 0.4 * grid[..., 1])], axis=-1,
    )
    return Cube(table)


def test_cube_write_read_roundtrip(tmp_path):
    cube = _random_cube()
    path = write_cube(tmp_path / "x.cube", cube, title="essai")
    back = read_cube(path)
    assert back.size == cube.size
    np.testing.assert_allclose(back.table, cube.table, atol=1e-6)
    # Ordre standard : la 2e ligne de donnees est (r=1/(N-1), g=0, b=0).
    data = [l for l in path.read_text().splitlines() if l[:1].isdigit()]
    np.testing.assert_allclose([float(v) for v in data[1].split()], cube.table[1, 0, 0], atol=1e-6)


def test_identity_cube_is_identity_in_both_interpolations():
    cube = Cube(identity_table(5))
    rgb = RNG.random((1000, 3))
    for interp in ("tetrahedral", "trilinear"):
        np.testing.assert_allclose(apply_cube(cube, rgb, interp=interp), rgb, atol=1e-12)


def test_interpolations_agree_on_grid_nodes_and_are_close_between():
    cube = _random_cube(17)
    nodes = identity_table(17).reshape(-1, 3)
    np.testing.assert_allclose(apply_cube(cube, nodes), cube.table.reshape(-1, 3), atol=1e-12)
    rgb = RNG.random((2000, 3))
    tet = apply_cube(cube, rgb, interp="tetrahedral")
    tri = apply_cube(cube, rgb, interp="trilinear")
    assert np.abs(tet - tri).max() < 0.01


# ---------------------------------------------------------------------------
# Courbes et look


def test_monotone_curve_never_overshoots():
    for _ in range(50):
        xs = np.sort(np.concatenate([[0.0, 1.0], RNG.random(5)]))
        ys = np.sort(RNG.random(xs.size))
        c = MonotoneCurve(np.stack([xs, ys], 1))
        v = c(np.linspace(0, 1, 2001))
        assert np.all(np.diff(v) >= -1e-12)
        assert v.min() >= ys.min() - 1e-12 and v.max() <= ys.max() + 1e-12
    # Points d'une courbe en S agressive : toujours pas d'inversion.
    c = MonotoneCurve([[0, 0], [0.2, 0.02], [0.25, 0.4], [0.8, 0.6], [0.85, 0.99], [1, 1]])
    assert np.all(np.diff(c(np.linspace(0, 1, 5001))) >= -1e-12)


def test_neutral_look_is_identity():
    rgb = RNG.random((128, 128, 3))
    out = Look().apply(rgb)
    assert out.shape == rgb.shape
    assert np.abs(out - rgb).max() < 1e-3
    assert np.abs(Look.from_dict({}).apply(rgb) - rgb).max() < 1e-3


def test_look_dict_roundtrip_and_tolerance():
    d = {
        "exposition": 0.3, "contraste": 0.4, "noirs": 0.05, "blancs": 0.95, "roll_off": 0.5,
        "saturation": 1.1, "vibrance": 0.2, "temperature": 0.3, "teinte": -0.1,
        "ombres": {"teinte": 200, "force": 0.3}, "hautes_lumieres": {"teinte": 35, "force": 0.2},
        "hsl": {"orange": {"saturation": 10}, "bleu": {"teinte": -20, "luminance": -10}},
        "courbe": [[0, 0.02], [0.5, 0.5], [1, 0.97]], "teal_orange": 0.5, "melange": 0.8,
        "nom": "ignore", "_finitions": {"grain": 0.2},
    }
    lk = Look.from_dict(d)
    assert Look.from_dict(lk.to_dict()).to_dict() == lk.to_dict()
    out = lk.apply(RNG.random((64, 64, 3)))
    assert out.min() >= 0.0 and out.max() <= 1.0 and np.isfinite(out).all()


def test_strong_look_never_inverts_a_gray_ramp():
    lk = Look.from_dict({
        "exposition": 0.5, "contraste": 1.0, "noirs": 0.15, "blancs": 0.9, "roll_off": 1.0,
        "courbe": [[0, 0], [0.3, 0.2], [0.7, 0.85], [1, 1]],
        "ombres": {"teinte": 200, "force": 1.0}, "teal_orange": 1.0, "saturation": 1.5,
    })
    ramp = np.repeat(np.linspace(0, 1, 1001)[:, None], 3, axis=1)
    y = tf.luma709(lk.apply(ramp))
    assert np.all(np.diff(y) >= -1e-9)
    # Hautes lumieres comprimees en douceur, jamais un palier.
    assert y[-1] <= 0.9 + 1e-9 and y[-1] - y[-50] > 0.0


def test_saturation_spares_skin_tones():
    skin = np.array([[0.80, 0.58, 0.46]])     # carnation claire, teinte ~22°
    sky = np.array([[0.42, 0.58, 0.80]])
    lk = Look(saturation=1.5)

    def chroma_gain(c):
        out = lk.apply(c)
        return np.ptp(out) / np.ptp(c)

    assert chroma_gain(skin) < chroma_gain(sky) - 0.15
    # Hue rotation positive = vers le jaune, et luminance conservee.
    red = np.array([[0.7, 0.2, 0.2]])
    turned = Look.from_dict({"hsl": {"rouge": {"teinte": 100}}}).apply(red)
    assert turned[0, 1] > red[0, 1]
    assert float(tf.luma709(turned)[0]) == pytest.approx(float(tf.luma709(red)[0]), abs=0.02)


def test_temperature_keeps_clipped_whites_white():
    lk = Look(temperature=1.0)
    white = lk.apply(np.ones((1, 3)))
    mid = lk.apply(np.full((1, 3), 0.4))
    assert np.ptp(white) < 0.01
    assert mid[0, 0] > mid[0, 2] + 0.03


# ---------------------------------------------------------------------------
# XMP Lightroom (synthetique : jamais de preset du commerce dans le depot)

_XMP = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
   crs:Exposure2012="+0.30" crs:Contrast2012="+25" crs:Highlights2012="-60"
   crs:Shadows2012="+30" crs:Whites2012="-10" crs:Blacks2012="-15" crs:Clarity2012="+10"
   crs:Vibrance="+20" crs:Saturation="-5"
   crs:HueAdjustmentOrange="-5" crs:SaturationAdjustmentOrange="+12"
   crs:LuminanceAdjustmentBlue="-20" crs:HueAdjustmentGreen="+40"
   crs:SplitToningShadowHue="210" crs:SplitToningShadowSaturation="20"
   crs:ColorGradeHighlightHue="40" crs:ColorGradeHighlightSat="15"
   crs:ColorGradeMidtoneHue="30" crs:ColorGradeMidtoneSat="10"
   crs:ParametricShadows="+10" crs:ParametricLights="-5"
   crs:RedHue="+20" crs:BlueSaturation="+30"
   crs:GrainAmount="25" crs:PostCropVignetteAmount="-30">
   <crs:Name><rdf:Alt><rdf:li xml:lang="x-default">Essai synthetique</rdf:li></rdf:Alt></crs:Name>
   <crs:ToneCurvePV2012><rdf:Seq>
     <rdf:li>0, 12</rdf:li><rdf:li>64, 60</rdf:li><rdf:li>192, 200</rdf:li><rdf:li>255, 245</rdf:li>
   </rdf:Seq></crs:ToneCurvePV2012>
   <crs:ToneCurvePV2012Blue><rdf:Seq>
     <rdf:li>0, 10</rdf:li><rdf:li>255, 250</rdf:li>
   </rdf:Seq></crs:ToneCurvePV2012Blue>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
"""


def test_xmp_preset_becomes_a_coherent_look(tmp_path):
    path = tmp_path / "essai.xmp"
    path.write_text(_XMP, encoding="utf-8")
    d = look_from_xmp(path)
    assert d["_nom"] == "Essai synthetique"
    assert d["exposition"] > 0 and d["contraste"] > 0 and d["roll_off"] > 0
    assert d["vibrance"] == pytest.approx(0.2)
    assert d["hsl"]["orange"]["saturation"] == pytest.approx(12.0)
    assert d["hsl"]["vert"]["teinte"] == pytest.approx(40.0)
    assert d["hsl"]["rouge"]["teinte"] > 0  # etalonnage camera reparti
    assert d["ombres"]["teinte"] == pytest.approx(210.0) and d["ombres"]["force"] == pytest.approx(0.2)
    assert d["hautes_lumieres"]["teinte"] == pytest.approx(40.0)
    assert d["tons_moyens"]["force"] == pytest.approx(0.1)
    ys = [p[1] for p in d["courbe"]]
    assert ys[0] > 0.02 and all(b >= a for a, b in zip(ys, ys[1:]))
    assert d["courbe_b"][0] == [0.0, pytest.approx(10 / 255, abs=1e-3)]
    assert d["_finitions"] == {"grain": 0.25, "vignette": 0.3}
    out = Look.from_dict(d).apply(RNG.random((32, 32, 3)))
    assert out.min() >= 0 and out.max() <= 1


# ---------------------------------------------------------------------------
# Detection de profil


def _metrics_from_frames(frames: list[np.ndarray]) -> FrameMetrics:
    """Memes mesures que collect_metrics, sur des images RGB 8 bits."""
    m = FrameMetrics()
    for rgb in frames:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        n = gray.size
        m.sharpness.append(100.0)
        m.luma_mean.append(float(gray.mean()))
        m.luma_std.append(float(gray.std()))
        m.clip_high.append(float(np.count_nonzero(gray >= 250)) / n)
        m.clip_low.append(float(np.count_nonzero(gray <= 5)) / n)
        m.sat_mean.append(float(hsv[:, :, 1].mean()))
        chan_max = rgb.max(axis=2)
        peak = float(np.percentile(chan_max, 99.9))
        m.luma_low.append(float(np.percentile(gray, 0.5)))
        m.rgb_peak.append(peak)
        m.peak_pile.append(float(np.count_nonzero(chan_max >= peak - 3.0)) / n)
    return m


def _scene(seed: int, haze: float = 0.0) -> np.ndarray:
    """Scene lineaire synthetique : sol, murs ocre, ombres, ciel surexpose."""
    rng = np.random.default_rng(seed)
    h, w = 90, 160
    y = np.linspace(0, 1, h)[:, None, None]
    x = np.linspace(0, 1, w)[None, :, None]
    base = 0.05 + 0.5 * (x * 0.6 + (1 - y) * 0.4)
    ochre = np.array([0.9, 0.55, 0.3])
    scene = base * ochre * (1 + 0.3 * rng.standard_normal((h, w, 1)).clip(-1, 1))
    scene[: h // 3] = np.array([3.0, 4.0, 6.0]) * 4.0  # ciel tres au-dessus du blanc
    scene[-h // 5:, : w // 4] *= 0.05               # ombre profonde
    return scene * (1 - haze) + haze * 0.35


def _to_u8(x: np.ndarray) -> np.ndarray:
    return (np.clip(x, 0, 1) * 255 + 0.5).astype(np.uint8)


_POCKET = SimpleNamespace(color_profile="rec709", bit_depth=10, camera="OSMO",
                          camera_model="DJI OsmoPocket4")
_DRONE = SimpleNamespace(color_profile="rec709", bit_depth=10, camera="DRONE",
                         camera_model="DJI Mini 4 Pro")


def test_dlog_signature_is_detected_from_real_like_frames():
    # Encodage D-Log puis saturation capteur a 0.843 (215/255).
    frames = [_to_u8(np.minimum(tf.dlog_encode(_scene(s)), 0.843)) for s in range(6)]
    m = _metrics_from_frames(frames)
    g = detect_profile(_POCKET, m)
    assert isinstance(g, ProfileGuess)
    assert (g.profile, g.confidence) == ("dlog", "haute"), g.reasons
    assert detect_profile(_DRONE, m).profile == "dlog_m"
    assert detect_log_profile(m, _POCKET) is True


def test_hazy_rec709_scene_is_not_mistaken_for_log():
    # Brume en mode normal : noirs releves, image plate et peu saturee... mais
    # les hautes lumieres montent jusqu'au blanc. Pas de plafond : pas de log.
    frames = []
    for s in range(6):
        lin = _scene(s, haze=0.55)
        disp = tf.bt709_oetf(tf.tone_map_rgb(lin))
        frames.append(_to_u8(disp))
    m = _metrics_from_frames(frames)
    assert np.median(m.luma_low) > 12  # la brume releve bien les noirs
    g = detect_profile(_POCKET, m)
    assert g.profile == "rec709", g.reasons


def test_profile_rules_on_metadata():
    m = FrameMetrics()
    n = 10
    m.sharpness = [100.0] * n
    m.clip_low = [0.0] * n
    m.clip_high = [0.0] * n
    m.luma_std = [25.0] * n
    m.sat_mean = [30.0] * n
    m.luma_low = [40.0] * n
    m.rgb_peak = [215.0] * n
    m.peak_pile = [0.08] * n

    hlg = SimpleNamespace(color_profile="hlg", bit_depth=10, camera="PHONE",
                          camera_model="iPhone 15 Pro")
    assert detect_profile(hlg, m) == ProfileGuess("hlg", "haute", detect_profile(hlg, m).reasons)
    eight = SimpleNamespace(color_profile="rec709", bit_depth=8, camera="OSMO",
                            camera_model="DJI OsmoPocket4")
    assert detect_profile(eight, m).profile == "rec709"
    phone = SimpleNamespace(color_profile="rec709", bit_depth=10, camera="PHONE",
                            camera_model="Pixel 8")
    g = detect_profile(phone, m)
    assert g.profile == "rec709" and g.confidence == "basse"
    # Sans plafond net (pas de haute lumiere saturee) : log, confiance moyenne.
    m.rgb_peak = [160.0] * n
    m.peak_pile = [0.01] * n
    g = detect_profile(_POCKET, m)
    assert (g.profile, g.confidence) == ("dlog", "moyenne")
    # Ciel a 245 : Rec.709 sans ambiguite.
    m.rgb_peak = [245.0] * n
    assert detect_profile(_POCKET, m) .profile == "rec709"
    assert set(PROFILES) == {"rec709", "dlog", "dlog_m", "hlg", "pq"}


def test_effective_profile_prefers_the_manual_choice():
    assert effective_profile({"color_profile": "dlog", "user_color_profile": None}) == "dlog"
    assert effective_profile({"color_profile": "dlog", "user_color_profile": "rec709"}) == "rec709"
    assert effective_profile({"color_profile": "log"}) == "dlog"  # bases anterieures
    assert effective_profile({"color_profile": "inconnu"}) == "rec709"


# ---------------------------------------------------------------------------
# Correction de plan


def _sunset_frames() -> list[np.ndarray]:
    h, w = 90, 160
    y = np.linspace(0, 1, h)[:, None, None]
    sky = np.array([1.0, 0.55, 0.22]) * (0.95 - 0.35 * y)        # orange intense
    ground = np.array([0.35, 0.18, 0.10]) * np.ones((h, w, 1))
    img = np.where(y < 0.6, sky, ground) * np.ones((h, w, 3))
    return [np.clip(img + 0.01 * RNG.standard_normal(img.shape), 0, 1) for _ in range(4)]


def test_balance_keeps_a_sunset_warm():
    it = build_input("rec709")
    frames = _sunset_frames()
    bal, details = solve_balance(frames, it, strength=0.6)
    after = Balance.apply(bal, frames[0])
    r, b = after[..., 0].mean(), after[..., 2].mean()
    assert r > 1.8 * b, details
    assert bal.gains[2] < 1.12, "le bleu ne doit pas etre pousse pour « corriger » le soleil"


def test_balance_corrects_a_cast_on_a_neutral_scene():
    it = build_input("rec709")
    h, w = 90, 160
    gray = np.linspace(0.2, 0.7, w)[None, :, None] * np.ones((h, w, 3))
    cast = np.clip(gray * np.array([0.92, 1.0, 1.12]), 0, 1)  # dominante bleue
    bal, _ = solve_balance([cast] * 3, it, strength=1.0)
    assert bal.gains[2] < bal.gains[0]
    out = bal.apply(cast)
    before = abs(cast[..., 2].mean() - cast[..., 0].mean())
    after = abs(out[..., 2].mean() - out[..., 0].mean())
    assert after < before * 0.5


def test_balance_exposure_is_bounded():
    it = build_input("rec709")
    dark = [np.full((60, 80, 3), 0.03)]
    bal, _ = solve_balance(dark, it)
    assert 0 < bal.exposure <= 1.0
    bright = [np.full((60, 80, 3), 0.97)]
    assert -1.0 <= solve_balance(bright, it)[0].exposure < 0


def test_neutral_balance_is_identity():
    rgb = RNG.random((32, 32, 3))
    np.testing.assert_allclose(Balance().apply(rgb), rgb, atol=1e-12)


# ---------------------------------------------------------------------------
# Cuisson


def test_bake_is_cached_and_neutral_rec709_is_identity(tmp_path):
    p1 = bake_clip_lut(tmp_path, profile="rec709", size=17)
    mtime = p1.stat().st_mtime_ns
    p2 = bake_clip_lut(tmp_path, profile="rec709", size=17)
    assert p1 == p2 and p2.stat().st_mtime_ns == mtime
    np.testing.assert_allclose(read_cube(p1).table, identity_table(17), atol=2e-6)
    p3 = bake_clip_lut(tmp_path, profile="rec709", size=17, look=Look(contraste=0.3))
    assert p3 != p1
    p4 = bake_clip_lut(tmp_path, profile="rec709", size=17, balance=Balance((1.0, 1.0, 1.0), 0.5))
    assert p4 not in (p1, p3)


def test_bake_composes_input_balance_and_look(tmp_path):
    look = Look(contraste=0.25, teal_orange=0.4, roll_off=0.3)
    bal = Balance((1.03, 1.0, 0.96), -0.3)
    path = bake_clip_lut(tmp_path, profile="dlog", camera_model="DJI OsmoPocket4",
                         look=look, balance=bal, size=33)
    from rushcut.color import clip_transform

    f = clip_transform(profile="dlog", camera_model="DJI OsmoPocket4", look=look, balance=bal)
    # Couleurs de scene realistes (chroma moderee), encodees en D-Log : c'est
    # la que vivent les vrais pixels, pas dans les coins satures du cube.
    lum = np.geomspace(0.005, 8.0, 3000)[:, None]
    tint = 1.0 + 0.35 * RNG.uniform(-1, 1, (3000, 3))
    rgb = tf.dlog_encode(lum * tint)
    err = np.abs(apply_cube(read_cube(path), rgb) - f(rgb)) * 255
    assert np.percentile(err, 99) < 2.0 and err.max() < 5.0


def _write_png16(path: Path, rgb: np.ndarray) -> None:
    u16 = (np.clip(rgb, 0, 1) * 65535 + 0.5).astype(np.uint16)
    cv2.imwrite(str(path), cv2.cvtColor(u16, cv2.COLOR_RGB2BGR))


@pytest.mark.ffmpeg
def test_baked_lut_matches_ffmpeg_lut3d(tmp_path):
    from rushcut.ffmpeg import ffmpeg_bin

    # Mire D-Log : degrade de lumiere x teintes, plus du bruit de couleur.
    h, w = 96, 128
    lin = np.geomspace(0.003, 12.0, w)[None, :, None]
    hues = np.stack([np.ones(h), 0.4 + 0.6 * np.linspace(0, 1, h), 1.2 - np.linspace(0, 1, h)], -1)
    scene = lin * hues[:, None, :]
    code = np.clip(tf.dlog_encode(scene) + RNG.normal(0, 0.01, (h, w, 3)), 0, 1)
    src = tmp_path / "mire.png"
    _write_png16(src, code)
    code = cv2.cvtColor(cv2.imread(str(src), cv2.IMREAD_UNCHANGED), cv2.COLOR_BGR2RGB) / 65535.0

    look = Look.from_dict({"contraste": 0.3, "teal_orange": 0.5, "vibrance": 0.2,
                           "ombres": {"teinte": 200, "force": 0.2}, "roll_off": 0.4})
    lut = bake_clip_lut(tmp_path / "cache", profile="dlog", camera_model="DJI OsmoPocket4",
                        look=look, balance=Balance((1.02, 1.0, 0.97), -0.2))
    lut_arg = str(lut).replace("\\", "/").replace(":", r"\:")
    res = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-i", str(src),
         "-vf", f"lut3d=file='{lut_arg}':interp=tetrahedral",
         "-pix_fmt", "rgb48le", "-f", "rawvideo", "pipe:1"],
        capture_output=True, check=True,
    )
    ff = np.frombuffer(res.stdout, dtype="<u2").reshape(h, w, 3) / 65535.0
    ours = apply_cube(read_cube(lut), code)
    diff = np.abs(ff - ours) * 255
    print(f"ecart FFmpeg/numpy : max {diff.max():.3f}/255")
    assert diff.max() <= 2.0, f"ecart max {diff.max():.2f}/255"


@pytest.mark.ffmpeg
def test_measure_balance_on_a_real_sunset_video(tmp_path):
    from rushcut.ffmpeg import ffmpeg_bin

    img = tmp_path / "sunset.png"
    _write_png16(img, _sunset_frames()[0])
    video = tmp_path / "sunset.mp4"
    subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-loop", "1", "-i", str(img),
         "-t", "1", "-r", "25", "-vf", "scale=320:180", "-c:v", "libx264", "-crf", "12",
         "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-colorspace", "bt709", str(video)],
        check=True,
    )
    bal = measure_balance(video, 0.0, 1.0, profile="rec709", samples=3)
    assert isinstance(bal, Balance)
    assert bal.gains[0] / bal.gains[2] > 0.9, bal  # pas de « neutralisation » du soleil


# ---------------------------------------------------------------------------
# Metadonnees et base


def test_camera_model_and_phone_detection():
    from rushcut.probe import _camera, _camera_model

    dji = {"encoder": "DJI OsmoPocket4", "major_brand": "isom"}
    assert _camera_model(dji, {}) == "DJI OsmoPocket4"
    assert _camera(dji, {}, "DJI_0001.MP4") == "OSMO"
    iphone = {"com.apple.quicktime.make": "Apple", "com.apple.quicktime.model": "iPhone 13 mini"}
    assert _camera_model(iphone, {}) == "iPhone 13 mini"
    assert _camera(iphone, {}, "IMG_0001.MOV") == "PHONE"  # « mini » n'est pas un drone
    android = {"com.android.manufacturer": "samsung", "com.android.model": "SM-S918B"}
    assert _camera_model(android, {}) == "samsung SM-S918B"
    assert _camera(android, {}, "x.mp4") == "PHONE"
    reencoded = {"encoder": "Lavf61.1.100"}
    assert _camera_model(reencoded, {}) == ""
    assert _camera(reencoded, {}, "x.mp4") == "AUTRE"


def test_db_migration_adds_color_columns(tmp_path):
    from rushcut.config import Project
    from rushcut.db import open_project

    project = Project(tmp_path)
    project.ensure_dirs()
    old = sqlite3.connect(project.db_path)
    old.execute(
        "CREATE TABLE rushes (id INTEGER PRIMARY KEY, rel_path TEXT NOT NULL, "
        "filename TEXT NOT NULL, content_key TEXT NOT NULL UNIQUE, size_bytes INTEGER NOT NULL, "
        "mtime REAL NOT NULL, color_profile TEXT, camera TEXT, status TEXT NOT NULL DEFAULT 'pending', "
        "shot_at TEXT, is_slowmo INTEGER DEFAULT 0, fps REAL, user_verdict TEXT, user_rating INTEGER)"
    )
    old.execute("INSERT INTO rushes (rel_path, filename, content_key, size_bytes, mtime, "
                "color_profile) VALUES ('a.MP4', 'a.MP4', 'k', 1, 0, 'log')")
    old.commit()
    old.close()
    for _ in range(2):  # idempotent
        with open_project(tmp_path) as db:
            cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(rushes)")}
            assert {"camera_model", "color_confidence", "color_reasons",
                    "user_color_profile"} <= cols
            row = db.conn.execute("SELECT * FROM rushes").fetchone()
            assert row["color_profile"] == "log"
    with open_project(tmp_path) as db:
        row = db.conn.execute("SELECT * FROM rushes").fetchone()
        assert effective_profile(row) == "dlog"
        db.update_rush(row["id"], user_color_profile="rec709")
        assert effective_profile(db.rush(row["id"])) == "rec709"
