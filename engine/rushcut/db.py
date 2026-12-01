"""Base SQLite du projet.

Choix de robustesse :
  * WAL + synchronous=NORMAL : on survit a un crash ou a une coupure sans
    perdre l'index deja construit.
  * content_key unique par fichier (taille + mtime + empreinte partielle) :
    relancer l'analyse ne retraite que ce qui a change.
  * Les decisions de l'IA et celles de l'utilisateur vivent dans des colonnes
    distinctes (verdict / user_verdict) : reanalyser n'ecrase jamais un
    choix humain.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable

from .config import Project, Settings

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rushes (
    id            INTEGER PRIMARY KEY,
    rel_path      TEXT NOT NULL,
    filename      TEXT NOT NULL,
    content_key   TEXT NOT NULL UNIQUE,
    size_bytes    INTEGER NOT NULL,
    mtime         REAL NOT NULL,
    -- metadonnees issues de ffprobe
    duration_s    REAL,
    width         INTEGER,
    height        INTEGER,
    fps           REAL,
    codec         TEXT,
    pix_fmt       TEXT,
    bit_depth     INTEGER,
    color_profile TEXT,
    color_confidence TEXT,
    color_reasons TEXT,
    rotation      INTEGER DEFAULT 0,
    has_audio     INTEGER DEFAULT 0,
    camera        TEXT,
    camera_model  TEXT,
    shot_at       TEXT,
    day_label     TEXT,
    is_slowmo     INTEGER DEFAULT 0,
    probe_json    TEXT,
    -- etat du pipeline
    status        TEXT NOT NULL DEFAULT 'pending',
    error         TEXT,
    analyzed_at   TEXT,
    proxy_rel     TEXT,
    thumb_rel     TEXT,
    -- choix utilisateur (jamais ecrase par une reanalyse)
    user_verdict  TEXT,
    user_rating   INTEGER,
    user_color_profile TEXT
);
CREATE INDEX IF NOT EXISTS idx_rushes_status ON rushes(status);
CREATE INDEX IF NOT EXISTS idx_rushes_shot_at ON rushes(shot_at);

CREATE TABLE IF NOT EXISTS shots (
    id            INTEGER PRIMARY KEY,
    rush_id       INTEGER NOT NULL REFERENCES rushes(id) ON DELETE CASCADE,
    idx           INTEGER NOT NULL,
    start_s       REAL NOT NULL,
    end_s         REAL NOT NULL,
    sharpness     REAL,
    stability     REAL,
    exposure      REAL,
    composition   REAL,
    motion        REAL,
    shake_raw     REAL,
    clip_high     REAL,
    clip_low      REAL,
    luma_mean     REAL,
    luma_std      REAL,
    score         REAL,
    phash         TEXT,
    flags         TEXT,
    verdict       TEXT,
    reason        TEXT,
    why           TEXT,
    dup_of        INTEGER REFERENCES shots(id) ON DELETE SET NULL,
    user_verdict  TEXT,
    user_rating   INTEGER,
    UNIQUE (rush_id, idx)
);
CREATE INDEX IF NOT EXISTS idx_shots_rush ON shots(rush_id);
CREATE INDEX IF NOT EXISTS idx_shots_verdict ON shots(verdict);
CREATE INDEX IF NOT EXISTS idx_shots_score ON shots(score DESC);

CREATE TABLE IF NOT EXISTS segments (
    id         INTEGER PRIMARY KEY,
    shot_id    INTEGER NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
    rush_id    INTEGER NOT NULL REFERENCES rushes(id) ON DELETE CASCADE,
    start_s    REAL NOT NULL,
    end_s      REAL NOT NULL,
    score      REAL,
    origin     TEXT NOT NULL DEFAULT 'auto',
    kept       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_segments_shot ON segments(shot_id);
CREATE INDEX IF NOT EXISTS idx_segments_rush ON segments(rush_id);

CREATE TABLE IF NOT EXISTS tags (
    id         INTEGER PRIMARY KEY,
    rush_id    INTEGER REFERENCES rushes(id) ON DELETE CASCADE,
    shot_id    INTEGER REFERENCES shots(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'ia',
    confidence REAL
);
CREATE INDEX IF NOT EXISTS idx_tags_shot ON tags(shot_id);
CREATE INDEX IF NOT EXISTS idx_tags_name ON tags(name);

-- Journal des passes d'analyse : sert a reprendre apres interruption et a
-- expliquer, en revue, avec quels reglages une decision a ete prise.
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    stage         TEXT NOT NULL,
    settings_json TEXT,
    n_total       INTEGER DEFAULT 0,
    n_done        INTEGER DEFAULT 0,
    n_error       INTEGER DEFAULT 0,
    note          TEXT
);
"""

# Colonnes ajoutees apres la premiere version du schema. `CREATE TABLE IF NOT
# EXISTS` ne touche pas une table existante : les bases deja creees les
# recoivent par ALTER TABLE au demarrage (voir Db._migrate).
_ADDED_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "rushes": (
        ("camera_model", "TEXT"),
        ("color_confidence", "TEXT"),
        ("color_reasons", "TEXT"),
        # Choix manuel du profil couleur : jamais ecrase par une reanalyse.
        ("user_color_profile", "TEXT"),
    ),
}


class Db:
    """Connexion a la base d'un projet, avec les acces dont le moteur a besoin."""

    def __init__(self, project: Project) -> None:
        self.project = project
        project.ensure_dirs()
        self.conn = sqlite3.connect(project.db_path, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self._init_meta()

    # -- cycle de vie ------------------------------------------------------
    def _migrate(self) -> None:
        """Ajoute les colonnes manquantes. Idempotent : sans effet sur une base a jour."""
        for table, columns in _ADDED_COLUMNS.items():
            present = {
                r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            for name, decl in columns:
                if name not in present:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self.conn.commit()

    def _init_meta(self) -> None:
        if self.get_meta("schema_version") is None:
            self.set_meta("schema_version", str(SCHEMA_VERSION))
            self.set_meta("root", str(self.project.root))
        self.conn.commit()

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    def __enter__(self) -> "Db":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- meta --------------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def settings(self) -> Settings:
        raw = self.get_meta("settings")
        return Settings.from_json(raw) if raw else Settings()

    def save_settings(self, settings: Settings) -> None:
        self.set_meta("settings", settings.to_json())
        self.conn.commit()

    # -- rushes ------------------------------------------------------------
    def upsert_rush(self, **cols: Any) -> int:
        """Insere ou met a jour un rush, identifie par content_key."""
        keys = list(cols)
        placeholders = ", ".join("?" for _ in keys)
        updates = ", ".join(f"{k}=excluded.{k}" for k in keys if k != "content_key")
        sql = (
            f"INSERT INTO rushes ({', '.join(keys)}) VALUES ({placeholders}) "
            f"ON CONFLICT(content_key) DO UPDATE SET {updates} "
            f"RETURNING id"
        )
        row = self.conn.execute(sql, [cols[k] for k in keys]).fetchone()
        self.conn.commit()
        return int(row["id"])

    def rush(self, rush_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM rushes WHERE id=?", (rush_id,)).fetchone()

    def rushes(self, status: str | None = None) -> list[sqlite3.Row]:
        if status:
            sql = "SELECT * FROM rushes WHERE status=? ORDER BY shot_at, filename"
            return self.conn.execute(sql, (status,)).fetchall()
        return self.conn.execute(
            "SELECT * FROM rushes ORDER BY shot_at, filename"
        ).fetchall()

    def set_rush_status(self, rush_id: int, status: str, error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE rushes SET status=?, error=? WHERE id=?", (status, error, rush_id)
        )
        self.conn.commit()

    def update_rush(self, rush_id: int, **cols: Any) -> None:
        if not cols:
            return
        assignments = ", ".join(f"{k}=?" for k in cols)
        self.conn.execute(
            f"UPDATE rushes SET {assignments} WHERE id=?",
            [*cols.values(), rush_id],
        )
        self.conn.commit()

    # -- plans -------------------------------------------------------------
    def replace_shots(self, rush_id: int, shots: Iterable[dict[str, Any]]) -> list[int]:
        """Remplace les plans d'un rush en conservant les choix utilisateur.

        Les choix humains sont reappliques par numero de plan quand les bornes
        temporelles n'ont pas bouge de plus de 0,25 s.
        """
        previous = {
            r["idx"]: r
            for r in self.conn.execute(
                "SELECT idx, start_s, end_s, user_verdict, user_rating "
                "FROM shots WHERE rush_id=?",
                (rush_id,),
            ).fetchall()
        }
        self.conn.execute("DELETE FROM shots WHERE rush_id=?", (rush_id,))
        ids: list[int] = []
        for shot in shots:
            cols = dict(shot, rush_id=rush_id)
            old = previous.get(cols["idx"])
            if (
                old is not None
                and abs(old["start_s"] - cols["start_s"]) < 0.25
                and abs(old["end_s"] - cols["end_s"]) < 0.25
            ):
                cols.setdefault("user_verdict", old["user_verdict"])
                cols.setdefault("user_rating", old["user_rating"])
            keys = list(cols)
            sql = (
                f"INSERT INTO shots ({', '.join(keys)}) "
                f"VALUES ({', '.join('?' for _ in keys)}) RETURNING id"
            )
            row = self.conn.execute(sql, [cols[k] for k in keys]).fetchone()
            ids.append(int(row["id"]))
        self.conn.commit()
        return ids

    def update_shot(self, shot_id: int, **cols: Any) -> None:
        if not cols:
            return
        assignments = ", ".join(f"{k}=?" for k in cols)
        self.conn.execute(
            f"UPDATE shots SET {assignments} WHERE id=?", [*cols.values(), shot_id]
        )

    def shots(self, rush_id: int | None = None) -> list[sqlite3.Row]:
        if rush_id is None:
            return self.conn.execute(
                "SELECT s.*, r.filename, r.shot_at, r.camera, r.is_slowmo, r.fps "
                "FROM shots s JOIN rushes r ON r.id = s.rush_id "
                "ORDER BY r.shot_at, r.filename, s.idx"
            ).fetchall()
        return self.conn.execute(
            "SELECT * FROM shots WHERE rush_id=? ORDER BY idx", (rush_id,)
        ).fetchall()

    # -- segments ----------------------------------------------------------
    def replace_segments(self, rush_id: int, segments: Iterable[dict[str, Any]]) -> None:
        self.conn.execute(
            "DELETE FROM segments WHERE rush_id=? AND origin='auto'", (rush_id,)
        )
        for seg in segments:
            cols = dict(seg, rush_id=rush_id)
            keys = list(cols)
            self.conn.execute(
                f"INSERT INTO segments ({', '.join(keys)}) "
                f"VALUES ({', '.join('?' for _ in keys)})",
                [cols[k] for k in keys],
            )
        self.conn.commit()

    # -- runs --------------------------------------------------------------
    def start_run(self, stage: str, n_total: int, settings: Settings) -> int:
        row = self.conn.execute(
            "INSERT INTO runs (started_at, stage, settings_json, n_total) "
            "VALUES (datetime('now'), ?, ?, ?) RETURNING id",
            (stage, settings.to_json(), n_total),
        ).fetchone()
        self.conn.commit()
        return int(row["id"])

    def finish_run(self, run_id: int, n_done: int, n_error: int, note: str = "") -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=datetime('now'), n_done=?, n_error=?, note=? "
            "WHERE id=?",
            (n_done, n_error, note, run_id),
        )
        self.conn.commit()

    # -- resume ------------------------------------------------------------
    def counts(self) -> dict[str, int]:
        def one(sql: str) -> int:
            return int(self.conn.execute(sql).fetchone()["c"])

        return {
            "rushes": one("SELECT COUNT(*) c FROM rushes"),
            "analyzed": one("SELECT COUNT(*) c FROM rushes WHERE status='analyzed'"),
            "errors": one("SELECT COUNT(*) c FROM rushes WHERE status='error'"),
            "shots": one("SELECT COUNT(*) c FROM shots"),
            "keep": one("SELECT COUNT(*) c FROM shots WHERE verdict='keep'"),
            "reject": one("SELECT COUNT(*) c FROM shots WHERE verdict='reject'"),
            "dup": one("SELECT COUNT(*) c FROM shots WHERE verdict='dup'"),
            "segments": one("SELECT COUNT(*) c FROM segments WHERE kept=1"),
        }


def open_project(root: str | Path) -> Db:
    return Db(Project(Path(root).expanduser().resolve()))
