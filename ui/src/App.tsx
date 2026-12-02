import { useCallback, useEffect, useRef, useState } from "react";

import { api, fmtBytes, NoProjectError, type Job, type Project } from "./api";
import { Logo } from "./components/Icons";
import { Home } from "./screens/Home";
import { Library } from "./screens/Library";
import { Montage } from "./screens/Montage";
import { Review } from "./screens/Review";
import { Sort } from "./screens/Sort";
import { C, MONO, S } from "./theme";

type Tab = "accueil" | "biblio" | "tri" | "revue" | "montage";

const TABS: { key: Tab; label: string }[] = [
  { key: "biblio", label: "Bibliothèque" },
  { key: "tri", label: "1 · Tri auto" },
  { key: "revue", label: "2 · Revue" },
  { key: "montage", label: "3 · Montage auto" },
];

export default function App() {
  const [tab, setTab] = useState<Tab>("accueil");
  const [project, setProject] = useState<Project | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Incrémenté après chaque traitement : les écrans s'en servent comme
  // signal pour recharger leurs données sans qu'on ait à les coupler.
  const [version, setVersion] = useState(0);
  const wasRunning = useRef(false);

  const reload = useCallback(async () => {
    try {
      const p = await api.project();
      setProject(p);
      setError(null);
      // Un projet vient d'être ouvert (ou importé) depuis l'accueil.
      setTab((t) => (t === "accueil" ? "biblio" : t));
    } catch (e) {
      if (e instanceof NoProjectError) {
        setProject(null);
        setTab("accueil");
        setError(null);
      } else {
        setError((e as Error).message);
      }
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload, version]);

  // Suivi des traitements en cours. On n'interroge le serveur qu'une fois par
  // seconde quand rien ne tourne, et trois fois par seconde pendant un calcul.
  useEffect(() => {
    let alive = true;
    let timer: number;
    const tick = async () => {
      if (!alive) return;
      try {
        const j = await api.job();
        if (!alive) return;
        setJob(j);
        if (wasRunning.current && !j.running) {
          // Le traitement vient de finir : on rafraîchit tout.
          setVersion((v) => v + 1);
        }
        wasRunning.current = j.running;
        timer = window.setTimeout(tick, j.running ? 350 : 1500);
      } catch {
        timer = window.setTimeout(tick, 2000);
      }
    };
    void tick();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, []);

  const running = job?.running ?? false;

  return (
    <div
      style={{
        height: "100%",
        background: C.bg,
        display: "flex",
        flexDirection: "column",
        overflow: "hidden",
        color: C.text,
      }}
    >
      {/* Barre du haut — reprise de la maquette */}
      <div
        style={{
          height: 52,
          flexShrink: 0,
          display: "flex",
          alignItems: "center",
          gap: 16,
          padding: "0 16px",
          background: C.panel,
          borderBottom: `1px solid ${C.border}`,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <Logo />
          <span style={{ fontWeight: 700, fontSize: 16, letterSpacing: 0.3 }}>
            RushCut
          </span>
        </div>
        <button
          type="button"
          onClick={async () => {
            setTab("accueil");
            try {
              await api.closeProject();
            } catch {
              /* un traitement tourne : on garde le projet, l'accueil s'affiche quand même */
            }
            setProject(null);
          }}
          style={{ ...S.button, height: 30 }}
        >
          Projets
        </button>
        {project && <div style={S.divider} />}

        {project && (
        <div style={{ display: "flex", flexDirection: "column" }}>
          <span style={{ fontSize: 13, fontWeight: 600 }}>
            {project?.name ?? "…"}
          </span>
          <span style={{ fontSize: 11, color: C.muted, fontFamily: MONO }}>
            {project
              ? `${project.root} — ${project.counts.rushes} fichiers · ${fmtBytes(
                  project.totalBytes,
                )}`
              : "chargement…"}
          </span>
        </div>
        )}

        {project && <div style={S.divider} />}
        {project && (
        <div style={{ display: "flex", gap: 4 }}>
          {TABS.map((t) => {
            const on = tab === t.key;
            return (
              <button
                key={t.key}
                type="button"
                onClick={() => setTab(t.key)}
                style={{
                  height: 32,
                  padding: "0 14px",
                  display: "flex",
                  alignItems: "center",
                  fontSize: 13,
                  fontWeight: on ? 600 : 400,
                  color: on ? C.text : C.muted,
                  background: on ? C.accentBg : "transparent",
                  border: `1px solid ${on ? C.accentBorder : "transparent"}`,
                  borderRadius: 6,
                  cursor: "pointer",
                }}
              >
                {t.label}
              </button>
            );
          })}
        </div>
        )}

        <div style={S.grow} />

        {running && job && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 10,
              padding: "6px 12px",
              background: C.raised,
              border: `1px solid ${C.border}`,
              borderRadius: 8,
            }}
          >
            <span style={{ fontSize: 12, color: C.muted }}>{job.stage}</span>
            <div
              style={{
                width: 140,
                height: 6,
                background: C.border,
                borderRadius: 3,
                overflow: "hidden",
              }}
            >
              <div
                style={{
                  width: `${job.total ? (job.done / job.total) * 100 : 0}%`,
                  height: 6,
                  background: C.accent,
                  transition: "width .3s",
                }}
              />
            </div>
            <span style={{ fontSize: 12, fontFamily: MONO }}>
              {job.done}/{job.total}
            </span>
            <span
              style={{
                fontSize: 11,
                color: C.muted,
                maxWidth: 220,
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {job.label}
            </span>
          </div>
        )}
      </div>

      {(error || job?.error) && (
        <div
          style={{
            padding: "8px 16px",
            background: "#3d1f1f",
            borderBottom: `1px solid ${C.redDark}`,
            color: "#f0a7a3",
            fontSize: 12,
            flexShrink: 0,
          }}
        >
          {error ?? job?.error}
        </div>
      )}

      <div style={{ flexGrow: 1, minHeight: 0, display: "flex" }}>
        {(tab === "accueil" || !project) && (
          <Home
            job={job}
            onOpened={() => {
              setTab("biblio");
              setVersion((v) => v + 1);
            }}
          />
        )}
        {project && tab === "biblio" && <Library project={project} version={version} job={job} />}
        {project && tab === "tri" && (
          <Sort
            project={project}
            job={job}
            onChanged={() => setVersion((v) => v + 1)}
          />
        )}
        {project && tab === "montage" && <Montage job={job} />}
        {project && tab === "revue" && (
          <Review
            project={project}
            version={version}
            onChanged={() => setVersion((v) => v + 1)}
          />
        )}
      </div>

      {/* Barre de raccourcis — reprise de la maquette */}
      <div
        style={{
          height: 28,
          flexShrink: 0,
          display: "flex",
          alignItems: "center",
          gap: 18,
          padding: "0 16px",
          background: C.footer,
          borderTop: `1px solid ${C.border}`,
          fontSize: 11,
          color: C.muted,
        }}
      >
        <Shortcut keys="Espace" label="lecture" />
        <Shortcut keys="G / X" label="garder / rejeter" />
        <Shortcut keys="1–5" label="noter" />
        <Shortcut keys="← →" label="plan précédent / suivant" />
        <div style={S.grow} />
        <span>Encodage : {project?.encoder ?? "…"}</span>
      </div>
    </div>
  );
}

function Shortcut({ keys, label }: { keys: string; label: string }) {
  return (
    <span>
      <span style={{ fontFamily: MONO, color: C.text }}>{keys}</span> {label}
    </span>
  );
}
