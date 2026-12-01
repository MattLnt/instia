/**
 * Écran « Revue des décisions » de la maquette.
 *
 * Le principe tenu ici est celui du moteur : rien n'est supprimé. Chaque
 * décision est affichée avec sa raison courte, son explication longue et ses
 * cinq mesures, et se retourne en un clic.
 */

import { useEffect, useMemo, useRef, useState } from "react";

import { api, fmtDuration, type Project, type Shot } from "../api";
import { C, MONO, S, scoreColor, verdictBadge } from "../theme";

type Props = { project: Project | null; version: number; onChanged: () => void };

type TabKey = "all" | "keep" | "reject" | "dup" | "todo";

const TABS: { key: TabKey; label: string; dot: string }[] = [
  { key: "all", label: "Tout", dot: C.muted },
  { key: "keep", label: "Gardés", dot: C.green },
  { key: "reject", label: "Rejetés", dot: C.red },
  { key: "dup", label: "Doublons", dot: C.amber },
  { key: "todo", label: "À trancher", dot: C.accent },
];

const MEASURES: { key: keyof Shot; label: string }[] = [
  { key: "sharpness", label: "Netteté" },
  { key: "stability", label: "Stabilité" },
  { key: "exposure", label: "Exposition" },
  { key: "composition", label: "Composition" },
  { key: "motion", label: "Mouvement" },
];

/**
 * Nombre de cartes affichées d'un coup. Un projet réel compte plusieurs
 * centaines de plans : tout afficher ferait demander autant de vignettes au
 * serveur en même temps, et la grille resterait noire plusieurs minutes.
 */
const PAGE = 60;

export function Review({ project, version, onChanged }: Props) {
  const [shots, setShots] = useState<Shot[]>([]);
  const [tab, setTab] = useState<TabKey>("all");
  const [selected, setSelected] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [shown, setShown] = useState(PAGE);
  const video = useRef<HTMLVideoElement>(null);

  useEffect(() => {
    void api.shots().then(setShots);
  }, [version]);

  const counts = useMemo(() => {
    const effective = (s: Shot) => s.userVerdict ?? s.verdict;
    return {
      all: shots.length,
      keep: shots.filter((s) => effective(s) === "keep").length,
      reject: shots.filter((s) => effective(s) === "reject").length,
      dup: shots.filter((s) => effective(s) === "dup").length,
      todo: shots.filter((s) => !s.userVerdict).length,
    };
  }, [shots]);

  const items = useMemo(() => {
    if (tab === "all") return shots;
    if (tab === "todo") return shots.filter((s) => !s.userVerdict);
    return shots.filter((s) => (s.userVerdict ?? s.verdict) === tab);
  }, [shots, tab]);

  useEffect(() => {
    if (selected == null && items.length) setSelected(items[0].id);
  }, [items, selected]);

  const current = shots.find((s) => s.id === selected) ?? null;

  async function setVerdict(shot: Shot, verdict: string | null) {
    const updated = await api.markShot(shot.id, { user_verdict: verdict });
    setShots((all) => all.map((s) => (s.id === shot.id ? { ...s, ...updated } : s)));
  }

  async function acceptAll() {
    setBusy(true);
    try {
      await api.acceptAll();
      setShots(await api.shots());
      onChanged();
    } finally {
      setBusy(false);
    }
  }

  async function doExport() {
    setBusy(true);
    try {
      const r = await api.exportSegments();
      alert(
        `${r.count} segments exportés (${fmtDuration(r.seconds)} de matière).\n${r.path}`,
      );
    } finally {
      setBusy(false);
    }
  }

  const decided = shots.filter((s) => s.userVerdict).length;

  // Raccourcis : G garde, X rejette, flèches naviguent.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement) return;
      const idx = items.findIndex((s) => s.id === selected);
      if (e.key === "ArrowRight" && idx < items.length - 1) setSelected(items[idx + 1].id);
      else if (e.key === "ArrowLeft" && idx > 0) setSelected(items[idx - 1].id);
      else if (current && e.key.toLowerCase() === "g") void setVerdict(current, "keep");
      else if (current && e.key.toLowerCase() === "x") void setVerdict(current, "reject");
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items, selected, current]);

  return (
    <div style={{ flexGrow: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>
      {/* Résumé du tri */}
      <div
        style={{
          height: 64,
          flexShrink: 0,
          display: "flex",
          alignItems: "center",
          gap: 12,
          padding: "0 16px",
          borderBottom: `1px solid ${C.border}`,
        }}
      >
        {TABS.map((t) => {
          const on = tab === t.key;
          return (
            <button
              key={t.key}
              type="button"
              onClick={() => {
                setTab(t.key);
                setSelected(null);
                setShown(PAGE);
              }}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                height: 38,
                padding: "0 14px",
                background: on ? C.accentBg : C.raised,
                border: `1px solid ${on ? C.accent : C.border}`,
                borderRadius: 8,
                color: C.text,
                cursor: "pointer",
              }}
            >
              <span
                style={{ width: 8, height: 8, borderRadius: 4, background: t.dot }}
              />
              <span style={{ fontSize: 13 }}>{t.label}</span>
              <span style={{ fontSize: 13, fontWeight: 700, fontFamily: MONO }}>
                {counts[t.key]}
              </span>
            </button>
          );
        })}

        <div style={S.grow} />

        <span style={{ fontSize: 12, color: C.muted }}>
          Validés{" "}
          <span style={{ fontFamily: MONO, color: C.text }}>
            {decided} / {shots.length}
          </span>
        </span>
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
              width: `${shots.length ? (decided / shots.length) * 100 : 0}%`,
              height: 6,
              background: C.accent,
            }}
          />
        </div>
        <button type="button" style={S.button} disabled={busy} onClick={() => void acceptAll()}>
          Tout valider tel quel
        </button>
        <button
          type="button"
          style={S.buttonPrimary}
          disabled={busy}
          onClick={() => void doExport()}
        >
          Exporter les segments →
        </button>
      </div>

      <div style={{ flexGrow: 1, display: "flex", minHeight: 0 }}>
        {/* Liste des décisions */}
        <div style={{ flexGrow: 1, minWidth: 0, overflowY: "auto", padding: "14px 16px" }}>
          {items.length === 0 ? (
            <div
              style={{
                height: "100%",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: C.muted,
                fontSize: 13,
              }}
            >
              {shots.length === 0
                ? "Aucun plan analysé. Lancez le tri depuis l'onglet « 1 · Tri auto »."
                : "Rien dans cette catégorie."}
            </div>
          ) : (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))",
                gap: 12,
              }}
            >
              {items.slice(0, shown).map((s) => (
                <DecisionCard
                  key={s.id}
                  shot={s}
                  active={s.id === selected}
                  onPick={() => setSelected(s.id)}
                  onAccept={() => void setVerdict(s, s.userVerdict ? null : (s.verdict ?? "keep"))}
                  onFlip={() =>
                    void setVerdict(
                      s,
                      (s.userVerdict ?? s.verdict) === "keep" ? "reject" : "keep",
                    )
                  }
                />
              ))}
            </div>
          )}

          {items.length > shown && (
            <div style={{ display: "flex", justifyContent: "center", padding: "18px 0 4px" }}>
              <button
                type="button"
                onClick={() => setShown((n) => n + PAGE)}
                style={{ ...S.button, height: 38, padding: "0 20px" }}
              >
                Afficher {Math.min(PAGE, items.length - shown)} plans de plus
                <span style={{ color: C.muted, fontFamily: MONO }}>
                  {shown} / {items.length}
                </span>
              </button>
            </div>
          )}
        </div>

        {/* Détail du plan */}
        <div
          style={{
            width: 420,
            flexShrink: 0,
            background: C.panel,
            borderLeft: `1px solid ${C.border}`,
            display: "flex",
            flexDirection: "column",
            minHeight: 0,
          }}
        >
          {current ? (
            <>
              <div
                style={{
                  position: "relative",
                  width: "100%",
                  aspectRatio: "16 / 9",
                  background: "#000",
                  flexShrink: 0,
                }}
              >
                <video
                  ref={video}
                  key={current.id}
                  src={`${api.mediaUrl(current.rushId)}#t=${current.start.toFixed(2)},${current.end.toFixed(2)}`}
                  controls
                  preload="metadata"
                  style={{ width: "100%", height: "100%", objectFit: "contain" }}
                />
                <span
                  style={{
                    position: "absolute",
                    bottom: 8,
                    left: 8,
                    fontSize: 11,
                    padding: "3px 8px",
                    borderRadius: 4,
                    background: "rgba(0,0,0,0.65)",
                    color: "#fff",
                    pointerEvents: "none",
                  }}
                >
                  Segment proposé · {(current.end - current.start).toFixed(1).replace(".", ",")} s
                </span>
              </div>

              <div
                style={{
                  flexGrow: 1,
                  overflowY: "auto",
                  padding: "14px 16px",
                  display: "flex",
                  flexDirection: "column",
                  gap: 14,
                }}
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                  <span style={{ fontSize: 13, fontWeight: 600, fontFamily: MONO }}>
                    {current.filename} · plan {current.idx}
                  </span>
                  <span style={{ fontSize: 12, color: C.muted }}>
                    {current.camera}
                    {current.isSlowmo ? " 50p" : ""} ·{" "}
                    {(current.end - current.start).toFixed(1).replace(".", ",")} s ·{" "}
                    {current.shotAt ?? "—"}
                  </span>
                </div>

                <div
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    gap: 8,
                    padding: 12,
                    background: C.raised,
                    border: `1px solid ${C.border}`,
                    borderRadius: 8,
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                    }}
                  >
                    <span style={S.sectionLabel}>Pourquoi ce choix</span>
                    <span
                      style={{
                        fontSize: 18,
                        fontWeight: 700,
                        fontFamily: MONO,
                        color: scoreColor(current.score),
                      }}
                    >
                      {current.score?.toFixed(0)}
                      <span style={{ fontSize: 11, color: C.muted }}>/100</span>
                    </span>
                  </div>
                  <span style={{ fontSize: 13, lineHeight: 1.45 }}>{current.why}</span>

                  {MEASURES.map((m) => {
                    const v = (current[m.key] as number | null) ?? 0;
                    return (
                      <div key={m.key} style={{ display: "flex", alignItems: "center", gap: 10 }}>
                        <span style={{ fontSize: 12, color: C.textSoft, width: 96 }}>
                          {m.label}
                        </span>
                        <div
                          style={{
                            flexGrow: 1,
                            height: 6,
                            background: C.border,
                            borderRadius: 3,
                            overflow: "hidden",
                          }}
                        >
                          <div
                            style={{
                              width: `${Math.max(0, Math.min(100, v))}%`,
                              height: 6,
                              background: scoreColor(v),
                            }}
                          />
                        </div>
                        <span
                          style={{
                            fontSize: 11,
                            fontFamily: MONO,
                            width: 24,
                            textAlign: "right",
                          }}
                        >
                          {v.toFixed(0)}
                        </span>
                      </div>
                    );
                  })}
                </div>

                <WindowStrip shot={current} />

                {current.flags.length > 0 && (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {current.flags.map((f) => (
                      <span
                        key={f}
                        style={{
                          fontSize: 11,
                          padding: "4px 8px",
                          borderRadius: 12,
                          background: "#3d1f1f",
                          border: `1px solid ${C.redDark}`,
                          color: "#f0a7a3",
                        }}
                      >
                        {f.replace(/_/g, " ")}
                      </span>
                    ))}
                  </div>
                )}

                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    type="button"
                    onClick={() => void setVerdict(current, "keep")}
                    style={{
                      flexGrow: 1,
                      height: 34,
                      background: current.userVerdict === "keep" ? C.green : C.raised,
                      color: current.userVerdict === "keep" ? C.accentDark : C.text,
                      border: `1px solid ${current.userVerdict === "keep" ? C.green : C.border}`,
                      borderRadius: 8,
                      fontSize: 13,
                      cursor: "pointer",
                    }}
                  >
                    ✓ Garder <span style={{ opacity: 0.7, fontFamily: MONO }}>G</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => void setVerdict(current, "reject")}
                    style={{
                      flexGrow: 1,
                      height: 34,
                      background: current.userVerdict === "reject" ? C.red : C.raised,
                      color: current.userVerdict === "reject" ? C.accentDark : C.text,
                      border: `1px solid ${current.userVerdict === "reject" ? C.red : C.border}`,
                      borderRadius: 8,
                      fontSize: 13,
                      cursor: "pointer",
                    }}
                  >
                    ✕ Rejeter <span style={{ opacity: 0.7, fontFamily: MONO }}>X</span>
                  </button>
                </div>
              </div>
            </>
          ) : (
            <div
              style={{
                flexGrow: 1,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: C.muted,
                fontSize: 13,
                padding: 24,
                textAlign: "center",
              }}
            >
              Sélectionnez un plan pour voir pourquoi le moteur a tranché ainsi.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------

function DecisionCard({
  shot,
  active,
  onPick,
  onAccept,
  onFlip,
}: {
  shot: Shot;
  active: boolean;
  onPick: () => void;
  onAccept: () => void;
  onFlip: () => void;
}) {
  const effective = shot.userVerdict ?? shot.verdict;
  const badge = verdictBadge(effective);
  const label =
    effective === "keep" ? "GARDÉ" : effective === "reject" ? "REJETÉ" : "DOUBLON";
  const flipLabel = effective === "keep" ? "✕ Rejeter" : "✓ Récupérer";

  return (
    <div
      style={{
        background: C.panel,
        border: `1px solid ${active ? C.accent : C.border}`,
        borderRadius: 10,
        overflow: "hidden",
        display: "flex",
        flexDirection: "column",
      }}
    >
      <button
        type="button"
        onClick={onPick}
        aria-label="Voir le plan"
        style={{
          position: "relative",
          width: "100%",
          aspectRatio: "16 / 9",
          // La vignette du rush, déjà en cache, sert de fond : la carte n'est
          // jamais noire pendant que celle du plan se fabrique.
          background: `#000 url(${api.thumbUrl(shot.rushId)}) center / cover no-repeat`,
          border: "none",
          padding: 0,
          cursor: "pointer",
          overflow: "hidden",
        }}
      >
        <img
          src={api.shotThumbUrl(shot.id)}
          alt=""
          loading="lazy"
          style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
        />
        <span
          style={{
            position: "absolute",
            top: 6,
            left: 6,
            fontSize: 10,
            fontWeight: 600,
            padding: "2px 6px",
            borderRadius: 4,
            background: "rgba(0,0,0,0.65)",
            color: "#fff",
          }}
        >
          {shot.camera}
          {shot.isSlowmo ? " 50p" : ""}
        </span>
        <span
          style={{
            position: "absolute",
            top: 6,
            right: 6,
            fontSize: 11,
            fontWeight: 700,
            fontFamily: MONO,
            padding: "2px 7px",
            borderRadius: 4,
            background: "rgba(0,0,0,0.72)",
            color: scoreColor(shot.score),
          }}
        >
          {shot.score?.toFixed(0)}
        </span>
        <span
          style={{
            position: "absolute",
            bottom: 6,
            right: 6,
            fontSize: 10,
            fontFamily: MONO,
            padding: "2px 6px",
            borderRadius: 4,
            background: "rgba(0,0,0,0.65)",
            color: "#fff",
          }}
        >
          {(shot.end - shot.start).toFixed(1).replace(".", ",")} s
        </span>
      </button>

      <div style={{ padding: "8px 10px 10px", display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <span style={badge}>{label}</span>
          <span
            style={{
              fontSize: 11,
              color: C.textSoft,
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
            title={shot.reason ?? ""}
          >
            {shot.reason}
          </span>
        </div>
        <span
          style={{
            fontSize: 10,
            color: C.muted,
            fontFamily: MONO,
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {shot.filename} · plan {shot.idx}
        </span>
        <div style={{ display: "flex", gap: 6 }}>
          <button
            type="button"
            onClick={onAccept}
            style={{
              flexGrow: 1,
              height: 28,
              fontSize: 12,
              background: shot.userVerdict ? C.accentBg : C.raised,
              border: `1px solid ${shot.userVerdict ? C.accent : C.border}`,
              borderRadius: 6,
              color: C.text,
              cursor: "pointer",
            }}
          >
            {shot.userVerdict ? "✓ validé" : "✓ OK"}
          </button>
          <button
            type="button"
            onClick={onFlip}
            style={{
              flexGrow: 1,
              height: 28,
              fontSize: 12,
              background: C.raised,
              border: `1px solid ${C.border}`,
              borderRadius: 6,
              color: C.text,
              cursor: "pointer",
            }}
          >
            {flipLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

/** Bande « fenêtre extraite dans le plan » : début coupé, segments, fin coupée. */
function WindowStrip({ shot }: { shot: Shot }) {
  const span = shot.end - shot.start || 1;
  const segments = shot.segmentList ?? [];
  const kept = segments.filter((s) => s.kept);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <span style={S.sectionLabel}>Fenêtre extraite dans le plan</span>
      <div
        style={{
          position: "relative",
          height: 30,
          background: C.bg,
          border: `1px solid ${C.border}`,
          borderRadius: 4,
          overflow: "hidden",
        }}
      >
        {/* Ce qui n'est pas retenu apparaît en rouge sourd, comme dans la maquette. */}
        <div style={{ position: "absolute", inset: 0, background: "#3a2422" }} />
        {kept.map((s) => (
          <div
            key={s.id}
            style={{
              position: "absolute",
              left: `${((s.start - shot.start) / span) * 100}%`,
              width: `${((s.end - s.start) / span) * 100}%`,
              top: 3,
              bottom: 3,
              background: "rgba(76,201,192,0.3)",
              borderLeft: `2px solid ${C.accent}`,
              borderRight: `2px solid ${C.accent}`,
              borderRadius: 2,
            }}
          />
        ))}
      </div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          fontSize: 11,
          color: C.muted,
        }}
      >
        <span>début de prise</span>
        <span style={{ color: C.accent }}>
          {kept.length === 0
            ? "rien de retenu"
            : kept.length === 1
              ? `segment ${(kept[0].end - kept[0].start).toFixed(1).replace(".", ",")} s`
              : `${kept.length} passages · ${kept
                  .reduce((t, s) => t + (s.end - s.start), 0)
                  .toFixed(1)
                  .replace(".", ",")} s`}
        </span>
        <span>fin de prise</span>
      </div>
    </div>
  );
}
