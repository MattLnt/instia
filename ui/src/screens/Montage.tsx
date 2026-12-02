/**
 * Écran « Montage automatique » de la maquette.
 *
 * Trois colonnes : les réglages, le lecteur vertical, les variantes et leur
 * liste de montage. Les variantes sont produites en texte seul — donc
 * instantanément — et on n'encode que celle qu'on garde.
 */

import { useEffect, useState } from "react";

import { api, fmtDuration, type Job, type MontageOptions, type Variant } from "../api";
import { Download } from "../components/Icons";
import { C, MONO, S } from "../theme";

type Props = { job: Job | null };

const DURATIONS = [15, 30, 45, 60];

export function Montage({ job }: Props) {
  const [opts, setOpts] = useState<MontageOptions | null>(null);
  const [duration, setDuration] = useState(30);
  const [style, setStyle] = useState("dynamique");
  const [fmt, setFmt] = useState("9:16");
  const [music, setMusic] = useState<string>("");
  const [instruction, setInstruction] = useState("");
  const [slowmo, setSlowmo] = useState(true);
  const [titles, setTitles] = useState(true);
  const [onlyApproved, setOnlyApproved] = useState(false);
  const [variants, setVariants] = useState<Variant[]>([]);
  const [picked, setPicked] = useState(0);
  const [directorUsed, setDirectorUsed] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [outputs, setOutputs] = useState<{ name: string; sizeBytes: number }[]>([]);
  // Aperçus basse définition des variantes, par numéro de variante.
  const [previews, setPreviews] = useState<Record<number, { name: string; ready: boolean }>>({});
  const [previewError, setPreviewError] = useState<string | null>(null);
  const jobRunning = job?.running ?? false;

  useEffect(() => {
    void api.montageOptions().then(setOpts).catch((e) => setError(e.message));
    void api.montageOutputs().then(setOutputs);
  }, []);

  // Après un rendu, la liste des fichiers produits change.
  useEffect(() => {
    if (job && !job.running && job.stage === "montage") {
      void api.montageOutputs().then(setOutputs);
    }
  }, [job?.running, job?.stage]);

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      const res = await api.montageVariants({
        count: 3,
        style,
        duration_s: duration,
        fmt,
        instruction,
        music: music || undefined,
        slowmo,
        titles,
        only_approved: onlyApproved,
      });
      setPreviews({});
      setPreviewError(null);
      setVariants(res.variants);
      setDirectorUsed(res.director);
      setPicked(0);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function render() {
    if (!variants[picked]) return;
    setError(null);
    try {
      await api.montageRender({ index: picked });
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const current = variants[picked];

  // L'aperçu de la variante choisie se prépare tout seul. S'il est déjà en
  // cours de fabrication, on redemande à la fin de la tâche : le serveur
  // répond alors « prêt ».
  useEffect(() => {
    if (!variants[picked] || jobRunning) return;
    const p = previews[picked];
    if (p?.ready) return;
    if (p && job?.stage === "apercu" && job.error) {
      setPreviewError(job.error);
      return;
    }
    let alive = true;
    api
      .montagePreview(picked)
      .then((r) => alive && setPreviews((m) => ({ ...m, [picked]: r })))
      .catch((e) => alive && setPreviewError((e as Error).message));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [picked, variants, jobRunning]);

  const preview = current ? previews[picked] : undefined;
  const previewing = jobRunning && job?.stage === "apercu";
  const rendering = (job?.running && job.stage === "montage") ?? false;

  if (!opts) {
    return (
      <div style={{ flexGrow: 1, display: "grid", placeItems: "center", color: C.muted }}>
        {error ?? "Chargement…"}
      </div>
    );
  }

  return (
    <div style={{ flexGrow: 1, display: "flex", minHeight: 0 }}>
      {/* Réglages */}
      <div
        style={{
          width: 300,
          flexShrink: 0,
          background: C.panel,
          borderRight: `1px solid ${C.border}`,
          padding: "16px 14px",
          display: "flex",
          flexDirection: "column",
          gap: 18,
          overflowY: "auto",
        }}
      >
        <Field label="Durée du reel">
          <div style={{ display: "flex", gap: 6 }}>
            {DURATIONS.map((d) => (
              <Pill key={d} on={duration === d} onClick={() => setDuration(d)}>
                {d} s
              </Pill>
            ))}
          </div>
        </Field>

        <Field label="Format">
          <div style={{ display: "flex", gap: 6 }}>
            {opts.formats.map((f) => (
              <Pill key={f} on={fmt === f} onClick={() => setFmt(f)}>
                {f}
              </Pill>
            ))}
          </div>
        </Field>

        <Field label="Style">
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {opts.styles.map((s) => {
              const on = style === s.name;
              return (
                <button
                  key={s.name}
                  type="button"
                  onClick={() => setStyle(s.name)}
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    alignItems: "flex-start",
                    gap: 2,
                    padding: "10px 12px",
                    borderRadius: 8,
                    cursor: "pointer",
                    color: C.text,
                    textAlign: "left",
                    background: on ? C.accentBg : C.raised,
                    border: `1px solid ${on ? C.accent : C.border}`,
                  }}
                >
                  <span style={{ fontSize: 13, fontWeight: 600 }}>{s.label}</span>
                  <span style={{ fontSize: 11, color: C.muted }}>{s.desc}</span>
                </button>
              );
            })}
          </div>
        </Field>

        <Field label="Musique">
          <select
            value={music}
            onChange={(e) => setMusic(e.target.value)}
            style={{
              height: 34,
              background: C.raised,
              border: `1px solid ${C.border}`,
              borderRadius: 6,
              color: C.text,
              fontSize: 12,
              padding: "0 8px",
              fontFamily: "inherit",
            }}
          >
            <option value="">Aucune</option>
            {opts.musics.map((m) => (
              <option key={m.path} value={m.path}>
                {m.name}
              </option>
            ))}
          </select>
          {opts.musics.length === 0 && (
            <span style={{ fontSize: 11, color: C.muted, lineHeight: 1.5 }}>
              Déposez un MP3 dans le dossier des rushs ou dans
              <span style={{ fontFamily: MONO }}> .rushcut\musique\</span> et il
              apparaîtra ici. Les coupes se caleront sur ses temps forts.
            </span>
          )}
        </Field>

        <Field label="Options">
          <Check on={slowmo} onChange={setSlowmo} label="Ralentis sur les plans 50p" />
          <Check on={titles} onChange={setTitles} label="Titre style cover (serif doré)" />
          <Check
            on={onlyApproved}
            onChange={setOnlyApproved}
            label={`Seulement les plans validés à la main (${opts.approved})`}
          />
        </Field>

        <Field label="Consigne au réalisateur">
          <textarea
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder="Ouvrir sur le souk, finir sur la kasbah. Pas de face cam."
            rows={3}
            style={{
              background: C.raised,
              border: `1px solid ${C.border}`,
              borderRadius: 6,
              color: C.text,
              fontSize: 12,
              padding: 8,
              resize: "vertical",
              fontFamily: "inherit",
            }}
          />
          <span style={{ fontSize: 11, color: C.muted, lineHeight: 1.5 }}>
            {opts.claudeAvailable
              ? "Réalisateur Claude actif : la consigne est suivie."
              : "Réalisateur local : la consigne est ignorée tant qu'aucune clé ANTHROPIC_API_KEY n'est définie."}
          </span>
        </Field>

        <button
          type="button"
          disabled={busy || rendering}
          onClick={() => void generate()}
          style={{
            ...S.buttonPrimary,
            height: 42,
            justifyContent: "center",
            opacity: busy || rendering ? 0.5 : 1,
          }}
        >
          {busy ? "Montage en cours…" : "Générer 3 variantes"}
        </button>
        <span style={{ fontSize: 11, color: C.muted }}>
          {opts.available} segments disponibles · {opts.director}
        </span>
      </div>

      {/* Lecteur vertical */}
      <div
        style={{
          flexShrink: 0,
          width: 360,
          background: C.bg,
          borderRight: `1px solid ${C.border}`,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 10,
          padding: 16,
        }}
      >
        <div
          style={{
            width: 280,
            aspectRatio: fmt === "9:16" ? "9 / 16" : fmt === "1:1" ? "1 / 1" : "16 / 9",
            background: "#000",
            borderRadius: 10,
            overflow: "hidden",
            display: "grid",
            placeItems: "center",
          }}
        >
          {current ? (
            preview?.ready ? (
              <video
                key={preview.name}
                src={api.montagePreviewUrl(preview.name)}
                controls
                autoPlay
                style={{ width: "100%", height: "100%", objectFit: "contain" }}
              />
            ) : (
              <span style={{ color: C.muted, fontSize: 12, padding: 20, textAlign: "center", lineHeight: 1.6, whiteSpace: "pre-line" }}>
                {previewError
                  ? `Aperçu impossible : ${previewError}`
                  : previewing
                    ? `Préparation de l'aperçu de la ${current.name.toLowerCase()}…
${job?.label ?? ""}`
                    : jobRunning
                      ? "Aperçu dès que la tâche en cours sera finie."
                      : "Préparation de l'aperçu…"}
              </span>
            )
          ) : outputs[0] ? (
            <video
              key={outputs[0].name}
              src={api.montageVideoUrl(outputs[0].name)}
              controls
              style={{ width: "100%", height: "100%", objectFit: "contain" }}
            />
          ) : (
            <span style={{ color: C.muted, fontSize: 12, padding: 20, textAlign: "center" }}>
              Le dernier montage rendu s'affiche ici.
            </span>
          )}
        </div>

        <button
          type="button"
          disabled={!current || rendering}
          onClick={() => void render()}
          style={{
            ...S.buttonPrimary,
            width: 280,
            height: 42,
            justifyContent: "center",
            opacity: !current || rendering ? 0.5 : 1,
          }}
        >
          <Download size={16} />
          {rendering
            ? "Encodage en cours…"
            : `Exporter MP4 ${fmt === "9:16" ? "1080×1920" : fmt}`}
        </button>

        {current && (
          <span style={{ width: 280, fontSize: 11, color: C.muted, lineHeight: 1.5 }}>
            Aperçu de la {current.name.toLowerCase()} en basse définition — cliquez
            une autre variante pour la voir. L'export est en pleine qualité.
          </span>
        )}

        {outputs.length > 0 && (
          <div style={{ width: 280, display: "flex", flexDirection: "column", gap: 4 }}>
            <span style={S.sectionLabel}>Montages produits</span>
            {outputs.slice(0, 6).map((o) => (
              <a
                key={o.name}
                href={api.montageVideoUrl(o.name)}
                download
                style={{
                  fontSize: 11,
                  fontFamily: MONO,
                  color: C.accentText,
                  textDecoration: "none",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                }}
                title={o.name}
              >
                {o.name} · {(o.sizeBytes / 1024 / 1024).toFixed(0)} Mo
              </a>
            ))}
          </div>
        )}
      </div>

      {/* Variantes + liste de montage */}
      <div
        style={{
          flexGrow: 1,
          minWidth: 0,
          display: "flex",
          flexDirection: "column",
          minHeight: 0,
        }}
      >
        {error && (
          <div
            style={{
              padding: "10px 16px",
              background: "#3d1f1f",
              color: "#f0a7a3",
              fontSize: 12,
              borderBottom: `1px solid ${C.redDark}`,
            }}
          >
            {error}
          </div>
        )}

        {variants.length === 0 ? (
          <div
            style={{
              flexGrow: 1,
              display: "grid",
              placeItems: "center",
              color: C.muted,
              fontSize: 13,
              textAlign: "center",
              padding: 40,
            }}
          >
            Réglez la durée et le style à gauche, puis « Générer 3 variantes ».
            <br />
            C'est du texte : c'est instantané, et on n'encode que ce qu'on garde.
          </div>
        ) : (
          <>
            <div
              style={{
                display: "flex",
                gap: 10,
                padding: "14px 16px",
                borderBottom: `1px solid ${C.border}`,
              }}
            >
              {variants.map((v) => {
                const on = v.index === picked;
                return (
                  <button
                    key={v.index}
                    type="button"
                    onClick={() => {
                      setPreviewError(null);
                      setPicked(v.index);
                    }}
                    style={{
                      flexGrow: 1,
                      display: "flex",
                      flexDirection: "column",
                      alignItems: "flex-start",
                      gap: 4,
                      padding: "10px 12px",
                      borderRadius: 8,
                      cursor: "pointer",
                      color: C.text,
                      textAlign: "left",
                      background: on ? C.accentBg : C.raised,
                      border: `1px solid ${on ? C.accent : C.border}`,
                    }}
                  >
                    <span style={{ fontSize: 13, fontWeight: 600 }}>
                      {v.name}
                      <span style={{ color: C.muted, fontWeight: 400 }}>
                        {" "}
                        · {v.clips} plans · {v.duration.toFixed(1)} s
                      </span>
                    </span>
                    <span style={{ fontSize: 11, color: C.muted }}>{v.note}</span>
                    <Strip variant={v} />
                  </button>
                );
              })}
            </div>

            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 10,
                padding: "8px 16px",
                borderBottom: `1px solid ${C.border}`,
              }}
            >
              <span style={{ fontSize: 12, fontWeight: 600 }}>
                Liste de montage — {current?.name}
              </span>
              <span style={{ fontSize: 11, color: C.muted }}>
                décidée par le {directorUsed}
              </span>
            </div>

            <div style={{ flexGrow: 1, overflowY: "auto", padding: "8px 16px 16px" }}>
              {current?.edl.clips.map((c, i) => {
                let at = 0;
                for (let k = 0; k < i; k++) {
                  const p = current.edl.clips[k];
                  at += (p.end_s - p.start_s) / p.speed;
                  if (k > 0 && p.transition !== "cut") at -= p.transition_s;
                }
                return (
                  <div
                    key={i}
                    style={{
                      display: "grid",
                      gridTemplateColumns: "54px 1fr 92px 86px",
                      gap: 10,
                      alignItems: "center",
                      padding: "7px 0",
                      borderBottom: `1px solid ${C.border}`,
                      fontSize: 12,
                    }}
                  >
                    <span style={{ fontFamily: MONO, color: C.muted }}>
                      {at.toFixed(1)}s
                    </span>
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
                      <span style={{ fontFamily: MONO, color: C.accentText }}>
                        {c.source.split(/[\\/]/).pop()}
                      </span>
                      <span style={{ color: C.muted }}> · {c.why}</span>
                    </span>
                    <span style={{ fontFamily: MONO, color: C.muted }}>
                      {c.speed < 1 ? `ralenti ×${(1 / c.speed).toFixed(0)}` : ""}
                    </span>
                    <span style={{ fontFamily: MONO, color: C.muted, textAlign: "right" }}>
                      {((c.end_s - c.start_s) / c.speed).toFixed(1)}s · {c.transition}
                    </span>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <span style={S.sectionLabel}>{label}</span>
      {children}
    </div>
  );
}

function Pill({
  on,
  onClick,
  children,
}: {
  on: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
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
      {children}
    </button>
  );
}

function Check({
  on,
  onChange,
  label,
}: {
  on: boolean;
  onChange: (v: boolean) => void;
  label: string;
}) {
  return (
    <label
      style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}
    >
      <input
        type="checkbox"
        checked={on}
        onChange={(e) => onChange(e.target.checked)}
        style={{ accentColor: C.accent }}
      />
      {label}
    </label>
  );
}

/** Bande colorée résumant le rythme d'une variante, comme dans la maquette. */
function Strip({ variant }: { variant: Variant }) {
  const total = variant.duration || 1;
  const tones = ["#a0673a", "#8a5a33", "#6b4a36", "#7a5a2e", "#2f5456", "#946236", "#7d5b3d"];
  return (
    <div style={{ display: "flex", gap: 2, width: "100%", height: 10, marginTop: 2 }}>
      {variant.edl.clips.map((c, i) => (
        <span
          key={i}
          style={{
            flex: `0 0 calc(${(((c.end_s - c.start_s) / c.speed) / total) * 100}% - 2px)`,
            borderRadius: 2,
            background: c.speed < 1 ? C.accent : tones[i % tones.length],
            minWidth: 2,
          }}
        />
      ))}
    </div>
  );
}
