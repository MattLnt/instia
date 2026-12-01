/**
 * Accueil : les voyages récents, l'import de nouveaux rushs, l'ouverture
 * d'un dossier existant. C'est le premier écran de l'application.
 */

import { useCallback, useEffect, useState } from "react";

import {
  api,
  fmtBytes,
  type ImportSource,
  type Job,
  type RecentProject,
} from "../api";
import { C, MONO, S } from "../theme";

const GOLD = "#d8b36a";

export function Home({
  job,
  onOpened,
}: {
  job: Job | null;
  onOpened: () => void;
}) {
  const [recents, setRecents] = useState<RecentProject[]>([]);
  const [library, setLibrary] = useState("");
  const [sources, setSources] = useState<ImportSource[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [name, setName] = useState("");
  const [showImport, setShowImport] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const p = await api.projects();
      setRecents(p.recents);
      setLibrary(p.library);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Les cartes SD : on les recherche à l'ouverture du panneau d'import, puis
  // toutes les 3 s tant qu'il est ouvert (on branche souvent la carte après).
  useEffect(() => {
    if (!showImport) return;
    let alive = true;
    const scan = async () => {
      try {
        const s = await api.importSources();
        if (alive) setSources(s);
      } catch {
        /* rien de branché, ou lecteur lent : on réessaie */
      }
    };
    void scan();
    const t = window.setInterval(scan, 3000);
    return () => {
      alive = false;
      window.clearInterval(t);
    };
  }, [showImport]);

  const importing = job?.running && (job.stage === "import" || job.stage === "tri");

  const open = async (path: string) => {
    setError(null);
    try {
      await api.openProject(path);
      onOpened();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const openFolder = async () => {
    setBusy(true);
    try {
      const r = await api.pickFolder("Ouvrir un dossier de rushs");
      if (r.path) await open(r.path);
    } finally {
      setBusy(false);
    }
  };

  const addSource = async () => {
    setBusy(true);
    try {
      const r = await api.pickFolder("Dossier contenant les rushs à importer");
      if (r.path && !picked.includes(r.path)) setPicked([...picked, r.path]);
    } finally {
      setBusy(false);
    }
  };

  const toggle = (path: string) =>
    setPicked(picked.includes(path) ? picked.filter((p) => p !== path) : [...picked, path]);

  const startImport = async () => {
    setError(null);
    try {
      await api.importProject({ sources: picked, name });
      setShowImport(false);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div style={{ flexGrow: 1, overflow: "auto", padding: "40px 56px" }}>
      <div style={{ maxWidth: 1180, margin: "0 auto" }}>
        <div style={{ fontSize: 13, letterSpacing: 3, color: GOLD, fontWeight: 600 }}>
          RUSHCUT
        </div>
        <h1 style={{ fontSize: 30, fontWeight: 600, margin: "6px 0 4px" }}>Vos voyages</h1>
        <p style={{ color: C.muted, fontSize: 14, margin: 0 }}>
          Importez vos rushs (Osmo, drone, téléphone) : RushCut trie, garde les
          meilleurs moments et monte un reel prêt pour Instagram.
        </p>

        {/* Actions principales */}
        <div style={{ display: "flex", gap: 16, marginTop: 28 }}>
          <ActionCard
            title="Importer des rushs"
            text="Depuis une carte SD, une caméra branchée ou un dossier. Les vidéos sont copiées, jamais modifiées."
            primary
            onClick={() => setShowImport(!showImport)}
            disabled={!!importing}
          />
          <ActionCard
            title="Ouvrir un dossier"
            text="Un dossier de rushs déjà sur votre PC, sans copie."
            onClick={openFolder}
            disabled={busy || !!importing}
          />
        </div>

        {error && (
          <div
            style={{
              marginTop: 16,
              padding: "10px 14px",
              background: "#3d1f1f",
              border: `1px solid ${C.redDark}`,
              borderRadius: 8,
              color: "#f0a7a3",
              fontSize: 13,
            }}
          >
            {error}
          </div>
        )}

        {/* Import en cours */}
        {importing && job && (
          <div style={{ ...panel, marginTop: 20 }}>
            <div style={{ fontWeight: 600, marginBottom: 10 }}>
              {job.stage === "import" ? "Import des rushs…" : "Tri automatique…"}
            </div>
            <Bar done={job.done} total={job.total} />
            <div style={{ fontSize: 12, color: C.muted, marginTop: 8, fontFamily: MONO }}>
              {job.label}
            </div>
            <div style={{ fontSize: 12, color: C.muted, marginTop: 6 }}>
              Le projet s'ouvrira automatiquement à la fin.
            </div>
          </div>
        )}

        {/* Panneau d'import */}
        {showImport && !importing && (
          <div style={{ ...panel, marginTop: 20 }}>
            <div style={S.sectionLabel}>1 · Sources</div>
            <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 10 }}>
              {sources.length === 0 && (
                <div style={{ fontSize: 13, color: C.muted }}>
                  Aucune carte SD ni caméra détectée. Branchez-en une, ou ajoutez un dossier.
                </div>
              )}
              {sources.map((s) => (
                <Check
                  key={s.path}
                  on={picked.includes(s.path)}
                  onClick={() => toggle(s.path)}
                  label={s.label}
                  hint={`${s.videos} vidéos · ${fmtBytes(s.sizeBytes)} · ${s.path}`}
                />
              ))}
              {picked
                .filter((p) => !sources.some((s) => s.path === p))
                .map((p) => (
                  <Check key={p} on onClick={() => toggle(p)} label={p} hint="dossier" />
                ))}
              <button type="button" style={{ ...S.button, alignSelf: "flex-start" }}
                onClick={addSource} disabled={busy}>
                + Ajouter un dossier source…
              </button>
            </div>

            <div style={{ ...S.sectionLabel, marginTop: 22 }}>2 · Nom du voyage</div>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="ex. Marrakech"
              style={{
                marginTop: 10,
                width: 320,
                height: 38,
                padding: "0 12px",
                background: C.bg,
                color: C.text,
                border: `1px solid ${C.border}`,
                borderRadius: 8,
                fontSize: 14,
              }}
            />
            <div style={{ fontSize: 12, color: C.muted, marginTop: 6, fontFamily: MONO }}>
              → {library}\{name || "…"}
            </div>

            <div style={{ display: "flex", gap: 10, marginTop: 22 }}>
              <button
                type="button"
                style={{
                  ...S.buttonPrimary,
                  opacity: picked.length && name.trim() ? 1 : 0.4,
                }}
                disabled={!picked.length || !name.trim()}
                onClick={startImport}
              >
                Importer et trier
              </button>
              <button type="button" style={S.button} onClick={() => setShowImport(false)}>
                Annuler
              </button>
            </div>
          </div>
        )}

        {/* Projets récents */}
        <div style={{ ...S.sectionLabel, marginTop: 36 }}>Projets récents</div>
        {recents.length === 0 ? (
          <div style={{ color: C.muted, fontSize: 13, marginTop: 12 }}>
            Aucun projet pour l'instant : importez vos premiers rushs.
          </div>
        ) : (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(250px, 1fr))",
              gap: 16,
              marginTop: 14,
            }}
          >
            {recents.map((p) => (
              <ProjectCard
                key={p.path}
                p={p}
                onOpen={() => open(p.path)}
                onForget={async () => {
                  await api.forgetProject(p.path);
                  void load();
                }}
                disabled={!!importing}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

const panel = {
  padding: 20,
  background: C.panel,
  border: `1px solid ${C.border}`,
  borderRadius: 12,
} as const;

function ActionCard(props: {
  title: string;
  text: string;
  primary?: boolean;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={props.onClick}
      disabled={props.disabled}
      style={{
        flex: 1,
        textAlign: "left",
        padding: "22px 24px",
        background: props.primary ? "linear-gradient(135deg,#2a3d3c,#1d2a29)" : C.panel,
        border: `1px solid ${props.primary ? C.accentBorder : C.border}`,
        borderRadius: 12,
        color: C.text,
        cursor: props.disabled ? "default" : "pointer",
        opacity: props.disabled ? 0.5 : 1,
      }}
    >
      <div style={{ fontSize: 17, fontWeight: 600 }}>{props.title}</div>
      <div style={{ fontSize: 13, color: C.textSoft, marginTop: 6, lineHeight: 1.45 }}>
        {props.text}
      </div>
    </button>
  );
}

function Check(props: { on: boolean; label: string; hint: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={props.onClick}
      style={{
        display: "flex",
        alignItems: "center",
        gap: 12,
        padding: "10px 12px",
        background: props.on ? C.accentBg : C.raised,
        border: `1px solid ${props.on ? C.accentBorder : C.border}`,
        borderRadius: 8,
        color: C.text,
        textAlign: "left",
        cursor: "pointer",
      }}
    >
      <span
        style={{
          width: 18,
          height: 18,
          borderRadius: 4,
          border: `2px solid ${props.on ? C.accent : C.muted}`,
          background: props.on ? C.accent : "transparent",
          flexShrink: 0,
        }}
      />
      <span style={{ display: "flex", flexDirection: "column" }}>
        <span style={{ fontSize: 13, fontWeight: 600 }}>{props.label}</span>
        <span style={{ fontSize: 11, color: C.muted, fontFamily: MONO }}>{props.hint}</span>
      </span>
    </button>
  );
}

function ProjectCard(props: {
  p: RecentProject;
  onOpen: () => void;
  onForget: () => void;
  disabled: boolean;
}) {
  const { p } = props;
  const [coverOk, setCoverOk] = useState(true);
  return (
    <div
      style={{
        background: C.panel,
        border: `1px solid ${C.border}`,
        borderRadius: 12,
        overflow: "hidden",
        opacity: p.exists ? 1 : 0.5,
      }}
    >
      <button
        type="button"
        onClick={props.onOpen}
        disabled={!p.exists || props.disabled}
        style={{
          display: "block",
          width: "100%",
          padding: 0,
          border: "none",
          background: "transparent",
          color: C.text,
          textAlign: "left",
          cursor: p.exists ? "pointer" : "default",
        }}
      >
        <div
          style={{
            height: 140,
            background: "linear-gradient(135deg,#23242b,#16171b)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: GOLD,
            fontSize: 32,
            fontWeight: 300,
            letterSpacing: 4,
          }}
        >
          {p.cover && coverOk ? (
            <img
              src={api.projectCoverUrl(p.path)}
              onError={() => setCoverOk(false)}
              alt=""
              style={{ width: "100%", height: 140, objectFit: "cover" }}
            />
          ) : (
            p.name.slice(0, 2).toUpperCase()
          )}
        </div>
        <div style={{ padding: "12px 14px" }}>
          <div style={{ fontSize: 15, fontWeight: 600 }}>{p.name}</div>
          <div style={{ fontSize: 12, color: C.muted, marginTop: 4 }}>
            {p.exists
              ? `${p.videos} vidéos · ${fmtBytes(p.sizeBytes)}${p.analyzed ? " · trié" : ""}`
              : "dossier introuvable"}
          </div>
          <div
            style={{
              fontSize: 11,
              color: C.muted,
              marginTop: 4,
              fontFamily: MONO,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
            title={p.path}
          >
            {p.path}
          </div>
        </div>
      </button>
      <div style={{ padding: "0 14px 12px" }}>
        <button
          type="button"
          onClick={props.onForget}
          style={{
            background: "none",
            border: "none",
            color: C.muted,
            fontSize: 11,
            padding: 0,
            cursor: "pointer",
          }}
        >
          Retirer de la liste
        </button>
      </div>
    </div>
  );
}

function Bar({ done, total }: { done: number; total: number }) {
  return (
    <div style={{ height: 8, background: C.border, borderRadius: 4, overflow: "hidden" }}>
      <div
        style={{
          width: `${total ? Math.min(100, (done / total) * 100) : 0}%`,
          height: 8,
          background: C.accent,
          transition: "width .3s",
        }}
      />
    </div>
  );
}
