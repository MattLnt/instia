/**
 * Écran « Bibliothèque — tri manuel & découpe fine » de la maquette.
 * Structure et styles repris du board fourni ; les données sont réelles.
 */

import { useEffect, useMemo, useRef, useState } from "react";

import {
  api,
  fmtDuration,
  fmtTimecode,
  type Job,
  type Project,
  type Rush,
  type RushDetail,
} from "../api";
import { Grid, List, Play, Search } from "../components/Icons";
import { C, MONO, S, pill, scoreColor } from "../theme";

type Props = { project: Project | null; version: number; job: Job | null };

const STATUS = [
  { key: "all", label: "Tous", dot: "transparent" },
  { key: "keep", label: "Gardés", dot: C.green },
  { key: "reject", label: "Rejetés", dot: C.red },
  { key: "todo", label: "Non triés", dot: "transparent" },
] as const;

type StatusKey = (typeof STATUS)[number]["key"];

export function Library({ project, version, job }: Props) {
  const [rushes, setRushes] = useState<Rush[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [detail, setDetail] = useState<RushDetail | null>(null);
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<StatusKey>("all");
  const [day, setDay] = useState<string | null>(null);
  const [cameras, setCameras] = useState<Set<string>>(new Set());
  const [slowmoOnly, setSlowmoOnly] = useState(false);
  const [hideBlurry, setHideBlurry] = useState(false);
  const [view, setView] = useState<"grid" | "list">("grid");
  const [currentTime, setCurrentTime] = useState(0);
  const video = useRef<HTMLVideoElement>(null);

  useEffect(() => {
    void api.rushes().then(setRushes);
  }, [version]);

  // Pendant le tri, les rushs apparaissent au fur et à mesure.
  const sorting = job?.running ?? false;
  useEffect(() => {
    if (!sorting) return;
    const t = window.setInterval(() => void api.rushes().then(setRushes), 3000);
    return () => window.clearInterval(t);
  }, [sorting]);

  useEffect(() => {
    if (selected == null) {
      setDetail(null);
      return;
    }
    void api.rush(selected).then(setDetail);
  }, [selected, version]);

  // Première sélection automatique, pour que l'écran ne soit jamais vide.
  useEffect(() => {
    if (selected == null && rushes.length) setSelected(rushes[0].id);
  }, [rushes, selected]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return rushes.filter((r) => {
      if (q && !r.filename.toLowerCase().includes(q)) return false;
      if (day && r.day !== day) return false;
      if (slowmoOnly && !r.isSlowmo) return false;
      if (cameras.size && !cameras.has(r.camera)) return false;
      if (hideBlurry && r.status === "analyzed" && r.segments === 0) return false;
      if (status === "keep" && r.userVerdict !== "keep") return false;
      if (status === "reject" && r.userVerdict !== "reject") return false;
      if (status === "todo" && r.userVerdict) return false;
      return true;
    });
  }, [rushes, search, day, slowmoOnly, cameras, hideBlurry, status]);

  const counts = useMemo(
    () => ({
      all: rushes.length,
      keep: rushes.filter((r) => r.userVerdict === "keep").length,
      reject: rushes.filter((r) => r.userVerdict === "reject").length,
      todo: rushes.filter((r) => !r.userVerdict).length,
    }),
    [rushes],
  );

  async function mark(verdict: "keep" | "reject") {
    if (!detail) return;
    const next = detail.userVerdict === verdict ? null : verdict;
    const updated = await api.markRush(detail.id, { user_verdict: next });
    setDetail({ ...detail, userVerdict: updated.userVerdict });
    setRushes((rs) => rs.map((r) => (r.id === updated.id ? { ...r, ...updated } : r)));
  }

  async function rate(stars: number) {
    if (!detail) return;
    const next = detail.userRating === stars ? null : stars;
    const updated = await api.markRush(detail.id, { user_rating: next });
    setDetail({ ...detail, userRating: updated.userRating });
    setRushes((rs) => rs.map((r) => (r.id === updated.id ? { ...r, ...updated } : r)));
  }

  // Raccourcis clavier de la maquette.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement) return;
      const idx = filtered.findIndex((r) => r.id === selected);
      if (e.key === "ArrowRight" && idx < filtered.length - 1)
        setSelected(filtered[idx + 1].id);
      else if (e.key === "ArrowLeft" && idx > 0) setSelected(filtered[idx - 1].id);
      else if (e.key.toLowerCase() === "g") void mark("keep");
      else if (e.key.toLowerCase() === "x") void mark("reject");
      else if (/^[1-5]$/.test(e.key)) void rate(Number(e.key));
      else if (e.key === " " && video.current) {
        e.preventDefault();
        if (video.current.paused) void video.current.play();
        else video.current.pause();
      } else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [filtered, selected, detail]);

  return (
    <div
      style={{
        flexGrow: 1,
        minWidth: 0,
        display: "flex",
        flexDirection: "column",
        minHeight: 0,
      }}
    >
      {/* Zone centrale : filtres · grille · lecteur */}
      <div style={{ flexGrow: 1, display: "flex", minHeight: 0 }}>
      {/* Barre latérale filtres */}
      <div
        style={{
          width: 232,
          flexShrink: 0,
          background: C.panel,
          borderRight: `1px solid ${C.border}`,
          padding: "16px 14px",
          display: "flex",
          flexDirection: "column",
          gap: 20,
          overflowY: "auto",
          boxSizing: "border-box",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            height: 34,
            padding: "0 10px",
            background: C.bg,
            border: `1px solid ${C.border}`,
            borderRadius: 8,
          }}
        >
          <Search />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Rechercher un fichier…"
            style={{
              flexGrow: 1,
              minWidth: 0,
              background: "transparent",
              border: "none",
              outline: "none",
              color: C.text,
              fontSize: 12,
              fontFamily: "inherit",
            }}
          />
        </div>

        <Section title="Statut">
          {STATUS.map((s) => {
            const on = status === s.key;
            return (
              <button
                key={s.key}
                type="button"
                onClick={() => setStatus(s.key)}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  height: 30,
                  padding: "0 10px",
                  fontSize: 13,
                  background: on ? C.accentBg : "transparent",
                  color: C.text,
                  border: `1px solid ${on ? C.accentBorder : "transparent"}`,
                  borderRadius: 6,
                  cursor: "pointer",
                }}
              >
                <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span
                    style={{
                      width: 8,
                      height: 8,
                      borderRadius: 4,
                      background: s.dot,
                      border: s.dot === "transparent" ? `1px solid ${C.muted}` : "none",
                    }}
                  />
                  {s.label}
                </span>
                <span style={{ fontFamily: MONO, fontSize: 11, color: C.muted }}>
                  {counts[s.key]}
                </span>
              </button>
            );
          })}
        </Section>

        <Section title="Source">
          {(project?.cameras ?? []).map((cam) => (
            <label
              key={cam.name}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                fontSize: 13,
                cursor: "pointer",
              }}
            >
              <input
                type="checkbox"
                checked={cameras.size === 0 || cameras.has(cam.name)}
                onChange={() =>
                  setCameras((prev) => {
                    const next = new Set(prev.size ? prev : (project?.cameras ?? []).map((c) => c.name));
                    if (next.has(cam.name)) next.delete(cam.name);
                    else next.add(cam.name);
                    return next.size === (project?.cameras ?? []).length ? new Set() : next;
                  })
                }
                style={{ accentColor: C.accent }}
              />
              {cam.name}
              <span
                style={{
                  marginLeft: "auto",
                  fontSize: 11,
                  color: C.muted,
                  fontFamily: MONO,
                }}
              >
                {cam.count}
              </span>
            </label>
          ))}
          <label
            style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}
          >
            <input
              type="checkbox"
              checked={slowmoOnly}
              onChange={(e) => setSlowmoOnly(e.target.checked)}
              style={{ accentColor: C.accent }}
            />
            50 fps seulement (slow-mo)
            <span style={{ marginLeft: "auto", fontSize: 11, color: C.muted, fontFamily: MONO }}>
              {project?.slowmoCount ?? 0}
            </span>
          </label>
        </Section>

        <Section title="Jour">
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
              gap: 6,
            }}
          >
            <button type="button" style={pill(day === null)} onClick={() => setDay(null)}>
              Tous
            </button>
            {(project?.days ?? []).map((d) => (
              <button
                key={d.label}
                type="button"
                title={`${d.date} · ${d.count} rushs`}
                style={pill(day === d.label)}
                onClick={() => setDay(day === d.label ? null : d.label)}
              >
                {d.label} · {d.count}
              </button>
            ))}
          </div>
        </Section>

        <Section title="Qualité (IA)">
          <label
            style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}
          >
            <input
              type="checkbox"
              checked={hideBlurry}
              onChange={(e) => setHideBlurry(e.target.checked)}
              style={{ accentColor: C.accent }}
            />
            Masquer les rushs sans segment retenu
          </label>
        </Section>

        <Section title="Tags IA">
          <span style={{ fontSize: 11, color: C.muted, lineHeight: 1.5 }}>
            Les tags de contenu arrivent à la phase 2. Le moteur sait aujourd'hui
            qu'un plan est net et bien exposé, pas encore ce qu'il montre.
          </span>
        </Section>
      </div>

      {/* Grille des rushs */}
      <div
        style={{
          flexGrow: 1,
          minWidth: 0,
          display: "flex",
          flexDirection: "column",
          background: C.bg,
        }}
      >
        <div
          style={{
            height: 44,
            flexShrink: 0,
            display: "flex",
            alignItems: "center",
            gap: 12,
            padding: "0 16px",
            borderBottom: `1px solid ${C.border}`,
          }}
        >
          <span style={{ fontSize: 13, fontWeight: 600 }}>
            {filtered.length} rushs affichés
          </span>
          <span style={{ fontSize: 12, color: C.muted }}>
            sur {rushes.length} · filtre «&nbsp;{day ?? "Tous"}&nbsp;»
          </span>
          <div style={S.grow} />
          <div style={{ display: "flex", border: `1px solid ${C.border}`, borderRadius: 6, overflow: "hidden" }}>
            {(["grid", "list"] as const).map((v) => (
              <button
                key={v}
                type="button"
                aria-label={v === "grid" ? "Vue grille" : "Vue liste"}
                onClick={() => setView(v)}
                style={{
                  width: 30,
                  height: 28,
                  background: view === v ? C.border : C.raised,
                  border: "none",
                  color: view === v ? C.text : C.muted,
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                }}
              >
                {v === "grid" ? <Grid /> : <List />}
              </button>
            ))}
          </div>
        </div>

        <div style={{ flexGrow: 1, overflowY: "auto", padding: "14px 16px" }}>
          {filtered.length === 0 ? (
            <Empty
              total={rushes.length}
              sorting={sorting}
              onSort={() => void api.run("all").catch(() => undefined)}
            />
          ) : view === "grid" ? (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(210px, 1fr))",
                gap: 12,
              }}
            >
              {filtered.map((r) => (
                <RushCard
                  key={r.id}
                  rush={r}
                  active={r.id === selected}
                  onPick={() => setSelected(r.id)}
                />
              ))}
            </div>
          ) : (
            <RushList rushes={filtered} selected={selected} onPick={setSelected} />
          )}
        </div>
      </div>

      {/* Panneau droit : lecteur + infos */}
      <div
        style={{
          width: 440,
          flexShrink: 0,
          background: C.panel,
          borderLeft: `1px solid ${C.border}`,
          display: "flex",
          flexDirection: "column",
          minHeight: 0,
        }}
      >
        <div
          style={{
            position: "relative",
            width: "100%",
            aspectRatio: "16 / 9",
            background: "#000",
            flexShrink: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          {detail ? (
            <video
              ref={video}
              key={detail.id}
              src={api.mediaUrl(detail.id)}
              controls
              preload="metadata"
              onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
              style={{ width: "100%", height: "100%", objectFit: "contain" }}
            />
          ) : (
            <Play />
          )}
          <span
            style={{
              position: "absolute",
              top: 10,
              left: 10,
              fontSize: 11,
              padding: "3px 8px",
              borderRadius: 4,
              background: "rgba(0,0,0,0.65)",
              color: "#fff",
              pointerEvents: "none",
            }}
          >
            {detail?.hasProxy ? "Proxy 720p · lecture fluide" : "Proxy généré au 1er clic"}
          </span>
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: 6,
            padding: 10,
            borderBottom: `1px solid ${C.border}`,
          }}
        >
          <span style={{ fontSize: 12, fontFamily: MONO, color: C.muted }}>
            {fmtTimecode(currentTime)} / {fmtDuration(detail?.duration)}
          </span>
        </div>

        {detail && (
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
              <span style={{ fontSize: 14, fontWeight: 600, fontFamily: MONO }}>
                {detail.filename}
              </span>
              <span style={{ fontSize: 12, color: C.muted }}>
                {detail.width}×{detail.height} · {detail.fps?.toFixed(2)}p ·{" "}
                {detail.codec} {detail.bitDepth} bits · profil {detail.colorProfile} ·{" "}
                {fmtDuration(detail.duration)}
              </span>
              <span style={{ fontSize: 12, color: C.muted }}>
                {detail.camera} · {detail.day ?? "—"} · {detail.shotAt ?? "—"}
                {detail.isSlowmo && (
                  <span style={{ color: C.amber }}> · 50p, candidat au ralenti</span>
                )}
              </span>
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <span style={S.sectionLabel}>Note</span>
              <div style={{ display: "flex", gap: 4 }}>
                {[1, 2, 3, 4, 5].map((n) => (
                  <button
                    key={n}
                    type="button"
                    aria-label={`${n} étoiles`}
                    onClick={() => void rate(n)}
                    style={{
                      width: 28,
                      height: 28,
                      background: "transparent",
                      border: "none",
                      cursor: "pointer",
                      fontSize: 18,
                      color: (detail.userRating ?? 0) >= n ? C.amber : "#44454d",
                    }}
                  >
                    ★
                  </button>
                ))}
              </div>
            </div>

            <div style={{ display: "flex", gap: 8 }}>
              <MarkButton
                active={detail.userVerdict === "keep"}
                color={C.green}
                onClick={() => void mark("keep")}
              >
                ✓ Garder <span style={{ opacity: 0.7, fontFamily: MONO }}>G</span>
              </MarkButton>
              <MarkButton
                active={detail.userVerdict === "reject"}
                color={C.red}
                onClick={() => void mark("reject")}
              >
                ✕ Rejeter <span style={{ opacity: 0.7, fontFamily: MONO }}>X</span>
              </MarkButton>
            </div>

            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 6,
                padding: "10px 12px",
                background: C.raised,
                border: `1px solid ${C.border}`,
                borderRadius: 8,
              }}
            >
              <span style={S.sectionLabel}>Segments retenus sur ce rush</span>
              {detail.segmentList.filter((s) => s.kept).length === 0 && (
                <span style={{ fontSize: 12, color: C.muted }}>
                  Aucun — ce rush n'a rien donné d'exploitable.
                </span>
              )}
              {detail.segmentList
                .filter((s) => s.kept)
                .map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => {
                      if (video.current) {
                        video.current.currentTime = s.start;
                        void video.current.play();
                      }
                    }}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      fontSize: 12,
                      fontFamily: MONO,
                      background: "transparent",
                      border: "none",
                      color: C.text,
                      cursor: "pointer",
                      padding: 0,
                    }}
                  >
                    <span>
                      {fmtTimecode(s.start)} → {fmtTimecode(s.end)}
                    </span>
                    <span style={{ color: C.green }}>
                      {(s.end - s.start).toFixed(1).replace(".", ",")} s
                    </span>
                  </button>
                ))}
            </div>
          </div>
        )}
      </div>
      </div>

      {/* Timeline du rush sélectionné */}
      {detail && (
        <ShotTimeline
          detail={detail}
          currentTime={currentTime}
          onSeek={(t) => {
            if (video.current) video.current.currentTime = t;
          }}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <span style={S.sectionLabel}>{title}</span>
      {children}
    </div>
  );
}

function MarkButton({
  active,
  color,
  onClick,
  children,
}: {
  active: boolean;
  color: string;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      style={{
        flexGrow: 1,
        height: 34,
        background: active ? color : C.raised,
        color: active ? C.accentDark : C.text,
        border: `1px solid ${active ? color : C.border}`,
        borderRadius: 8,
        fontSize: 13,
        fontWeight: active ? 600 : 400,
        cursor: "pointer",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        gap: 6,
      }}
    >
      {children}
    </button>
  );
}

function RushCard({
  rush,
  active,
  onPick,
}: {
  rush: Rush;
  active: boolean;
  onPick: () => void;
}) {
  const statusColor =
    rush.userVerdict === "keep"
      ? C.green
      : rush.userVerdict === "reject"
        ? C.red
        : "transparent";
  return (
    <button
      type="button"
      onClick={onPick}
      style={{
        background: C.panel,
        border: `1px solid ${active ? C.accent : C.border}`,
        borderRadius: 10,
        overflow: "hidden",
        cursor: "pointer",
        padding: 0,
        textAlign: "left",
        color: C.text,
      }}
    >
      <div
        style={{
          position: "relative",
          width: "100%",
          aspectRatio: "16 / 9",
          background: rush.hasThumb ? "#000" : "#24252b",
        }}
      >
        {rush.hasThumb && (
          <img
            src={api.thumbUrl(rush.id)}
            alt=""
            loading="lazy"
            style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
          />
        )}
        <Badge style={{ top: 6, left: 6 }}>{rush.camera}</Badge>
        {rush.isSlowmo && (
          <span
            style={{
              position: "absolute",
              top: 6,
              right: 6,
              fontSize: 10,
              fontWeight: 600,
              padding: "2px 6px",
              borderRadius: 4,
              background: C.amber,
              color: C.amberDark,
            }}
          >
            50p
          </span>
        )}
        <Badge style={{ bottom: 6, right: 6, fontFamily: MONO }}>
          {fmtDuration(rush.duration)}
        </Badge>
        <Badge style={{ bottom: 6, left: 6 }}>
          {rush.shots} plan{rush.shots > 1 ? "s" : ""}
        </Badge>
        <span
          style={{
            position: "absolute",
            left: 0,
            right: 0,
            bottom: 0,
            height: 3,
            background: statusColor,
          }}
        />
      </div>
      <div
        style={{
          padding: "8px 9px 9px",
          display: "flex",
          flexDirection: "column",
          gap: 4,
        }}
      >
        <span
          style={{
            fontSize: 11,
            fontFamily: MONO,
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {rush.filename}
        </span>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <span style={{ fontSize: 12, letterSpacing: 1, color: C.amber }}>
            {"★".repeat(rush.userRating ?? 0)}
            <span style={{ color: "#44454d" }}>{"★".repeat(5 - (rush.userRating ?? 0))}</span>
          </span>
          <span style={{ fontSize: 10, color: C.muted }}>
            {rush.status === "analyzed"
              ? `${rush.segments} segment${rush.segments > 1 ? "s" : ""}`
              : rush.status}
          </span>
        </div>
      </div>
    </button>
  );
}

function Badge({
  children,
  style,
}: {
  children: React.ReactNode;
  style: React.CSSProperties;
}) {
  return (
    <span
      style={{
        position: "absolute",
        fontSize: 10,
        fontWeight: 600,
        padding: "2px 6px",
        borderRadius: 4,
        background: "rgba(0,0,0,0.65)",
        color: "#fff",
        ...style,
      }}
    >
      {children}
    </span>
  );
}

function RushList({
  rushes,
  selected,
  onPick,
}: {
  rushes: Rush[];
  selected: number | null;
  onPick: (id: number) => void;
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column" }}>
      {rushes.map((r) => (
        <button
          key={r.id}
          type="button"
          onClick={() => onPick(r.id)}
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 90px 70px 90px 90px 80px",
            gap: 10,
            alignItems: "center",
            height: 32,
            padding: "0 10px",
            background: r.id === selected ? C.accentBg : "transparent",
            border: "none",
            borderBottom: `1px solid ${C.border}`,
            color: C.text,
            fontSize: 12,
            cursor: "pointer",
            textAlign: "left",
          }}
        >
          <span style={{ fontFamily: MONO, overflow: "hidden", textOverflow: "ellipsis" }}>
            {r.filename}
          </span>
          <span style={{ color: C.muted }}>{r.camera}</span>
          <span style={{ fontFamily: MONO }}>{fmtDuration(r.duration)}</span>
          <span style={{ color: C.muted }}>{r.day ?? "—"}</span>
          <span style={{ color: C.muted }}>{r.shots} plans</span>
          <span style={{ color: r.segments ? C.green : C.muted }}>
            {r.segments} seg.
          </span>
        </button>
      ))}
    </div>
  );
}

function Empty({
  total,
  sorting,
  onSort,
}: {
  total: number;
  sorting: boolean;
  onSort: () => void;
}) {
  let text = "Aucun rush ne correspond à ces filtres.";
  if (total === 0 && sorting) text = "Tri en cours : les rushs vont apparaître ici…";
  else if (total === 0) text = "Aucun rush trié dans ce dossier pour l'instant.";
  return (
    <div
      style={{
        height: "100%",
        display: "flex",
        flexDirection: "column",
        gap: 14,
        alignItems: "center",
        justifyContent: "center",
        color: C.muted,
        fontSize: 13,
      }}
    >
      {text}
      {total === 0 && !sorting && (
        <button
          onClick={onSort}
          style={{
            padding: "8px 16px",
            borderRadius: 8,
            border: `1px solid ${C.border}`,
            background: "transparent",
            color: "inherit",
            cursor: "pointer",
          }}
        >
          Lancer le tri
        </button>
      )}
    </div>
  );
}

/** Timeline des plans détectés, en bas de l'écran. */
function ShotTimeline({
  detail,
  currentTime,
  onSeek,
}: {
  detail: RushDetail;
  currentTime: number;
  onSeek: (t: number) => void;
}) {
  const total = detail.duration || 1;
  const kept = detail.segmentList.filter((s) => s.kept);

  return (
    <div
      style={{
        height: 160,
        flexShrink: 0,
        background: C.panel,
        borderTop: `1px solid ${C.border}`,
        display: "flex",
        flexDirection: "column",
      }}
    >
      <div
        style={{
          height: 34,
          display: "flex",
          alignItems: "center",
          gap: 14,
          padding: "0 16px",
          borderBottom: `1px solid ${C.border}`,
        }}
      >
        <span style={{ fontSize: 12, fontWeight: 600 }}>
          Timeline — <span style={{ fontFamily: MONO }}>{detail.filename}</span>
        </span>
        <span style={{ fontSize: 11, color: C.muted }}>
          {detail.shotList.length} plans détectés automatiquement
        </span>
        <div style={S.grow} />
        <Legend color={C.greenDark} label="gardé" />
        <Legend color={C.borderSoft} label="non trié" />
        <Legend color={C.redDark} label="flou / rejeté" />
      </div>

      <div style={{ flexGrow: 1, display: "flex", padding: "10px 16px 12px", gap: 12 }}>
        <div
          style={{
            width: 96,
            flexShrink: 0,
            display: "flex",
            flexDirection: "column",
            gap: 8,
            paddingTop: 22,
          }}
        >
          <span style={{ height: 34, display: "flex", alignItems: "center", fontSize: 11, color: C.muted }}>
            Plans
          </span>
          <span style={{ height: 26, display: "flex", alignItems: "center", fontSize: 11, color: C.muted }}>
            Segments
          </span>
        </div>

        <div
          style={{ flexGrow: 1, position: "relative", display: "flex", flexDirection: "column", gap: 8 }}
        >
          <div
            style={{
              height: 14,
              display: "flex",
              justifyContent: "space-between",
              fontSize: 10,
              fontFamily: MONO,
              color: C.muted,
            }}
          >
            {Array.from({ length: 7 }, (_, i) => (
              <span key={i}>{fmtDuration((total / 6) * i) }</span>
            ))}
          </div>

          {/* Piste des plans */}
          <div style={{ height: 34, display: "flex", gap: 2 }}>
            {detail.shotList.map((s) => {
              const verdict = s.userVerdict ?? s.verdict;
              const bg =
                verdict === "keep"
                  ? C.greenDark
                  : verdict === "reject"
                    ? C.redDark
                    : verdict === "dup"
                      ? "#8a6f33"
                      : C.borderSoft;
              return (
                <button
                  key={s.id}
                  type="button"
                  title={`Plan ${s.idx} — ${s.reason ?? ""}`}
                  onClick={() => onSeek(s.start)}
                  style={{
                    flex: `0 0 calc(${((s.end - s.start) / total) * 100}% - 2px)`,
                    background: bg,
                    border: "none",
                    borderRadius: 3,
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    overflow: "hidden",
                    minWidth: 2,
                  }}
                >
                  <span
                    style={{
                      fontSize: 10,
                      fontFamily: MONO,
                      color: C.text,
                      opacity: 0.85,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {s.idx}
                  </span>
                </button>
              );
            })}
          </div>

          {/* Piste des segments retenus */}
          <div
            style={{
              height: 26,
              position: "relative",
              background: C.bg,
              border: `1px solid ${C.border}`,
              borderRadius: 4,
            }}
          >
            {kept.map((s) => (
              <button
                key={s.id}
                type="button"
                onClick={() => onSeek(s.start)}
                title={`${s.start.toFixed(1)} → ${s.end.toFixed(1)} s`}
                style={{
                  position: "absolute",
                  left: `${(s.start / total) * 100}%`,
                  width: `${((s.end - s.start) / total) * 100}%`,
                  top: 3,
                  bottom: 3,
                  background: "rgba(76,201,192,0.28)",
                  borderLeft: `2px solid ${C.accent}`,
                  borderRight: `2px solid ${C.accent}`,
                  borderRadius: 2,
                  cursor: "pointer",
                  padding: 0,
                }}
              />
            ))}
          </div>

          {/* Tête de lecture */}
          <div
            style={{
              position: "absolute",
              left: `${Math.min(100, (currentTime / total) * 100)}%`,
              top: 14,
              bottom: 0,
              width: 2,
              background: C.amber,
              pointerEvents: "none",
            }}
          />
        </div>
      </div>
    </div>
  );
}

function Legend({ color, label }: { color: string; label: string }) {
  return (
    <span style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11, color: C.muted }}>
      <span style={{ width: 10, height: 10, borderRadius: 2, background: color }} />
      {label}
    </span>
  );
}
