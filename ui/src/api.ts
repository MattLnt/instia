/**
 * Accès au serveur local. Aucune donnée ne sort de la machine.
 */

export type Rush = {
  id: number;
  filename: string;
  relPath: string;
  duration: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  codec: string | null;
  bitDepth: number | null;
  colorProfile: string | null;
  camera: string;
  shotAt: string | null;
  day: string | null;
  isSlowmo: boolean;
  status: string;
  error: string | null;
  hasProxy: boolean;
  hasThumb: boolean;
  userVerdict: string | null;
  userRating: number | null;
  shots: number;
  segments: number;
  sizeBytes: number;
};

export type Segment = {
  id: number;
  shotId?: number;
  start: number;
  end: number;
  score?: number | null;
  kept: boolean;
};

export type Shot = {
  id: number;
  rushId: number;
  idx: number;
  start: number;
  end: number;
  sharpness: number | null;
  stability: number | null;
  exposure: number | null;
  composition: number | null;
  motion: number | null;
  score: number | null;
  verdict: string | null;
  userVerdict: string | null;
  userRating: number | null;
  reason: string | null;
  why: string | null;
  dupOf: number | null;
  flags: string[];
  filename: string | null;
  camera: string | null;
  isSlowmo: boolean;
  shotAt: string | null;
  segmentList?: Segment[];
};

export type RushDetail = Rush & { shotList: Shot[]; segmentList: Segment[] };

export type Project = {
  root: string;
  name: string;
  counts: Record<string, number>;
  usefulSeconds: number;
  totalBytes: number;
  days: { label: string; count: number; date: string }[];
  cameras: { name: string; count: number }[];
  slowmoCount: number;
  settings: Record<string, unknown>;
  severities: { name: string; label: string; hint: string }[];
  encoder: string;
};

export type EdlClip = {
  segment_id: number;
  rush_id: number;
  source: string;
  start_s: number;
  end_s: number;
  speed: number;
  transition: string;
  transition_s: number;
  why: string;
};

export type EdlData = {
  name: string;
  style: string;
  width: number;
  height: number;
  fps: number;
  clips: EdlClip[];
  note: string;
  director: string;
};

export type Variant = {
  index: number;
  name: string;
  note: string;
  clips: number;
  duration: number;
  edl: EdlData;
};

export type MontageOptions = {
  styles: { name: string; label: string; desc: string }[];
  formats: string[];
  transitions: string[];
  director: string;
  claudeAvailable: boolean;
  available: number;
  approved: number;
  musics: { name: string; path: string }[];
};

export type Job = {
  stage: string;
  label: string;
  done: number;
  total: number;
  running: boolean;
  error: string | null;
  finished: boolean;
};

export type RecentProject = {
  path: string;
  name: string;
  exists: boolean;
  opened: number | null;
  videos: number;
  sizeBytes: number;
  analyzed: boolean;
  cover: string | null;
};

export type ImportSource = {
  path: string;
  label: string;
  videos: number;
  sizeBytes: number;
};

/** Erreur « aucun projet ouvert » : l'interface affiche alors l'accueil. */
export class NoProjectError extends Error {}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (res.status === 409 && url === "/api/project") {
    throw new NoProjectError("aucun projet ouvert");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* la réponse n'était pas du JSON : on garde le statut */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

const post = (url: string, body?: unknown) =>
  req<any>(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export const api = {
  project: () => req<Project>("/api/project"),
  projects: () =>
    req<{ current: string | null; recents: RecentProject[]; library: string }>(
      "/api/projects",
    ),
  importSources: () => req<ImportSource[]>("/api/projects/sources"),
  openProject: (path: string) => post("/api/projects/open", { path }),
  closeProject: () => post("/api/projects/close"),
  forgetProject: (path: string) => post("/api/projects/forget", { path }),
  pickFolder: (title: string, initial?: string) =>
    post("/api/dialog/folder", { title, initial }) as Promise<{ path: string | null }>,
  importProject: (body: { sources: string[]; name: string }) =>
    post("/api/projects/import", body) as Promise<{ dest: string }>,
  projectCoverUrl: (path: string) => `/api/projects/cover?path=${encodeURIComponent(path)}`,
  rushes: () => req<Rush[]>("/api/rushes"),
  rush: (id: number) => req<RushDetail>(`/api/rushes/${id}`),
  shots: () => req<Shot[]>("/api/shots"),
  job: () => req<Job>("/api/job"),
  run: (stage: string, opts: { force?: boolean; limit?: number } = {}) => {
    const q = new URLSearchParams();
    if (opts.force) q.set("force", "true");
    if (opts.limit) q.set("limit", String(opts.limit));
    return post(`/api/run/${stage}?${q}`);
  },
  markShot: (id: number, fields: { user_verdict?: string | null; user_rating?: number | null }) =>
    post(`/api/shots/${id}/mark`, fields) as Promise<Shot>,
  markRush: (id: number, fields: { user_verdict?: string | null; user_rating?: number | null }) =>
    post(`/api/rushes/${id}/mark`, fields) as Promise<Rush>,
  acceptAll: () => post("/api/shots/accept-all") as Promise<{ validated: number }>,
  saveSettings: (fields: Record<string, unknown>) => post("/api/settings", fields),
  exportSegments: () =>
    post("/api/export") as Promise<{ path: string; count: number; seconds: number }>,
  montageOptions: () => req<MontageOptions>("/api/montage/options"),
  montageVariants: (body: Record<string, unknown>) =>
    post("/api/montage/variants", body) as Promise<{
      director: string;
      variants: Variant[];
    }>,
  montageRender: (body: Record<string, unknown>) => post("/api/montage/render", body),
  montageOutputs: () =>
    req<{ name: string; sizeBytes: number; modified: number }[]>(
      "/api/montage/outputs",
    ),
  montageVideoUrl: (name: string) => `/api/montage/video/${encodeURIComponent(name)}`,
  montagePreview: (index: number) =>
    post("/api/montage/preview", { index }) as Promise<{ name: string; ready: boolean }>,
  montagePreviewUrl: (name: string) => `/api/montage/preview/${encodeURIComponent(name)}`,
  thumbUrl: (id: number) => `/api/thumb/${id}`,
  shotThumbUrl: (id: number) => `/api/shot-thumb/${id}`,
  mediaUrl: (id: number) => `/api/media/${id}`,
};

// --- formats ---------------------------------------------------------------

export function fmtDuration(seconds: number | null | undefined): string {
  if (!seconds) return "—";
  const total = Math.round(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  if (total >= 3600) {
    const h = Math.floor(total / 3600);
    return `${h} h ${String(Math.floor((total % 3600) / 60)).padStart(2, "0")}`;
  }
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function fmtTimecode(seconds: number): string {
  const total = Math.max(0, seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = Math.floor(total % 60);
  const f = Math.floor((total % 1) * 25);
  return [h, m, s, f].map((v) => String(v).padStart(2, "0")).join(":");
}

export function fmtBytes(bytes: number): string {
  if (!bytes) return "—";
  const go = bytes / 1024 ** 3;
  return go >= 1 ? `${go.toFixed(1)} Go` : `${Math.round(bytes / 1024 ** 2)} Mo`;
}
