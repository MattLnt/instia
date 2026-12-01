"""Interface en ligne de commande du moteur de tri.

Le but est de pouvoir juger la qualite du tri sur de vrais rushs avant
d'ecrire une seule ligne d'interface :

    rushcut tri "D:/Rushs/Maroc"           # tout enchainer
    rushcut revue "D:/Rushs/Maroc"         # voir les decisions
    rushcut plan "D:/Rushs/Maroc" 12       # detail d'un rush
    rushcut export "D:/Rushs/Maroc"        # JSON pour le montage auto
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
)
from rich.table import Table

from .config import SEVERITIES, Settings
from .db import open_project
from .ffmpeg import FfmpegMissing, encoder_diagnostic
from .pipeline import (
    analyze,
    build_proxies,
    build_shot_thumbnails,
    export_clips,
    export_segments,
    mark_duplicates,
    run_all,
    scan,
)

app = typer.Typer(
    add_completion=False,
    help="RushCut — tri automatique des rushs.",
    no_args_is_help=True,
)
console = Console()

VERDICT_STYLE = {
    "keep": ("GARDÉ", "green"),
    "reject": ("REJETÉ", "red"),
    "dup": ("DOUBLON", "yellow"),
}


def _progress_bar():
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeRemainingColumn(),
        console=console,
    )


def _fmt_duration(seconds: float | None) -> str:
    if not seconds:
        return "—"
    total = int(round(seconds))
    if total >= 3600:
        return f"{total // 3600} h {(total % 3600) // 60:02d}"
    return f"{total // 60}:{total % 60:02d}"


def _apply_overrides(
    settings: Settings,
    severity: str | None,
    analysis_fps: float | None,
    hwaccel: str | None,
) -> Settings:
    if severity:
        if severity not in SEVERITIES:
            raise typer.BadParameter(
                f"sévérité inconnue : {severity}. "
                f"Valeurs possibles : {', '.join(SEVERITIES)}"
            )
        settings.severity = severity
    if analysis_fps:
        settings.analysis_fps = analysis_fps
    if hwaccel:
        settings.hwaccel = None if hwaccel == "non" else hwaccel
    return settings


# ---------------------------------------------------------------------------


@app.command("tri")
def cmd_tri(
    dossier: Path = typer.Argument(..., help="Dossier contenant les rushs."),
    severite: Optional[str] = typer.Option(
        None, "--severite", "-s", help="souple | equilibre | strict"
    ),
    sans_proxy: bool = typer.Option(
        False, "--sans-proxy", help="Ne pas générer les proxys de lecture."
    ),
    force: bool = typer.Option(
        False, "--force", help="Réanalyser même les rushs déjà traités."
    ),
    limite: Optional[int] = typer.Option(
        None, "--limite", "-n", help="N'analyser que les N premiers rushs (essai)."
    ),
    fps_analyse: Optional[float] = typer.Option(
        None, "--fps-analyse", help="Images par seconde décodées pour l'analyse."
    ),
    hwaccel: Optional[str] = typer.Option(
        None, "--hwaccel", help="cuda | qsv | non — décodage accéléré."
    ),
) -> None:
    """Enchaîne indexation, analyse, doublons et proxys."""
    try:
        with open_project(dossier) as db:
            settings = _apply_overrides(
                db.settings(), severite, fps_analyse, hwaccel
            )
            db.save_settings(settings)

            console.print(
                Panel(
                    f"[bold]{dossier}[/bold]\n"
                    f"sévérité [cyan]{settings.sev.label}[/cyan] "
                    f"({settings.sev.hint}) · "
                    f"analyse à {settings.analysis_fps:g} i/s · "
                    f"encodage en [cyan]{encoder_diagnostic()}[/cyan]",
                    title="RushCut — tri automatique",
                    border_style="cyan",
                )
            )

            with _progress_bar() as bar:
                task = bar.add_task("démarrage", total=1)

                def on_progress(label: str, done: int, total: int) -> None:
                    bar.update(task, description=label[:46], completed=done, total=max(total, 1))

                result = run_all(
                    db,
                    force=force,
                    with_proxies=not sans_proxy,
                    limit=limite,
                    progress=on_progress,
                )

            _print_summary(db, result)
    except FfmpegMissing as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc


@app.command("index")
def cmd_index(dossier: Path = typer.Argument(...)) -> None:
    """Indexe le dossier sans décoder une seule image (quelques secondes)."""
    with open_project(dossier) as db:
        with _progress_bar() as bar:
            task = bar.add_task("lecture des métadonnées", total=1)
            n = scan(
                db,
                progress=lambda l, d, t: bar.update(
                    task, description=l[:46], completed=d, total=max(t, 1)
                ),
            )
        console.print(f"[green]{n}[/green] rushs indexés.")
        _print_library(db)


@app.command("analyse")
def cmd_analyse(
    dossier: Path = typer.Argument(...),
    force: bool = typer.Option(False, "--force"),
    limite: Optional[int] = typer.Option(None, "--limite", "-n"),
) -> None:
    """Analyse les rushs en attente (découpage en plans + mesures)."""
    with open_project(dossier) as db:
        with _progress_bar() as bar:
            task = bar.add_task("analyse", total=1)
            done, errors = analyze(
                db,
                force=force,
                limit=limite,
                progress=lambda l, d, t: bar.update(
                    task, description=l[:46], completed=d, total=max(t, 1)
                ),
            )
        console.print(f"[green]{done}[/green] analysés, [red]{errors}[/red] en erreur.")
        _print_summary(db, {})


@app.command("doublons")
def cmd_doublons(dossier: Path = typer.Argument(...)) -> None:
    """Recalcule les groupes de doublons."""
    with open_project(dossier) as db:
        n = mark_duplicates(db)
        console.print(f"[yellow]{n}[/yellow] plans marqués comme doublons.")


@app.command("proxys")
def cmd_proxys(
    dossier: Path = typer.Argument(...),
    force: bool = typer.Option(False, "--force"),
) -> None:
    """Génère les proxys de lecture 720p."""
    with open_project(dossier) as db:
        with _progress_bar() as bar:
            task = bar.add_task("proxys", total=1)
            done, errors = build_proxies(
                db,
                force=force,
                progress=lambda l, d, t: bar.update(
                    task, description=l[:46], completed=d, total=max(t, 1)
                ),
            )
        console.print(f"[green]{done}[/green] proxys, [red]{errors}[/red] échecs.")


@app.command("vignettes")
def cmd_vignettes(
    dossier: Path = typer.Argument(...),
    force: bool = typer.Option(False, "--force"),
) -> None:
    """Génère une vignette par plan, pour que l'écran de revue soit instantané."""
    with open_project(dossier) as db:
        with _progress_bar() as bar:
            task = bar.add_task("vignettes", total=1)
            done, errors = build_shot_thumbnails(
                db,
                force=force,
                progress=lambda l, d, t: bar.update(
                    task, description=l[:46], completed=d, total=max(t, 1)
                ),
            )
        console.print(f"[green]{done}[/green] vignettes, [red]{errors}[/red] échecs.")


@app.command("revue")
def cmd_revue(
    dossier: Path = typer.Argument(...),
    verdict: Optional[str] = typer.Option(
        None, "--verdict", "-v", help="keep | reject | dup"
    ),
    limite: int = typer.Option(40, "--limite", "-n"),
) -> None:
    """Liste les décisions du moteur, comme l'écran de revue."""
    with open_project(dossier) as db:
        shots = db.shots()
        if verdict:
            shots = [s for s in shots if (s["user_verdict"] or s["verdict"]) == verdict]

        table = Table(
            title=f"Décisions — {len(shots)} plans",
            header_style="bold",
            box=None,
            padding=(0, 1),
        )
        table.add_column("plan", style="dim", no_wrap=True)
        table.add_column("src", no_wrap=True)
        table.add_column("durée", justify="right", no_wrap=True)
        table.add_column("score", justify="right", no_wrap=True)
        table.add_column("verdict", no_wrap=True)
        table.add_column("raison")

        for s in shots[:limite]:
            label, color = VERDICT_STYLE.get(
                s["user_verdict"] or s["verdict"] or "", ("—", "white")
            )
            score = s["score"] or 0.0
            score_color = "green" if score >= 70 else "yellow" if score >= 45 else "red"
            table.add_row(
                f"{s['filename']} · {s['idx']}",
                ("50p " if s["is_slowmo"] else "") + (s["camera"] or ""),
                f"{s['end_s'] - s['start_s']:.1f} s",
                f"[{score_color}]{score:.0f}[/{score_color}]",
                f"[{color}]{label}[/{color}]",
                s["reason"] or "",
            )
        console.print(table)
        if len(shots) > limite:
            console.print(f"[dim]… {len(shots) - limite} plans de plus "
                          f"(--limite pour en voir davantage)[/dim]")
        _print_summary(db, {})


@app.command("plan")
def cmd_plan(
    dossier: Path = typer.Argument(...),
    rush_id: int = typer.Argument(..., help="Identifiant du rush (colonne id)."),
) -> None:
    """Détail d'un rush : ses plans, leurs mesures, l'explication du verdict."""
    with open_project(dossier) as db:
        rush = db.rush(rush_id)
        if rush is None:
            console.print(f"[red]Aucun rush d'identifiant {rush_id}.[/red]")
            raise typer.Exit(code=1)

        console.print(
            Panel(
                f"[bold]{rush['filename']}[/bold]\n"
                f"{rush['width']}×{rush['height']} · {rush['fps']:g}p · "
                f"{rush['codec']} {rush['bit_depth']} bits · "
                f"profil {rush['color_profile']}\n"
                f"{_fmt_duration(rush['duration_s'])} · {rush['camera']} · "
                f"{rush['day_label'] or '—'} · {rush['shot_at'] or '—'}"
                + ("\n[cyan]50p — candidat au ralenti[/cyan]" if rush["is_slowmo"] else ""),
                border_style="cyan",
            )
        )

        for s in db.shots(rush_id):
            label, color = VERDICT_STYLE.get(s["verdict"] or "", ("—", "white"))
            flags = json.loads(s["flags"] or "[]")
            console.print(
                f"\n[bold]plan {s['idx']}[/bold] "
                f"{s['start_s']:.1f}→{s['end_s']:.1f} s "
                f"[{color}]{label}[/{color}] "
                f"score [bold]{s['score']:.0f}[/bold]"
                + (f" [red]{' '.join(flags)}[/red]" if flags else "")
            )
            console.print(
                f"  netteté {s['sharpness']:.0f} · stabilité {s['stability']:.0f} · "
                f"exposition {s['exposure']:.0f} · composition {s['composition']:.0f} · "
                f"mouvement {s['motion']:.0f}"
            )
            console.print(f"  [dim]{s['why']}[/dim]")
            seg = db.conn.execute(
                "SELECT start_s, end_s, kept FROM segments WHERE shot_id=?", (s["id"],)
            ).fetchone()
            if seg:
                state = "retenu" if seg["kept"] else "écarté"
                console.print(
                    f"  [cyan]segment {state} : {seg['start_s']:.2f} → "
                    f"{seg['end_s']:.2f} s ({seg['end_s'] - seg['start_s']:.1f} s)[/cyan]"
                )


@app.command("bibliotheque")
def cmd_bibliotheque(dossier: Path = typer.Argument(...)) -> None:
    """Liste les rushs indexés, comme la grille de la bibliothèque."""
    with open_project(dossier) as db:
        _print_library(db)


@app.command("export")
def cmd_export(
    dossier: Path = typer.Argument(...),
    sortie: Optional[Path] = typer.Option(
        None, "--sortie", "-o", help="Chemin du JSON (par défaut .rushcut/segments.json)."
    ),
) -> None:
    """Exporte les segments retenus en JSON, entrée du montage automatique."""
    with open_project(dossier) as db:
        out = sortie or (db.project.rushcut_dir / "segments.json")
        path = export_segments(db, out)
        data = json.loads(path.read_text(encoding="utf-8"))
        total = sum(s["duree_s"] for s in data["segments"])
        console.print(
            f"[green]{len(data['segments'])}[/green] segments · "
            f"{_fmt_duration(total)} de matière utile\n[dim]{path}[/dim]"
        )


@app.command("app")
def cmd_app(
    dossier: Path = typer.Argument(..., help="Dossier contenant les rushs."),
    port: int = typer.Option(8756, "--port"),
    sans_navigateur: bool = typer.Option(
        False, "--sans-navigateur", help="Ne pas ouvrir le navigateur."
    ),
) -> None:
    """Lance l'application : serveur local + interface dans le navigateur."""
    import webbrowser

    import uvicorn

    from .server import create_app

    url = f"http://127.0.0.1:{port}"
    console.print(
        Panel(
            f"[bold]{dossier}[/bold]\n"
            f"interface sur [cyan]{url}[/cyan]\n"
            f"[dim]Ctrl+C pour arrêter[/dim]",
            title="RushCut",
            border_style="cyan",
        )
    )
    if not sans_navigateur:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(
        create_app(dossier), host="127.0.0.1", port=port, log_level="warning"
    )


@app.command("fenetre")
def cmd_fenetre(
    dossier: Optional[Path] = typer.Argument(
        None, help="Projet à ouvrir directement (sinon : l'accueil)."
    ),
    port: int = typer.Option(8756, "--port"),
) -> None:
    """Ouvre RushCut dans sa propre fenêtre d'application (sans navigateur)."""
    from .desktop import run

    run(dossier.resolve() if dossier else None, port=port)


LAST_FOLDER_FILE = Path.home() / ".rushcut" / "dernier-dossier.txt"


def _running_project(port: int) -> str | None:
    """Le dossier ouvert par une instance déjà lancée sur ce port, sinon None."""
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/project", timeout=0.8) as r:
            return str(json.loads(r.read().decode("utf-8")).get("root") or "")
    except Exception:  # noqa: BLE001 - rien n'écoute, ou pas RushCut
        return None


def _port_free(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _pick_folder(initial: Path | None) -> Path | None:
    """Fenêtre Windows de choix de dossier, ouverte sur le dernier utilisé."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    chosen = filedialog.askdirectory(
        title="RushCut — choisissez le dossier de rushs",
        initialdir=str(initial) if initial and initial.is_dir() else str(Path.home()),
        mustexist=True,
    )
    root.destroy()
    return Path(chosen) if chosen else None


@app.command("lancer")
def cmd_lancer(
    dossier: Optional[Path] = typer.Argument(
        None, help="Dossier de rushs (sinon une fenêtre propose le dernier utilisé)."
    ),
    port: int = typer.Option(8756, "--port"),
) -> None:
    """Lancement depuis l'icône du Bureau : choix du dossier, puis l'application.

    Si RushCut tourne déjà sur ce dossier, on rouvre simplement le navigateur
    au lieu de lancer une deuxième fois le serveur.
    """
    import webbrowser

    last = None
    if LAST_FOLDER_FILE.is_file():
        last = Path(LAST_FOLDER_FILE.read_text(encoding="utf-8").strip())
    if dossier is None:
        dossier = _pick_folder(last)
        if dossier is None:
            console.print("Aucun dossier choisi.")
            raise typer.Exit()
    dossier = dossier.resolve()
    LAST_FOLDER_FILE.parent.mkdir(parents=True, exist_ok=True)
    LAST_FOLDER_FILE.write_text(str(dossier), encoding="utf-8")

    # Déjà lancé ? On cherche une instance sur ce dossier, sinon un port libre.
    for p in range(port, port + 10):
        running = _running_project(p)
        if running is not None and Path(running).resolve() == dossier:
            console.print(f"RushCut tourne déjà sur ce dossier : http://127.0.0.1:{p}")
            webbrowser.open(f"http://127.0.0.1:{p}")
            return
        if running is None and _port_free(p):
            port = p
            break
    cmd_app(dossier=dossier, port=port, sans_navigateur=False)


@app.command("apercu")
def cmd_apercu(
    dossier: Path = typer.Argument(...),
    limite: Optional[int] = typer.Option(
        20, "--limite", "-n", help="Nombre de segments à extraire (les mieux notés)."
    ),
    hauteur: int = typer.Option(
        720, "--hauteur", help="Hauteur des extraits. 720p suffit pour juger."
    ),
    brut: bool = typer.Option(
        False,
        "--brut",
        help="Extraits en pleine résolution, sans réencodage (fichiers lourds).",
    ),
    sortie: Optional[Path] = typer.Option(None, "--sortie", "-o"),
) -> None:
    """Découpe les segments retenus en fichiers, pour juger le tri à l'œil.

    C'est la commande à lancer après un `tri` : elle produit un dossier de
    petits MP4 nommés par score décroissant. Les regarder est le seul vrai
    test de la qualité du tri.

    Par défaut les extraits sont en 720p, avec une coupe exacte à l'image :
    assez pour juger, et léger sur le disque. `--brut` copie le flux source
    sans perte, mais un extrait de 8 s en 4K pèse une quarantaine de mégaoctets
    et la coupe se cale sur l'image clé la plus proche.
    """
    with open_project(dossier) as db:
        with _progress_bar() as bar:
            task = bar.add_task("découpe", total=1)
            out, done, errors = export_clips(
                db,
                sortie,
                precise=not brut,
                height=None if brut else hauteur,
                limit=limite,
                progress=lambda l, d, t: bar.update(
                    task, description=l[:46], completed=d, total=max(t, 1)
                ),
            )
        console.print(
            f"[green]{done}[/green] segments extraits"
            + (f", [red]{errors}[/red] échecs" if errors else "")
            + f"\n[dim]{out}[/dim]"
        )


@app.command("reglages")
def cmd_reglages(
    dossier: Path = typer.Argument(...),
    severite: Optional[str] = typer.Option(None, "--severite", "-s"),
    fps_analyse: Optional[float] = typer.Option(None, "--fps-analyse"),
    hwaccel: Optional[str] = typer.Option(None, "--hwaccel"),
) -> None:
    """Affiche ou modifie les réglages du projet."""
    with open_project(dossier) as db:
        settings = _apply_overrides(db.settings(), severite, fps_analyse, hwaccel)
        db.save_settings(settings)
        console.print_json(settings.to_json())


# ---------------------------------------------------------------------------


def _print_library(db) -> None:
    rushes = db.rushes()
    table = Table(title=f"Bibliothèque — {len(rushes)} rushs", box=None, padding=(0, 1))
    table.add_column("id", style="dim", justify="right")
    table.add_column("fichier")
    table.add_column("src", no_wrap=True)
    table.add_column("durée", justify="right")
    table.add_column("format", no_wrap=True)
    table.add_column("jour", no_wrap=True)
    table.add_column("plans", justify="right")
    table.add_column("état", no_wrap=True)

    counts = {
        r["rush_id"]: r["n"]
        for r in db.conn.execute(
            "SELECT rush_id, COUNT(*) n FROM shots GROUP BY rush_id"
        ).fetchall()
    }
    state_style = {"analyzed": "green", "pending": "yellow", "error": "red"}
    for r in rushes:
        table.add_row(
            str(r["id"]),
            r["filename"],
            ("50p " if r["is_slowmo"] else "") + (r["camera"] or ""),
            _fmt_duration(r["duration_s"]),
            f"{r['width']}×{r['height']} {r['fps'] or 0:g}p",
            r["day_label"] or "—",
            str(counts.get(r["id"], "—")),
            f"[{state_style.get(r['status'], 'white')}]{r['status']}[/]",
        )
    console.print(table)


def _print_summary(db, result: dict[str, int]) -> None:
    c = db.counts()
    useful = db.conn.execute(
        "SELECT COALESCE(SUM(end_s - start_s), 0) t FROM segments WHERE kept=1"
    ).fetchone()["t"]
    console.print(
        Panel(
            f"[bold]{c['rushes']}[/bold] rushs → "
            f"[bold]{c['shots']}[/bold] plans → "
            f"[bold green]{c['segments']}[/bold green] segments gardés · "
            f"[bold]{_fmt_duration(useful)}[/bold] de matière utile\n"
            f"gardés [green]{c['keep']}[/green] · "
            f"rejetés [red]{c['reject']}[/red] · "
            f"doublons [yellow]{c['dup']}[/yellow]"
            + (f" · erreurs [red]{c['errors']}[/red]" if c["errors"] else ""),
            title="Résumé du tri",
            border_style="green",
        )
    )


# ---------------------------------------------------------------------------
# Reel Instagram en une commande


def _reel_progress():
    """Barre de progression partagée par les commandes de montage."""
    bar = _progress_bar()
    task = bar.add_task("démarrage", total=1)

    def on_progress(label: str, done: int, total: int) -> None:
        bar.update(task, description=label[:46], completed=done, total=max(total, 1))

    return bar, on_progress


def _print_outputs(outputs) -> None:
    for o in outputs:
        lines = [
            f"[bold]{o.style}[/bold] — {len(o.edl.clips)} plans, {o.edl.duration_s:.1f} s",
            f"  {o.edl.note}",
            f"  planche contact : [cyan]{o.contact_sheet}[/cyan]",
            f"  plan de montage : [cyan]{o.plan_json}[/cyan]",
        ]
        if o.video:
            lines.append(f"  vidéo : [green]{o.video}[/green]")
        elif o.render is None:
            lines.append("  vidéo : [dim]non rendue (--dry-run)[/dim]")
        else:
            lines.append("  vidéo : [red]échec du rendu[/red]")
        for w in o.warnings[:6]:
            lines.append(f"  [yellow]! {w}[/yellow]")
        console.print("\n".join(lines))
        table = Table(show_header=True, header_style="bold", box=None, padding=(0, 1))
        for col in ("#", "durée", "source", "pourquoi"):
            table.add_column(col)
        for i, c in enumerate(o.edl.clips, 1):
            table.add_row(str(i), f"{c.timeline_duration_s:.2f} s",
                          Path(c.source).name, c.why[:70])
        console.print(table)


@app.command("reel")
def cmd_reel(
    dossier: Path = typer.Argument(..., help="Dossier contenant les rushs."),
    musique: Optional[Path] = typer.Option(
        None, "--music", "--musique", "-m", help="Fichier audio (mp3, wav, m4a…)."
    ),
    style: str = typer.Option(
        "moody", "--style", "-s",
        help="moody | golden | kodak | blockbuster | all — ou tout preset de presets/.",
    ),
    duree: float = typer.Option(15.0, "--duree", "-d", help="Durée du reel (7 à 60 s)."),
    titre: str = typer.Option("", "--titre", "-t", help="Titre de lieu (ex. « Lisbonne »)."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Planche contact + plan de montage seulement, sans vidéo."
    ),
    best: bool = typer.Option(False, "--best", help="Encodage x264 « slow » (plus long, plus fin)."),
    sortie: Path = typer.Option(Path("exports"), "--sortie", "-o", help="Dossier des exports."),
    letterbox: Optional[float] = typer.Option(
        None, "--letterbox", help="Forcer un ratio de bandes (2.39) ou 0 pour aucune."
    ),
    sans_kenburns: bool = typer.Option(False, "--sans-zoom", help="Pas de zoom lent / zoom sec."),
    calme: bool = typer.Option(False, "--calme", help="Privilégier les plans calmes."),
    energique: bool = typer.Option(False, "--energique", help="Privilégier les plans qui bougent."),
    graine: int = typer.Option(0, "--graine", help="Change les arbitrages à qualité égale."),
) -> None:
    """Monte un reel 9:16 prêt pour Instagram, calé sur la musique."""
    from .montage.reel import ReelRequest, run_reel

    req = ReelRequest(
        folder=dossier, music=musique, style=style, duration_s=duree, title=titre,
        dry_run=dry_run, quality="best" if best else "rapide", out_dir=sortie.resolve(),
        seed=graine, kenburns=not sans_kenburns, letterbox=letterbox,
        energy=-1.0 if calme else (1.0 if energique else 0.0),
    )
    console.print(Panel(
        f"[bold]{dossier}[/bold]\nstyle [cyan]{style}[/cyan] · {duree:g} s · "
        f"musique : {musique.name if musique else 'aucune (tempo virtuel, sans son)'}"
        + (" · [yellow]dry-run[/yellow]" if dry_run else ""),
        title="RushCut — reel", border_style="cyan",
    ))
    try:
        bar, on_progress = _reel_progress()
        with bar:
            outputs = run_reel(req, progress=on_progress)
    except (FfmpegMissing, FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc
    _print_outputs(outputs)
    if not all(o.ok for o in outputs):
        raise typer.Exit(code=1)


@app.command("rendu")
def cmd_rendu(
    plan: Path = typer.Argument(..., help="Plan de montage JSON (à côté de l'export)."),
    best: bool = typer.Option(False, "--best", help="Encodage x264 « slow »."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Planche contact seulement."),
) -> None:
    """Refait la vidéo depuis un plan de montage JSON, éventuellement retouché."""
    from .montage.reel import rerender

    try:
        bar, on_progress = _reel_progress()
        with bar:
            out = rerender(plan, quality="best" if best else "rapide", dry_run=dry_run,
                           progress=on_progress)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc
    _print_outputs([out])


@app.command("remplacer")
def cmd_remplacer(
    plan: Path = typer.Argument(..., help="Plan de montage JSON."),
    numero: int = typer.Argument(..., help="Numéro du plan à remplacer (1 = premier)."),
    segment: Optional[int] = typer.Option(None, "--segment", help="segment_id imposé."),
    rendre: bool = typer.Option(True, "--rendre/--sans-rendu", help="Refaire la vidéo."),
) -> None:
    """Remplace un plan par la meilleure alternative compatible (même durée)."""
    from .montage.reel import replace_clip, rerender

    try:
        new = replace_clip(plan, numero, segment_id=segment)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc
    console.print(f"plan {numero} → [cyan]{Path(new.source).name}[/cyan] "
                  f"({new.start_s:.2f}–{new.end_s:.2f} s)")
    if rendre:
        bar, on_progress = _reel_progress()
        with bar:
            out = rerender(plan, progress=on_progress)
        _print_outputs([out])


@app.command("styles")
def cmd_styles() -> None:
    """Liste les styles (presets YAML) disponibles."""
    from .montage.presets import load_presets

    table = Table(title="Styles disponibles", header_style="bold")
    for col in ("nom", "description", "temps/plan", "finitions", "fichier"):
        table.add_column(col)
    for name, p in sorted(load_presets().items()):
        r, f = p["rythme"], p["finitions"]
        fin = ", ".join(
            f"{k} {v:g}" for k, v in f.items() if k != "fondu_noir_s" and v
        ) or "—"
        table.add_row(name, p["description"], "–".join(map(str, r["beats_par_plan"])),
                      fin, Path(p["source"]).name if p["source"] != "intégré" else "intégré")
    console.print(table)


presets_app = typer.Typer(help="Gestion des presets de style.", no_args_is_help=True)
app.add_typer(presets_app, name="presets")


@presets_app.command("importer")
def cmd_presets_importer(
    source: Path = typer.Argument(..., help="Un fichier .xmp Lightroom, ou un dossier."),
    base: str = typer.Option(
        "cinematique", "--rythme", help="Preset dont on reprend le rythme et les finitions."
    ),
) -> None:
    """Convertit des presets Lightroom (.xmp) en styles RushCut (presets/importes/).

    La conversion est approchée : Lightroom travaille sur des photos RAW avec
    des réglages locaux ; on en reproduit l'esprit (courbes, couleurs, grain)
    dans une LUT vidéo. Les fichiers produits restent sur votre machine.
    """
    import yaml

    from .color import look_from_xmp
    from .montage.presets import REPO_PRESETS, get_preset

    files = sorted(source.rglob("*.xmp")) if source.is_dir() else [source]
    if not files:
        console.print("[red]aucun fichier .xmp trouvé[/red]")
        raise typer.Exit(code=2)
    model = get_preset(base)
    dest = REPO_PRESETS / "importes"
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        try:
            look = look_from_xmp(f)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[yellow]{f.name} ignoré : {exc}[/yellow]")
            continue
        finish = dict(model["finitions"])
        for k, v in (look.pop("_finitions", None) or {}).items():
            finish[k] = float(v)
        from .montage.reel import slug

        name = "lr-" + slug(f.stem)
        payload = {
            "label": f"LR · {f.stem}",
            "description": f"importé de Lightroom ({f.parent.name})",
            "rythme": model["rythme"],
            "couleur": look,
            "finitions": finish,
        }
        (dest / f"{name}.yaml").write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        console.print(f"[green]✓[/green] {f.name} → [cyan]{name}[/cyan]")
    console.print(f"Styles écrits dans {dest} — utilisez-les avec [bold]--style lr-…[/bold]")


@app.command("installer")
def cmd_installer() -> None:
    """Télécharge les LUTs officielles DJI et le modèle de détection de visages."""
    import urllib.request

    from .montage.prepare import OFFICIAL_LUTS

    try:
        from .color import download_official_luts

        got = download_official_luts(OFFICIAL_LUTS)
        console.print(f"[green]✓[/green] LUTs DJI : {OFFICIAL_LUTS} ({got if got else 'ok'})")
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]LUTs DJI : {exc}[/red]")

    models = Path.home() / ".rushcut" / "models"
    models.mkdir(parents=True, exist_ok=True)
    target = models / "face_detection_yunet_2023mar.onnx"
    if target.is_file():
        console.print(f"[green]✓[/green] modèle de visages déjà présent : {target}")
        return
    url = ("https://github.com/opencv/opencv_zoo/raw/main/models/"
           "face_detection_yunet/face_detection_yunet_2023mar.onnx")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            target.write_bytes(r.read())
        console.print(f"[green]✓[/green] modèle de visages : {target}")
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]modèle de visages : {exc}[/red]")


@app.command("demo-test")
def cmd_demo_test(
    dossier: Path = typer.Argument(Path("rushes/demo-test"), help="Où créer les faux rushs."),
) -> None:
    """Fabrique des rushs synthétiques (mires + bips sur le beat) pour tester."""
    from .testmedia import make_project

    make_project(dossier)
    console.print(
        f"[green]✓[/green] rushs de test dans [cyan]{dossier}[/cyan]\n"
        f"  essai : rushcut reel \"{dossier}\" --music \"{dossier / 'musique-test.mp3'}\" "
        f"--style all --duree 15 --titre \"Test\""
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
