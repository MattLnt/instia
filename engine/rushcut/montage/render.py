"""Rendu du montage avec FFmpeg.

Parti pris de qualite : **un seul encodage**. Tout le montage est decrit dans
un unique `filter_complex` — decoupe, recadrage, etalonnage, ralentis, zooms,
transitions, finitions, titres — et FFmpeg encode une seule fois le resultat.
Passer par des fichiers intermediaires couterait une generation de
compression a chaque etape, ce qui se voit sur les aplats et les ciels.

Chaine par plan, dans cet ordre :

    seek precis (-ss/-t) → setpts (ralenti) → fps de sortie
      → crop (cadrage intelligent, en pleine resolution source)
      → lut3d (normalisation camera + equilibrage + look, une seule LUT)
      → zoompan (Ken Burns / zoom sec) ou scale lanczos → taille de la bande

L'ordre compte :
  * le recadrage se fait AVANT l'etalonnage : la LUT ne travaille que sur
    les pixels gardes (trois fois moins qu'une image 4K entiere) ;
  * l'etalonnage se fait AVANT la reduction de taille, en 10 bits, pendant
    qu'on a encore toute l'information d'origine ;
  * `fps` vient AVANT `zoompan`, qui numerote les images sans regarder leurs
    horodatages : un rush 60p non ralenti y passerait sinon a demi-vitesse.

Puis sur le montage assemble (a la taille de la bande d'image) :

    halo (bloom) → vignette → grain → letterbox (pad) → titres → fondu au noir

Le letterbox est pose en dernier pour que ni le halo ni le grain ne debordent
dans les bandes noires : des bandes qui « grouillent » trahissent un trucage.
"""

from __future__ import annotations

import math
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..ffmpeg import ffmpeg_bin, pick_video_encoder
from .models import Clip, Edl, Title

# Polices de titre : un serif fin et élégant, du plus beau au plus courant.
TITLE_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\GARA.TTF",        # Garamond (installée avec Office)
    r"C:\Windows\Fonts\constan.ttf",     # Constantia
    r"C:\Windows\Fonts\georgia.ttf",
    r"C:\Windows\Fonts\times.ttf",
    "/System/Library/Fonts/Supplemental/Didot.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
)
SUBTITLE_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\segoeuil.ttf",    # Segoe UI Light
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)
TITLE_COLOR = "0xF3EEE6"   # ivoire : plus doux qu'un blanc pur sur une image étalonnée

# Réglages d'encodage par niveau de qualité (libx264).
# « apercu » : rendu basse définition pour comparer les variantes dans
# l'application — juste assez fin pour juger rythme, cadrage et couleur.
X264_PRESETS = {"apercu": "ultrafast", "rapide": "veryfast", "best": "slow"}


@dataclass
class RenderResult:
    path: Path
    ok: bool
    duration_s: float
    command: str
    error: str = ""


def _font(candidates: tuple[str, ...]) -> str | None:
    for c in candidates:
        if Path(c).is_file():
            return c
    return None


def _escape_drawtext(text: str) -> str:
    """Echappe un texte pour drawtext, dont la syntaxe est capricieuse."""
    out = text.replace("\\", "\\\\").replace(":", r"\:").replace("'", r"\'")
    return out.replace("%", r"\%")


def _filter_path(path: str | Path) -> str:
    """Chemin utilisable dans un filtre FFmpeg.

    Les deux-points d'une lettre de lecteur Windows sont interpretes comme un
    separateur d'options, y compris a l'interieur de guillemets : sans cet
    echappement, `fontfile='C:/Windows/...'` fait echouer tout le graphe avec
    un « No option name » difficile a relier a sa cause.
    """
    return str(path).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _even(x: float) -> int:
    return max(2, int(round(x / 2.0)) * 2)


def band_size(edl: Edl) -> tuple[int, int]:
    """Taille de la bande d'image : le cadre entier, ou la bande letterbox."""
    lb = float(edl.finish.get("letterbox") or 0.0)
    if lb > 0:
        return edl.width, min(edl.height, _even(edl.width / lb))
    return edl.width, edl.height


# ---------------------------------------------------------------------------
# Recadrage


def _crop_window(src_w: int, src_h: int, aspect: float) -> tuple[int, int]:
    """La plus grande fenetre au ratio `aspect` (largeur/hauteur) dans la source."""
    if src_w / src_h > aspect:
        h = src_h
        w = h * aspect
    else:
        w = src_w
        h = w / aspect
    return min(src_w, _even(w)), min(src_h, _even(h))


def _crop_filter(clip: Clip, aspect: float) -> str | None:
    """Le filtre `crop` du plan, en pleine resolution source.

    Utilise le cadrage intelligent (`rushcut.reframe`) quand le plan en a un ;
    sinon une fenetre centree. Retourne None si les dimensions de la source
    sont inconnues (on retombe alors sur scale+crop au centre).
    """
    if clip.src_w <= 0 or clip.src_h <= 0:
        return None
    duration = max(clip.timeline_duration_s, 0.05)
    if clip.framing:
        try:
            from ..reframe import Framing, crop_filter

            return crop_filter(
                Framing.from_dict(clip.framing), clip.src_w, clip.src_h, aspect, duration
            )
        except Exception:  # noqa: BLE001 - module absent ou cadrage invalide
            pass
    w, h = _crop_window(clip.src_w, clip.src_h, aspect)
    return f"crop={w}:{h}:{(clip.src_w - w) // 2}:{(clip.src_h - h) // 2}"


def _zoom_filter(clip: Clip, bw: int, bh: int, fps: float) -> str:
    """Mise a la taille de la bande, avec zoom lent ou zoom sec si demande.

    `zoompan` reste fluide ici parce qu'il travaille sur la fenetre recadree
    en pleine resolution (1215 px de large pour une source 4K) avant de
    reduire a 1080 : un pas d'un pixel source fait moins d'un pixel de sortie,
    donc aucun tremblement visible.
    """
    if abs(clip.zoom0 - 1.0) < 1e-4 and abs(clip.zoom1 - 1.0) < 1e-4:
        return f"scale={bw}:{bh}:flags=lanczos+accurate_rnd+full_chroma_int"

    z0, z1 = clip.zoom0, clip.zoom1
    if clip.punch:
        # Zoom sec : atteint en ~0,25 s avec une sortie amortie (ease-out cubique).
        frames = max(2.0, 0.25 * fps)
        p = f"min(1,on/{frames:.2f})"
        ease = f"(1-pow(1-{p},3))"
    else:
        frames = max(2.0, clip.timeline_duration_s * fps)
        ease = f"min(1,on/{frames:.2f})"   # vitesse constante : plus « cinéma »
    z = f"{z0:.4f}+({z1 - z0:.4f})*{ease}"
    return (
        f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d=1:s={bw}x{bh}:fps={fps:g}"
    )


def _clip_chain(
    index: int,
    clip: Clip,
    edl: Edl,
    lut_path: Path | None,
) -> str:
    """Le filtre d'un plan, de la source a la taille de la bande."""
    bw, bh = band_size(edl)
    steps = ["setpts=PTS-STARTPTS"]

    if clip.speed != 1.0:
        # setpts dilate le temps : 0.5 = deux fois plus lent.
        steps.append(f"setpts={1.0 / clip.speed:.4f}*PTS")
    steps.append(f"fps={edl.fps:g}")

    crop = _crop_filter(clip, bw / bh)
    if crop:
        steps.append(crop)
    if lut_path is not None:
        steps.append(f"lut3d=file='{_filter_path(lut_path)}':interp=tetrahedral")

    if crop:
        steps.append(_zoom_filter(clip, bw, bh, edl.fps))
    else:
        # Dimensions inconnues : on remplit la bande puis on recentre.
        steps.append(
            f"scale={bw}:{bh}:force_original_aspect_ratio=increase:flags=lanczos"
        )
        steps.append(f"crop={bw}:{bh}")
    steps.append("setsar=1")
    steps.append("format=yuv420p10le")

    return f"[{index}:v]" + ",".join(steps) + f"[v{index}]"


# ---------------------------------------------------------------------------
# Assemblage


def _join_chain(edl: Edl) -> tuple[str, str]:
    """Assemble les plans : concat pour les coupes, xfade pour les fondus.

    xfade chaine deux flux a la fois et demande un offset absolu depuis le
    debut du montage. On tient donc le cumul au fur et a mesure, et chaque
    fondu raccourcit le total de sa propre duree, puisque les deux plans se
    chevauchent.
    """
    n = len(edl.clips)
    if n == 1:
        return "", "[v0]"

    if all(c.transition == "cut" for c in edl.clips[1:]):
        inputs = "".join(f"[v{i}]" for i in range(n))
        return f"{inputs}concat=n={n}:v=1:a=0[vjoin]", "[vjoin]"

    parts: list[str] = []
    current = "[v0]"
    elapsed = edl.clips[0].timeline_duration_s

    for i in range(1, n):
        clip = edl.clips[i]
        out = f"[x{i}]" if i < n - 1 else "[vjoin]"
        if clip.transition == "cut" or clip.transition_s <= 0:
            parts.append(f"{current}[v{i}]concat=n=2:v=1:a=0{out}")
            elapsed += clip.timeline_duration_s
        else:
            dur = min(clip.transition_s, clip.timeline_duration_s * 0.5)
            offset = max(0.0, elapsed - dur)
            parts.append(
                f"{current}[v{i}]xfade=transition={_xfade_name(clip.transition)}"
                f":duration={dur:.3f}:offset={offset:.3f}{out}"
            )
            elapsed = offset + dur + clip.timeline_duration_s - dur
        current = out

    return ";".join(parts), current


def _xfade_name(transition: str) -> str:
    """Nos noms de transition vers ceux du filtre xfade."""
    return {
        "fade": "fade",
        "fadeblack": "fadeblack",
        "wipeleft": "wipeleft",
        "slideup": "slideup",
        "zoom": "zoomin",
    }.get(transition, "fade")


# ---------------------------------------------------------------------------
# Finitions


def _finish_chain(label_in: str, edl: Edl) -> tuple[str, str]:
    """Halo, vignette, grain, letterbox, dans cet ordre. Retourne (filtre, label)."""
    f = edl.finish or {}
    bw, bh = band_size(edl)
    parts: list[str] = []
    cur = label_in

    halo = float(f.get("halo") or 0.0)
    if halo > 0:
        # Bloom : on isole les hautes lumieres, on les floute largement, et on
        # les ajoute en « screen ». En RGB, sinon le mode screen agirait aussi
        # sur la chrominance et virerait les couleurs.
        sigma = max(4.0, bw / 40.0)
        opacity = min(0.85, 0.55 * halo + 0.1)
        parts.append(
            f"{cur}format=gbrp10le,split=2[hb0][hb1];"
            f"[hb1]curves=all='0/0 0.55/0 0.8/0.35 1/1',gblur=sigma={sigma:.1f}[hb2];"
            f"[hb0][hb2]blend=all_mode=screen:all_opacity={opacity:.3f},"
            f"format=yuv420p10le[fhalo]"
        )
        cur = "[fhalo]"

    steps: list[str] = []
    vignette = float(f.get("vignette") or 0.0)
    if vignette > 0:
        # angle : 0 = aucun effet, PI/2 = tres marque. On reste discret.
        angle = 0.15 + 0.55 * min(vignette, 1.0)
        steps.append(f"vignette=angle={angle:.3f}:mode=forward")

    # Passage en 8 bits ici : le grain qui suit sert aussi de tramage, ce qui
    # evite les escaliers dans les degrades de ciel apres la quantification.
    steps.append("format=yuv420p")

    grain = float(f.get("grain") or 0.0)
    if grain > 0:
        strength = max(1, round(3 + 15 * min(grain, 1.0)))
        steps.append(f"noise=c0s={strength}:c0f=t+u:c1s={max(1, strength // 4)}:c1f=t+u"
                     f":c2s={max(1, strength // 4)}:c2f=t+u")

    if bh < edl.height or bw < edl.width:
        steps.append(
            f"pad={edl.width}:{edl.height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )

    parts.append(f"{cur}{','.join(steps)}[ffin]")
    return ";".join(parts), "[ffin]"


def _spaced(text: str) -> str:
    """Capitales espacées, la typographie des titres de voyage soignés.
    drawtext ne sait pas regler l'interlettrage : on l'obtient avec des
    espaces entre les lettres (et trois entre les mots)."""
    words = text.upper().split()
    return "   ".join(" ".join(w) for w in words)


def _titles_chain(label_in: str, titles: list[Title], edl: Edl) -> tuple[str, str]:
    """Incruste les titres. Retourne (filtre, label de sortie)."""
    if not titles:
        return "", label_in

    title_font = _font(TITLE_FONT_CANDIDATES)
    sub_font = _font(SUBTITLE_FONT_CANDIDATES)
    if title_font is None:
        return "", label_in  # pas de police utilisable : on n'invente rien

    bw, bh = band_size(edl)
    size = max(36, edl.width // 17)
    if bh < edl.height:
        # Letterbox : le titre se pose dans la bande noire du bas, centre.
        bar = (edl.height - bh) // 2
        y = f"{edl.height - bar // 2}-text_h/2"
    else:
        y = "h*0.80"

    parts: list[str] = []
    current = label_in
    for i, t in enumerate(titles):
        out = f"[t{i}]"
        start, end = t.at_s, t.at_s + t.duration_s
        fade = min(0.7, t.duration_s / 3)
        alpha = (
            f"if(lt(t,{start:.2f}),0,"
            f"if(lt(t,{start + fade:.2f}),(t-{start:.2f})/{fade:.2f},"
            f"if(lt(t,{end - fade:.2f}),1,"
            f"if(lt(t,{end:.2f}),({end:.2f}-t)/{fade:.2f},0))))"
        )
        draw = (
            f"drawtext=fontfile='{_filter_path(title_font)}'"
            f":text='{_escape_drawtext(_spaced(t.text))}'"
            f":fontcolor={TITLE_COLOR}:fontsize={size}"
            f":x=(w-text_w)/2:y={y}"
            f":alpha='{alpha}'"
            f":shadowcolor=black@0.35:shadowx=0:shadowy=2"
        )
        if t.subtitle and sub_font:
            draw += (
                f",drawtext=fontfile='{_filter_path(sub_font)}'"
                f":text='{_escape_drawtext(t.subtitle.upper())}'"
                f":fontcolor={TITLE_COLOR}@0.85:fontsize={max(18, size // 3)}"
                f":x=(w-text_w)/2:y={y}+{int(size * 1.35)}"
                f":alpha='{alpha}'"
            )
        parts.append(f"{current}{draw}{out}")
        current = out

    return ";".join(parts), current


def _fade_out(label_in: str, edl: Edl) -> tuple[str, str]:
    d = float(edl.finish.get("fondu_noir_s") or 0.0)
    total = edl.duration_s
    if d <= 0 or total <= d + 0.2:
        return "", label_in
    return f"{label_in}fade=t=out:st={total - d:.3f}:d={d:.3f}[vout]", "[vout]"


# ---------------------------------------------------------------------------
# Commande complete


def build_command(
    edl: Edl,
    root: Path,
    out: Path,
    *,
    luts: list[Path | None] | None = None,
    lut_path: Path | None = None,
    log_rushes: set[int] | None = None,
    encoder: str = "libx264",
    quality: str = "rapide",
    hwaccel: str | None = None,
) -> list[str]:
    """Construit la commande FFmpeg complete du montage.

    `luts` donne une LUT par plan (normalisation + equilibrage + look deja
    composes). L'ancien couple `lut_path` / `log_rushes` reste accepte : la
    meme LUT est alors appliquee aux seuls rushs log.
    """
    if luts is None:
        log_rushes = log_rushes or set()
        luts = [lut_path if c.rush_id in log_rushes else None for c in edl.clips]

    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]

    for clip in edl.clips:
        # Seek a l'entree : FFmpeg ne decode que depuis l'image cle precedente
        # au lieu de tout le debut du rush (un rush de 3 min en 4K, c'est long).
        if hwaccel:
            cmd += ["-hwaccel", hwaccel]
        cmd += [
            "-ss", f"{clip.start_s:.3f}",
            "-t", f"{clip.source_duration_s:.3f}",
            "-i", str(root / clip.source),
        ]

    music_index = None
    if edl.music_path:
        music = Path(edl.music_path)
        if music.is_file():
            music_index = len(edl.clips)
            cmd += ["-ss", f"{edl.music_offset_s:.3f}", "-i", str(music)]

    chains = [_clip_chain(i, c, edl, luts[i]) for i, c in enumerate(edl.clips)]
    join, label = _join_chain(edl)
    if join:
        chains.append(join)
    finish, label = _finish_chain(label, edl)
    chains.append(finish)
    titles, label = _titles_chain(label, edl.titles, edl)
    if titles:
        chains.append(titles)
    fade, label = _fade_out(label, edl)
    if fade:
        chains.append(fade)
    # Les propriétés couleur sont portées par les images elles-mêmes : les
    # options -color_* de sortie ne suffisent pas si le graphe les a perdues.
    chains.append(
        f"{label}setparams=color_primaries=bt709:color_trc=bt709"
        f":colorspace=bt709:range=tv[vtag]"
    )
    label = "[vtag]"

    cmd += ["-filter_complex", ";".join(chains)]
    cmd += ["-map", label]

    total = edl.duration_s
    if music_index is not None:
        # La musique est coupee a la longueur de l'image, avec un fondu de
        # sortie cale sur celui de l'image : une musique qui s'arrete net
        # sonne comme une erreur.
        d = max(1.0, float(edl.finish.get("fondu_noir_s") or 1.2))
        cmd += ["-map", f"{music_index}:a"]
        cmd += [
            "-af",
            f"afade=t=in:st=0:d=0.03,afade=t=out:st={max(0.0, total - d):.2f}:d={d:.2f}",
        ]
        cmd += ["-t", f"{total:.3f}"]

    enc, opts = pick_video_encoder(encoder)
    if enc == "libx264":
        opts = [
            "-preset", X264_PRESETS.get(quality, "veryfast"),
            "-crf", "24" if quality == "apercu" else "18",
            "-profile:v", "high",
            "-x264-params", "aq-mode=3",  # protege les aplats sombres et les ciels
        ]
    elif enc == "h264_nvenc":
        opts = ["-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", "19",
                "-profile:v", "high"]
    elif enc == "h264_qsv":
        opts = ["-global_quality", "20", "-profile:v", "high"]

    cmd += ["-c:v", enc, *opts, "-pix_fmt", "yuv420p"]
    # Balises couleur explicites : sans elles, certains lecteurs (et parfois
    # Instagram) interpretent l'image en BT.601 et les teintes glissent.
    cmd += [
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
    ]
    cmd += ["-r", f"{edl.fps:g}"]
    if music_index is not None:
        bitrate = "128k" if quality == "apercu" else "320k"
        cmd += ["-c:a", "aac", "-b:a", bitrate, "-ar", "48000", "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(out)]
    return cmd


def render(
    edl: Edl,
    root: Path,
    out: Path,
    *,
    luts: list[Path | None] | None = None,
    lut_path: Path | None = None,
    log_rushes: set[int] | None = None,
    encoder: str = "libx264",
    quality: str = "rapide",
    hwaccel: str | None = None,
    timeout_s: int = 3600,
) -> RenderResult:
    """Encode le montage. Refuse proprement une liste incoherente."""
    problems = edl.validate()
    if luts is not None and len(luts) != len(edl.clips):
        problems.append("une LUT par plan est attendue")
    if problems:
        return RenderResult(out, False, 0.0, "", "; ".join(problems))

    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_command(
        edl, root, out, luts=luts, lut_path=lut_path, log_rushes=log_rushes,
        encoder=encoder, quality=quality, hwaccel=hwaccel,
    )
    printable = shlex.join(cmd)

    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace", timeout=timeout_s
        )
    except subprocess.TimeoutExpired:
        return RenderResult(out, False, 0.0, printable, "délai de rendu dépassé")

    if res.returncode != 0 or not out.is_file():
        return RenderResult(
            out, False, 0.0, printable, (res.stderr or "").strip()[-1200:]
        )
    return RenderResult(out, True, edl.duration_s, printable)


def frame_command(
    clip: Clip,
    edl: Edl,
    root: Path,
    out_png: Path,
    *,
    lut: Path | None,
    at_s: float | None = None,
) -> list[str]:
    """Une image fixe d'un plan, etalonnee et recadree comme dans le rendu.
    Sert a la planche contact : on valide ce qui sera vraiment a l'ecran."""
    bw, bh = band_size(edl)
    mid = clip.start_s + (clip.source_duration_s * 0.5 if at_s is None else at_s)
    # Les expressions du crop dependent de `t` (temps depuis le debut du
    # plan) : on recale l'horodatage de l'image extraite sur le milieu du plan.
    t_mid = clip.timeline_duration_s / 2
    steps = [f"setpts=PTS-STARTPTS+{t_mid:.3f}/TB"]
    crop = _crop_filter(clip, bw / bh)
    if crop:
        steps.append(crop)
    if lut is not None:
        steps.append(f"lut3d=file='{_filter_path(lut)}':interp=tetrahedral")
    if crop:
        z = (clip.zoom0 + clip.zoom1) / 2
        if abs(z - 1.0) > 1e-4:
            steps.append(f"crop=iw/{z:.4f}:ih/{z:.4f}")
        steps.append(f"scale={bw}:{bh}:flags=lanczos")
    else:
        steps.append(f"scale={bw}:{bh}:force_original_aspect_ratio=increase:flags=lanczos")
        steps.append(f"crop={bw}:{bh}")
    return [
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{mid:.3f}", "-i", str(root / clip.source),
        "-frames:v", "1", "-vf", ",".join(steps), str(out_png),
    ]


def expected_frames(edl: Edl) -> int:
    """Nombre d'images attendu dans le rendu (utile aux tests)."""
    return int(math.floor(edl.duration_s * edl.fps + 0.5))
