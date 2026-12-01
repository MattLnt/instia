"""Rendu du montage avec FFmpeg.

Parti pris de qualite : **un seul encodage**. Tout le montage est decrit dans
un unique `filter_complex` — decoupe, recadrage, etalonnage, ralentis,
transitions, titres — et FFmpeg encode une seule fois le resultat. Passer par
des fichiers intermediaires coûterait une generation de compression a chaque
etape, ce qui se voit sur les aplats et les ciels.

Chaine par plan, dans cet ordre :
    trim → setpts (ralenti) → lut3d (log → Rec.709) → scale/crop → fps/format

L'ordre compte : l'etalonnage se fait avant la reduction de taille, pendant
qu'on a encore toute l'information d'origine.
"""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..ffmpeg import ffmpeg_bin, pick_video_encoder
from .models import Clip, Edl, Title

# Polices de titre, dans l'esprit des covers : serif doré, légende blanche.
TITLE_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\georgia.ttf",
    r"C:\Windows\Fonts\times.ttf",
    r"C:\Windows\Fonts\constan.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
)
SUBTITLE_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)
TITLE_GOLD = "0xd8b36a"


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
    return str(path).replace("\\", "/").replace(":", r"\:")


def _clip_chain(
    index: int,
    clip: Clip,
    edl: Edl,
    lut_path: Path | None,
    apply_lut: bool,
) -> str:
    """Le filtre d'un plan, de la source au format de sortie."""
    w, h = edl.width, edl.height
    steps = [
        f"trim=start={clip.start_s:.3f}:end={clip.end_s:.3f}",
        "setpts=PTS-STARTPTS",
    ]

    if clip.speed != 1.0:
        # setpts dilate le temps : 0.5 = deux fois plus lent.
        steps.append(f"setpts={1.0 / clip.speed:.4f}*PTS")

    if apply_lut and lut_path is not None:
        steps.append(f"lut3d=file='{_filter_path(lut_path)}'")

    # Recadrage « remplir » : on agrandit jusqu'a couvrir le cadre, puis on
    # recentre. Pour du 16:9 vers du 9:16, cela garde le centre de l'image,
    # ce qui est le comportement attendu tant qu'il n'y a pas de suivi de sujet.
    steps.append(
        f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos"
    )
    steps.append(f"crop={w}:{h}")
    steps.append(f"fps={edl.fps}")
    steps.append("setsar=1")
    steps.append("format=yuv420p")

    return f"[{index}:v]" + ",".join(steps) + f"[v{index}]"


def _titles_chain(label_in: str, titles: list[Title], edl: Edl) -> tuple[str, str]:
    """Incruste les titres. Retourne (filtre, label de sortie)."""
    if not titles:
        return "", label_in

    title_font = _font(TITLE_FONT_CANDIDATES)
    sub_font = _font(SUBTITLE_FONT_CANDIDATES)
    if title_font is None:
        return "", label_in  # pas de police utilisable : on n'invente rien

    parts: list[str] = []
    current = label_in
    for i, t in enumerate(titles):
        out = f"[t{i}]"
        start, end = t.at_s, t.at_s + t.duration_s
        # Apparition et disparition en fondu, une demi-seconde chacune.
        alpha = (
            f"if(lt(t,{start:.2f}),0,"
            f"if(lt(t,{start + 0.5:.2f}),(t-{start:.2f})/0.5,"
            f"if(lt(t,{end - 0.5:.2f}),1,"
            f"if(lt(t,{end:.2f}),({end:.2f}-t)/0.5,0))))"
        )
        size = max(40, edl.width // 14)
        draw = (
            f"drawtext=fontfile='{_filter_path(title_font)}'"
            f":text='{_escape_drawtext(t.text)}'"
            f":fontcolor={TITLE_GOLD}:fontsize={size}"
            f":x=(w-text_w)/2:y=h*0.72"
            f":alpha='{alpha}'"
            f":shadowcolor=black@0.5:shadowx=2:shadowy=2"
        )
        if t.subtitle and sub_font:
            draw += (
                f",drawtext=fontfile='{_filter_path(sub_font)}'"
                f":text='{_escape_drawtext(t.subtitle)}'"
                f":fontcolor=white:fontsize={max(20, size // 3)}"
                f":x=(w-text_w)/2:y=h*0.72+{int(size * 1.25)}"
                f":alpha='{alpha}'"
                f":shadowcolor=black@0.5:shadowx=1:shadowy=1"
            )
        parts.append(f"{current}{draw}{out}")
        current = out

    return ";".join(parts), current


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
        return f"{inputs}concat=n={n}:v=1:a=0[vout]", "[vout]"

    parts: list[str] = []
    current = "[v0]"
    elapsed = edl.clips[0].timeline_duration_s

    for i in range(1, n):
        clip = edl.clips[i]
        out = f"[x{i}]" if i < n - 1 else "[vout]"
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


def build_command(
    edl: Edl,
    root: Path,
    out: Path,
    *,
    lut_path: Path | None = None,
    log_rushes: set[int] | None = None,
    encoder: str = "auto",
) -> list[str]:
    """Construit la commande FFmpeg complete du montage."""
    log_rushes = log_rushes or set()
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]

    for clip in edl.clips:
        cmd += ["-i", str(root / clip.source)]

    music_index = None
    if edl.music_path:
        music = Path(edl.music_path)
        if music.is_file():
            music_index = len(edl.clips)
            cmd += ["-ss", f"{edl.music_offset_s:.3f}", "-i", str(music)]

    chains = [
        _clip_chain(i, c, edl, lut_path, c.rush_id in log_rushes)
        for i, c in enumerate(edl.clips)
    ]
    join, label = _join_chain(edl)
    if join:
        chains.append(join)
    titles, label = _titles_chain(label, edl.titles, edl)
    if titles:
        chains.append(titles)

    cmd += ["-filter_complex", ";".join(chains)]
    cmd += ["-map", label]

    if music_index is not None:
        # La musique est coupee a la longueur de l'image, avec un fondu de
        # sortie : une musique qui s'arrete net sonne comme une erreur.
        total = edl.duration_s
        cmd += ["-af", f"afade=t=out:st={max(0.0, total - 1.2):.2f}:d=1.2"]
        cmd += ["-map", f"{music_index}:a"]
        cmd += ["-shortest"]

    enc, opts = pick_video_encoder(encoder)
    if enc == "libx264":
        opts = ["-preset", "slow", "-crf", "18"]
    elif enc == "h264_nvenc":
        opts = ["-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", "19"]
    elif enc == "h264_qsv":
        opts = ["-global_quality", "20"]

    cmd += ["-c:v", enc, *opts, "-pix_fmt", "yuv420p"]
    cmd += ["-r", str(edl.fps)]
    if music_index is not None:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(out)]
    return cmd


def render(
    edl: Edl,
    root: Path,
    out: Path,
    *,
    lut_path: Path | None = None,
    log_rushes: set[int] | None = None,
    encoder: str = "auto",
    timeout_s: int = 1800,
) -> RenderResult:
    """Encode le montage. Refuse proprement une liste incoherente."""
    problems = edl.validate()
    if problems:
        return RenderResult(out, False, 0.0, "", "; ".join(problems))

    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_command(
        edl, root, out, lut_path=lut_path, log_rushes=log_rushes, encoder=encoder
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
            out, False, 0.0, printable, (res.stderr or "").strip()[-800:]
        )
    return RenderResult(out, True, edl.duration_s, printable)
