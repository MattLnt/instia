/**
 * Palette et styles repris tels quels de la maquette RushCut.
 * Les valeurs ne sont pas réinventées : elles sont lues dans les écrans
 * fournis, pour que l'application ressemble exactement à ce qui a été validé.
 */

import type { CSSProperties } from "react";

export const C = {
  bg: "#121316",
  panel: "#1a1b1f",
  raised: "#202127",
  border: "#2c2d34",
  borderSoft: "#33343c",
  text: "#e6e6ea",
  textSoft: "#b8b9c2",
  muted: "#9a9ba5",
  accent: "#4cc9c0",
  accentDark: "#0d1f1e",
  accentBg: "#2a3d3c",
  accentBorder: "#3c6664",
  accentText: "#bfeee9",
  green: "#5ec27a",
  greenDark: "#3d8a57",
  red: "#e0605a",
  redDark: "#7a3431",
  amber: "#f2b544",
  amberDark: "#1d1605",
  footer: "#0e0f11",
} as const;

export const MONO = "'JetBrains Mono', ui-monospace, monospace";

export const S = {
  /** Bouton secondaire de la barre du haut. */
  button: {
    height: 36,
    padding: "0 14px",
    background: C.raised,
    color: C.text,
    border: `1px solid ${C.border}`,
    borderRadius: 8,
    fontSize: 13,
    cursor: "pointer",
    display: "flex",
    alignItems: "center",
    gap: 8,
  } satisfies CSSProperties,

  /** Bouton principal, turquoise plein. */
  buttonPrimary: {
    height: 36,
    padding: "0 16px",
    background: C.accent,
    color: C.accentDark,
    border: "none",
    borderRadius: 8,
    fontSize: 13,
    fontWeight: 600,
    cursor: "pointer",
    display: "flex",
    alignItems: "center",
    gap: 8,
  } satisfies CSSProperties,

  /** Intitulé de section dans les panneaux latéraux. */
  sectionLabel: {
    fontSize: 11,
    fontWeight: 600,
    letterSpacing: 1,
    color: C.muted,
    textTransform: "uppercase",
  } satisfies CSSProperties,

  mono: { fontFamily: MONO } satisfies CSSProperties,

  divider: { width: 1, height: 24, background: C.border } satisfies CSSProperties,

  grow: { flexGrow: 1 } satisfies CSSProperties,
} as const;

/** Pastille de filtre (jour, statut) : état actif ou non. */
export function pill(active: boolean): CSSProperties {
  return {
    height: 30,
    fontSize: 12,
    background: active ? C.accentBg : C.raised,
    color: C.text,
    border: `1px solid ${active ? C.accent : C.border}`,
    borderRadius: 6,
    cursor: "pointer",
    padding: "0 8px",
    whiteSpace: "nowrap",
    overflow: "hidden",
    textOverflow: "ellipsis",
  };
}

/** Couleur d'un score, du rouge au vert, comme dans l'écran de revue. */
export function scoreColor(score: number | null | undefined): string {
  if (score == null) return C.muted;
  if (score >= 70) return C.green;
  if (score >= 45) return C.amber;
  return C.red;
}

export const VERDICT = {
  keep: { label: "GARDÉ", bg: "#1f3d2a", border: C.greenDark, color: "#9fe0b4" },
  reject: { label: "REJETÉ", bg: "#3d1f1f", border: C.redDark, color: "#f0a7a3" },
  dup: { label: "DOUBLON", bg: "#3d351f", border: "#8a6f33", color: C.amber },
} as const;

export type VerdictKey = keyof typeof VERDICT;

export function verdictBadge(verdict: string | null | undefined): CSSProperties {
  const v = VERDICT[(verdict ?? "keep") as VerdictKey] ?? VERDICT.keep;
  return {
    fontSize: 10,
    fontWeight: 700,
    letterSpacing: 0.5,
    padding: "2px 7px",
    borderRadius: 4,
    background: v.bg,
    border: `1px solid ${v.border}`,
    color: v.color,
    flexShrink: 0,
  };
}
