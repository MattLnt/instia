/**
 * Écran « Lancer le tri automatique » de la maquette : dossier source,
 * les trois étapes avec leurs interrupteurs, et le bouton qui lance tout.
 */

import { useEffect, useState } from "react";

import { api, fmtBytes, fmtDuration, type Job, type Project } from "../api";
import { Folder } from "../components/Icons";
import { C, MONO, S } from "../theme";

type Props = { project: Project | null; job: Job | null; onChanged: () => void };

export function Sort({ project, job, onChanged }: Props) {
  const [settings, setSettings] = useState<Record<string, any>>({});
  const [limit, setLimit] = useState<string>("");
  const [force, setForce] = useState(false);

  useEffect(() => {
    if (project) setSettings(project.settings);
  }, [project]);

  const running = job?.running ?? false;

  async function save(fields: Record<string, unknown>) {
    const next = { ...settings, ...fields };
    setSettings(next);
    await api.saveSettings(fields);
    onChanged();
  }

  async function launch(stage: string) {
    await api.run(stage, {
      force,
      limit: limit ? Number(limit) : undefined,
    });
  }

  if (!project) return null;
  const c = project.counts;

  return (
    <div style={{ flexGrow: 1, display: "flex", gap: 20, padding: 24, minHeight: 0 }}>
      {/* Colonne réglages */}
      <div
        style={{
          flexGrow: 1,
          minWidth: 0,
          display: "flex",
          flexDirection: "column",
          gap: 14,
          overflowY: "auto",
        }}
      >
        {/* Dossier source */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 16,
            padding: "16px 18px",
            background: C.panel,
            border: `1px solid ${C.border}`,
            borderRadius: 10,
          }}
        >
          <div
            style={{
              width: 44,
              height: 44,
              borderRadius: 8,
              background: C.raised,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
            }}
          >
            <Folder size={22} color={C.accent} />
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 2, flexGrow: 1 }}>
            <span style={{ fontSize: 15, fontWeight: 600 }}>{project.name}</span>
            <span style={{ fontSize: 12, color: C.muted, fontFamily: MONO }}>
              {project.root} · {c.rushes} rushs · {fmtBytes(project.totalBytes)} ·{" "}
              {c.analyzed} analysés
            </span>
          </div>
        </div>

        <Step
          n={1}
          title="Nettoyage — éliminer les plans inutilisables"
          on={settings.cleanup_enabled ?? true}
          onToggle={() => void save({ cleanup_enabled: !settings.cleanup_enabled })}
        >
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(4, minmax(0, 1fr))",
              gap: 8,
            }}
          >
            {["Flous", "Trop tremblés", "Sur / sous-exposés", "Début / fin de prise (REC)"].map(
              (t) => (
                <span
                  key={t}
                  style={{
                    fontSize: 12,
                    padding: "8px 10px",
                    background: C.raised,
                    border: `1px solid ${C.border}`,
                    borderRadius: 6,
                  }}
                >
                  {t}
                </span>
              ),
            )}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <span style={{ fontSize: 12, color: C.muted, width: 110 }}>Sévérité</span>
            {project.severities.map((s) => {
              const on = settings.severity === s.name;
              return (
                <button
                  key={s.name}
                  type="button"
                  onClick={() => void save({ severity: s.name })}
                  style={{
                    flexGrow: 1,
                    height: 32,
                    borderRadius: 6,
                    fontSize: 12,
                    cursor: "pointer",
                    color: C.text,
                    background: on ? C.accentBg : C.raised,
                    border: `1px solid ${on ? C.accent : C.border}`,
                  }}
                >
                  {s.label}
                </button>
              );
            })}
            <span style={{ fontSize: 11, color: C.muted, width: 150 }}>
              {project.severities.find((s) => s.name === settings.severity)?.hint}
            </span>
          </div>
        </Step>

        <Step
          n={2}
          title="Doublons — garder la meilleure prise d'une même scène"
          on={settings.dedupe_enabled ?? true}
          onToggle={() => void save({ dedupe_enabled: !settings.dedupe_enabled })}
        >
          <span style={{ fontSize: 12, color: C.muted, lineHeight: 1.5 }}>
            Les plans très similaires (même source, même moment de la journée) sont
            regroupés ; seul celui qui a le meilleur score est gardé, les autres restent
            récupérables en revue.
          </span>
        </Step>

        <Step
          n={3}
          title="Découpe — extraire les meilleurs passages de chaque prise"
          on
          onToggle={() => undefined}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <Slider
              label="Durée max d'un segment"
              value={settings.segment_max_duration_s ?? 8}
              min={3}
              max={20}
              step={1}
              suffix=" s"
              onChange={(v) => void save({ segment_max_duration_s: v })}
            />
            <Slider
              label="Passages max par prise"
              value={settings.max_segments_per_shot ?? 4}
              min={1}
              max={10}
              step={1}
              suffix=""
              onChange={(v) => void save({ max_segments_per_shot: v })}
            />
            <span style={{ fontSize: 11, color: C.muted, lineHeight: 1.5 }}>
              Une prise continue contient plusieurs bons moments. Sans ce réglage, une
              prise de 3 minutes ne donnerait qu'un seul segment.
            </span>
            <label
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
                checked={settings.keep_slowmo_whole ?? true}
                onChange={(e) => void save({ keep_slowmo_whole: e.target.checked })}
                style={{ accentColor: C.accent }}
              />
              Garder les plans 50p en entier (matière du ralenti)
            </label>
          </div>
        </Step>
      </div>

      {/* Colonne lancement */}
      <div
        style={{
          width: 340,
          flexShrink: 0,
          display: "flex",
          flexDirection: "column",
          gap: 14,
        }}
      >
        <div
          style={{
            padding: "16px 18px",
            background: C.panel,
            border: `1px solid ${C.border}`,
            borderRadius: 10,
            display: "flex",
            flexDirection: "column",
            gap: 12,
          }}
        >
          <span style={S.sectionLabel}>Lancer</span>

          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span style={{ fontSize: 12, color: C.muted }}>
              N'analyser que les N premiers rushs (laisser vide = tout)
            </span>
            <input
              type="number"
              min={1}
              value={limit}
              placeholder="tout"
              onChange={(e) => setLimit(e.target.value)}
              style={{
                height: 32,
                background: C.bg,
                border: `1px solid ${C.border}`,
                borderRadius: 6,
                color: C.text,
                padding: "0 10px",
                fontSize: 13,
                fontFamily: MONO,
              }}
            />
          </label>

          <label
            style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}
          >
            <input
              type="checkbox"
              checked={force}
              onChange={(e) => setForce(e.target.checked)}
              style={{ accentColor: C.accent }}
            />
            Réanalyser même ce qui est déjà traité
          </label>

          <button
            type="button"
            disabled={running}
            onClick={() => void launch("all")}
            style={{
              ...S.buttonPrimary,
              height: 42,
              justifyContent: "center",
              opacity: running ? 0.5 : 1,
              cursor: running ? "default" : "pointer",
            }}
          >
            {running ? "Traitement en cours…" : "Lancer le tri complet"}
          </button>

          <div style={{ display: "flex", gap: 8 }}>
            <SmallButton disabled={running} onClick={() => void launch("scan")}>
              Indexer
            </SmallButton>
            <SmallButton disabled={running} onClick={() => void launch("analyze")}>
              Analyser
            </SmallButton>
            <SmallButton disabled={running} onClick={() => void launch("dedupe")}>
              Doublons
            </SmallButton>
          </div>

          <SmallButton disabled={running} onClick={() => void launch("thumbs")}>
            Générer les vignettes de plans
          </SmallButton>
          <span style={{ fontSize: 11, color: C.muted, lineHeight: 1.5 }}>
            À faire après l'analyse : sans elles, l'écran de revue fabrique
            chaque vignette à l'affichage et paraît figé.
          </span>

          <SmallButton disabled={running} onClick={() => void launch("proxies")}>
            Générer tous les proxys de lecture
          </SmallButton>
          <span style={{ fontSize: 11, color: C.muted, lineHeight: 1.5 }}>
            Facultatif : les proxys sont sinon créés au premier clic sur un rush.
          </span>
        </div>

        <div
          style={{
            padding: "16px 18px",
            background: C.panel,
            border: `1px solid ${C.border}`,
            borderRadius: 10,
            display: "flex",
            flexDirection: "column",
            gap: 10,
          }}
        >
          <span style={S.sectionLabel}>Résultat du tri</span>
          <Stat label="Rushs indexés" value={c.rushes} />
          <Stat label="Analysés" value={c.analyzed} />
          <Stat label="Plans détectés" value={c.shots} />
          <Stat label="Gardés" value={c.keep} color={C.green} />
          <Stat label="Rejetés" value={c.reject} color={C.red} />
          <Stat label="Doublons" value={c.dup} color={C.amber} />
          <div style={{ height: 1, background: C.border }} />
          <Stat label="Segments retenus" value={c.segments} color={C.accent} />
          <Stat label="Matière utile" value={fmtDuration(project.usefulSeconds)} />
          {c.errors > 0 && <Stat label="Erreurs" value={c.errors} color={C.red} />}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------

function Step({
  n,
  title,
  on,
  onToggle,
  children,
}: {
  n: number;
  title: string;
  on: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}) {
  return (
    <div
      style={{
        padding: "16px 18px",
        background: C.panel,
        border: `1px solid ${C.border}`,
        borderRadius: 10,
        display: "flex",
        flexDirection: "column",
        gap: 12,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
        <span
          style={{
            width: 26,
            height: 26,
            borderRadius: 13,
            background: C.accentBg,
            color: C.accent,
            fontSize: 12,
            fontWeight: 700,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            flexShrink: 0,
          }}
        >
          {n}
        </span>
        <span style={{ fontSize: 15, fontWeight: 600, flexGrow: 1 }}>{title}</span>
        <button
          type="button"
          onClick={onToggle}
          aria-label={`Activer ${title}`}
          style={{
            width: 38,
            height: 20,
            borderRadius: 10,
            border: "none",
            padding: 2,
            cursor: "pointer",
            display: "flex",
            flexShrink: 0,
            background: on ? C.accent : "#3a3b43",
            justifyContent: on ? "flex-end" : "flex-start",
          }}
        >
          <span style={{ width: 16, height: 16, borderRadius: 8, background: "#fff" }} />
        </button>
      </div>
      {children}
    </div>
  );
}

function Slider({
  label,
  value,
  min,
  max,
  step,
  suffix,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  suffix: string;
  onChange: (v: number) => void;
}) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
      <span style={{ fontSize: 12, color: C.muted, width: 170 }}>{label}</span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        style={{ flexGrow: 1, accentColor: C.accent }}
      />
      <span style={{ fontSize: 12, fontFamily: MONO, width: 44, textAlign: "right" }}>
        {value}
        {suffix}
      </span>
    </div>
  );
}

function SmallButton({
  children,
  disabled,
  onClick,
}: {
  children: React.ReactNode;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      style={{
        flexGrow: 1,
        height: 32,
        background: C.raised,
        border: `1px solid ${C.border}`,
        borderRadius: 6,
        color: C.text,
        fontSize: 12,
        cursor: disabled ? "default" : "pointer",
        opacity: disabled ? 0.5 : 1,
      }}
    >
      {children}
    </button>
  );
}

function Stat({
  label,
  value,
  color,
}: {
  label: string;
  value: number | string;
  color?: string;
}) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13 }}>
      <span style={{ color: C.muted }}>{label}</span>
      <span style={{ fontFamily: MONO, fontWeight: 600, color: color ?? C.text }}>
        {value}
      </span>
    </div>
  );
}
