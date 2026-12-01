/**
 * Icônes reprises telles quelles de la maquette (jeu Feather, trait 2px).
 */

type Props = { size?: number; color?: string; width?: number };

const base = (size: number, color: string, width: number) => ({
  width: size,
  height: size,
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: color,
  strokeWidth: width,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
});

export const Logo = ({ size = 22, color = "#4cc9c0", width = 2 }: Props) => (
  <svg {...base(size, color, width)}>
    <circle cx="6" cy="6" r="3" />
    <circle cx="6" cy="18" r="3" />
    <line x1="20" y1="4" x2="8.1" y2="15.9" />
    <line x1="14.5" y1="14.5" x2="20" y2="20" />
    <line x1="8.1" y1="8.1" x2="12" y2="12" />
  </svg>
);

export const Folder = ({ size = 16, color = "currentColor", width = 2 }: Props) => (
  <svg {...base(size, color, width)}>
    <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
  </svg>
);

export const Download = ({ size = 16, color = "currentColor", width = 2.2 }: Props) => (
  <svg {...base(size, color, width)}>
    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
    <polyline points="7 10 12 15 17 10" />
    <line x1="12" y1="15" x2="12" y2="3" />
  </svg>
);

export const Search = ({ size = 14, color = "#9a9ba5", width = 2 }: Props) => (
  <svg {...base(size, color, width)}>
    <circle cx="11" cy="11" r="7" />
    <line x1="21" y1="21" x2="16.6" y2="16.6" />
  </svg>
);

export const Grid = ({ size = 14, color = "currentColor", width = 2 }: Props) => (
  <svg {...base(size, color, width)}>
    <rect x="3" y="3" width="7" height="7" />
    <rect x="14" y="3" width="7" height="7" />
    <rect x="3" y="14" width="7" height="7" />
    <rect x="14" y="14" width="7" height="7" />
  </svg>
);

export const List = ({ size = 14, color = "currentColor", width = 2 }: Props) => (
  <svg {...base(size, color, width)}>
    <line x1="8" y1="6" x2="21" y2="6" />
    <line x1="8" y1="12" x2="21" y2="12" />
    <line x1="8" y1="18" x2="21" y2="18" />
    <line x1="3" y1="6" x2="3.01" y2="6" />
    <line x1="3" y1="12" x2="3.01" y2="12" />
    <line x1="3" y1="18" x2="3.01" y2="18" />
  </svg>
);

export const Play = ({ size = 26, color = "#ffffff" }: Props) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill={color}>
    <polygon points="7 4 20 12 7 20 7 4" />
  </svg>
);
