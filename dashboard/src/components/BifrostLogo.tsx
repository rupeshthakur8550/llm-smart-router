export type LogoVariant = "v1" | "v2" | "v3" | "v4" | "v5" | "v6";

export const LOGO_VARIANTS: Array<{ id: LogoVariant; name: string; desc: string }> = [
  { id: "v1", name: "V1 · Classic Circuit", desc: "Bold navy-to-teal converging nodes" },
  { id: "v2", name: "V2 · Bifröst Prism", desc: "4-color rainbow bridge converging" },
  { id: "v3", name: "V3 · Precision Thin", desc: "Sleek fine-line circuit traces" },
  { id: "v4", name: "V4 · Squircle Badge", desc: "App-icon badge with white knockout" },
  { id: "v5", name: "V5 · Dual-Tone Fork", desc: "Two-tone outer chevron & inner fork" },
  { id: "v6", name: "V6 · Adaptive Mono", desc: "Crisp monochrome for Dark & Cream" }
];

export function BifrostLogo({
  variant = "v1",
  className = "h-8 w-8"
}: {
  variant?: LogoVariant;
  className?: string;
}) {
  if (variant === "v4") {
    return (
      <svg viewBox="0 0 64 64" fill="none" className={className}>
        <defs>
          <linearGradient id="bf-v4" x1="6" y1="32" x2="58" y2="32" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#1e2a6e" />
            <stop offset="100%" stopColor="#0f8b8d" />
          </linearGradient>
        </defs>
        <rect x="2" y="2" width="60" height="60" rx="16" fill="url(#bf-v4)" />
        <g stroke="#ffffff" strokeWidth="4.2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M26 16 L51 32 L26 48" />
          <path d="M16 26 H25 L31 32 H49" />
          <path d="M21 38 H25 L31 32" />
        </g>
        <circle cx="24" cy="16" r="4.5" fill="url(#bf-v4)" stroke="#ffffff" strokeWidth="3.5" />
        <circle cx="14" cy="26" r="4.5" fill="url(#bf-v4)" stroke="#ffffff" strokeWidth="3.5" />
        <circle cx="19" cy="38" r="4.5" fill="url(#bf-v4)" stroke="#ffffff" strokeWidth="3.5" />
        <circle cx="24" cy="48" r="4.5" fill="url(#bf-v4)" stroke="#ffffff" strokeWidth="3.5" />
      </svg>
    );
  }

  if (variant === "v3") {
    return (
      <svg viewBox="0 0 64 64" fill="none" className={className}>
        <defs>
          <linearGradient id="bf-v3" x1="6" y1="32" x2="58" y2="32" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#38bdf8" />
            <stop offset="100%" stopColor="#2dd4bf" />
          </linearGradient>
        </defs>
        <g stroke="url(#bf-v3)" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
          <path d="M26 12 L55 32 L26 52" />
          <path d="M13 24 H25 L33 32 H53" />
          <path d="M19 40 H25 L33 32" />
        </g>
        <circle cx="24" cy="12" r="4.5" fill="var(--bg-card)" stroke="url(#bf-v3)" strokeWidth="3" />
        <circle cx="10" cy="24" r="4.5" fill="var(--bg-card)" stroke="url(#bf-v3)" strokeWidth="3" />
        <circle cx="16" cy="40" r="4.5" fill="var(--bg-card)" stroke="url(#bf-v3)" strokeWidth="3" />
        <circle cx="24" cy="52" r="4.5" fill="var(--bg-card)" stroke="url(#bf-v3)" strokeWidth="3" />
        <circle cx="55" cy="32" r="2.5" fill="#2dd4bf" />
      </svg>
    );
  }

  if (variant === "v5") {
    return (
      <svg viewBox="0 0 64 64" fill="none" className={className}>
        <path
          d="M26 12 L56 32 L26 52"
          stroke="#0ea5e9"
          strokeWidth="5.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <path
          d="M13 24 H25 L33 32 H53 M19 40 H25 L33 32"
          stroke="#8b5cf6"
          strokeWidth="5"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="24" cy="12" r="5" fill="var(--bg-card)" stroke="#0ea5e9" strokeWidth="4" />
        <circle cx="10" cy="24" r="5" fill="var(--bg-card)" stroke="#8b5cf6" strokeWidth="4" />
        <circle cx="16" cy="40" r="5" fill="var(--bg-card)" stroke="#8b5cf6" strokeWidth="4" />
        <circle cx="24" cy="52" r="5" fill="var(--bg-card)" stroke="#0ea5e9" strokeWidth="4" />
      </svg>
    );
  }

  if (variant === "v2") {
    return (
      <svg viewBox="0 0 64 64" fill="none" className={className}>
        <defs>
          <linearGradient id="bf-v2-top" x1="20" y1="12" x2="56" y2="32" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#8b5cf6" />
            <stop offset="100%" stopColor="#0ea5e9" />
          </linearGradient>
          <linearGradient id="bf-v2-bot" x1="20" y1="52" x2="56" y2="32" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#f59e0b" />
            <stop offset="100%" stopColor="#10b981" />
          </linearGradient>
          <linearGradient id="bf-v2-mid" x1="10" y1="32" x2="55" y2="32" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#0ea5e9" />
            <stop offset="55%" stopColor="#10b981" />
            <stop offset="100%" stopColor="#f59e0b" />
          </linearGradient>
        </defs>
        {/* Top outer arm: Violet -> Sky */}
        <path
          d="M26 12 L56 32"
          stroke="url(#bf-v2-top)"
          strokeWidth="5.5"
          strokeLinecap="round"
        />
        {/* Bottom outer arm: Amber -> Emerald */}
        <path
          d="M26 52 L56 32"
          stroke="url(#bf-v2-bot)"
          strokeWidth="5.5"
          strokeLinecap="round"
        />
        {/* Upper inner arm: Sky -> Center spine */}
        <path
          d="M13 24 H25 L33 32 H53"
          stroke="url(#bf-v2-mid)"
          strokeWidth="5.2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        {/* Lower inner arm: Emerald -> Center */}
        <path
          d="M19 40 H25 L33 32"
          stroke="#10b981"
          strokeWidth="5.2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        {/* 4 distinct Bifröst nodes */}
        <circle cx="24" cy="12" r="5" fill="var(--bg-card)" stroke="#8b5cf6" strokeWidth="4.2" />
        <circle cx="10" cy="24" r="5" fill="var(--bg-card)" stroke="#0ea5e9" strokeWidth="4.2" />
        <circle cx="16" cy="40" r="5" fill="var(--bg-card)" stroke="#10b981" strokeWidth="4.2" />
        <circle cx="24" cy="52" r="5" fill="var(--bg-card)" stroke="#f59e0b" strokeWidth="4.2" />
      </svg>
    );
  }

  const gradId = variant === "v6" ? "bf-v6" : "bf-v1";
  const strokeRef = variant === "v6" ? "currentColor" : `url(#${gradId})`;

  return (
    <svg viewBox="0 0 64 64" fill="none" className={className}>
      <defs>
        <linearGradient id="bf-v1" x1="6" y1="32" x2="58" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#1e2a6e" />
          <stop offset="55%" stopColor="#1c5d82" />
          <stop offset="100%" stopColor="#1c8b8d" />
        </linearGradient>
        <linearGradient id="bf-v2" x1="6" y1="12" x2="58" y2="52" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#6366f1" />
          <stop offset="40%" stopColor="#0ea5e9" />
          <stop offset="75%" stopColor="#10b981" />
          <stop offset="100%" stopColor="#f59e0b" />
        </linearGradient>
      </defs>
      <g stroke={strokeRef} strokeWidth="5.5" strokeLinecap="round" strokeLinejoin="round">
        <path d="M26 12 L56 32 L26 52" />
        <path d="M13 24 H25 L33 32 H53" />
        <path d="M19 40 H25 L33 32" />
      </g>
      <circle cx="24" cy="12" r="5" fill="var(--bg-card)" stroke={strokeRef} strokeWidth="4.2" />
      <circle cx="10" cy="24" r="5" fill="var(--bg-card)" stroke={strokeRef} strokeWidth="4.2" />
      <circle cx="16" cy="40" r="5" fill="var(--bg-card)" stroke={strokeRef} strokeWidth="4.2" />
      <circle cx="24" cy="52" r="5" fill="var(--bg-card)" stroke={strokeRef} strokeWidth="4.2" />
    </svg>
  );
}

export function BifrostWordmark({ compact = false }: { compact?: boolean }) {
  return (
    <span
      className={`font-display inline-flex items-start font-semibold tracking-wide ${
        compact ? "text-sm" : "text-[15px]"
      }`}
    >
      <span className="text-[var(--text-primary)]">LLM-</span>
      <span className="bg-gradient-to-r from-sky-400 via-indigo-400 to-purple-500 bg-clip-text text-transparent">
        Bifrost
      </span>
      <svg
        viewBox="0 0 24 24"
        fill="none"
        className={`-mt-1 ml-0.5 shrink-0 ${compact ? "h-3 w-3" : "h-3.5 w-3.5"}`}
      >
        <defs>
          <linearGradient id="bf-star" x1="0" y1="0" x2="24" y2="24" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#38bdf8" />
            <stop offset="100%" stopColor="#a855f7" />
          </linearGradient>
        </defs>
        <path
          d="M12 2 L14.4 9.6 L22 12 L14.4 14.4 L12 22 L9.6 14.4 L2 12 L9.6 9.6 Z"
          fill="url(#bf-star)"
        />
      </svg>
    </span>
  );
}
