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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
