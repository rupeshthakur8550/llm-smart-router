import { useState } from "react";
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import Skeleton from "react-loading-skeleton";
import { FiCheck, FiCopy } from "react-icons/fi";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function Card({
  className,
  children
}: {
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        "rounded-[20px] border border-[var(--border-subtle)] bg-[var(--bg-card)] shadow-[var(--shadow-card)] transition-colors duration-200",
        className
      )}
    >
      {children}
    </div>
  );
}

export function SpotlightCard({
  className,
  children
}: {
  className?: string;
  children: React.ReactNode;
}) {
  const [pos, setPos] = useState({ x: 0, y: 0, active: false });

  return (
    <div
      onMouseMove={(e) => {
        const rect = e.currentTarget.getBoundingClientRect();
        setPos({ x: e.clientX - rect.left, y: e.clientY - rect.top, active: true });
      }}
      onMouseLeave={() => setPos((p) => ({ ...p, active: false }))}
      className={cn(
        "relative overflow-hidden rounded-[20px] border border-[var(--border-subtle)] bg-[var(--bg-card)] shadow-[var(--shadow-card)] transition-all duration-200 hover:border-[var(--border-strong)]",
        className
      )}
    >
      {pos.active && (
        <div
          className="pointer-events-none absolute -inset-px opacity-60 transition-opacity duration-300"
          style={{
            background: `radial-gradient(280px circle at ${pos.x}px ${pos.y}px, var(--spotlight-color), transparent 70%)`
          }}
        />
      )}
      <div className="relative z-10">{children}</div>
    </div>
  );
}

type BadgeVariant = "neutral" | "success" | "warning" | "danger" | "info" | "accent";

const BADGE_STYLES: Record<BadgeVariant, string> = {
  neutral: "bg-[var(--bg-muted)] text-[var(--text-secondary)] border-[var(--border-subtle)]",
  success:
    "bg-emerald-500/12 text-emerald-600 dark:text-emerald-300 border-emerald-500/25",
  warning: "bg-amber-500/12 text-amber-700 dark:text-amber-300 border-amber-500/25",
  danger: "bg-rose-500/12 text-rose-600 dark:text-rose-300 border-rose-500/25",
  info: "bg-sky-500/12 text-sky-700 dark:text-sky-300 border-sky-500/25",
  accent: "bg-violet-500/12 text-violet-700 dark:text-violet-300 border-violet-500/25"
};

export function Badge({
  variant = "neutral",
  className,
  children
}: {
  variant?: BadgeVariant;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium tracking-tight",
        BADGE_STYLES[variant],
        className
      )}
    >
      {children}
    </span>
  );
}

export function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);

  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        navigator.clipboard?.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1400);
      }}
      title="Copy"
      className="inline-flex h-6 w-6 items-center justify-center rounded-md text-[var(--text-muted)] transition hover:bg-[var(--bg-muted)] hover:text-[var(--text-primary)]"
    >
      {copied ? <FiCheck className="h-3.5 w-3.5 text-emerald-500" /> : <FiCopy className="h-3 w-3" />}
    </button>
  );
}

export function DashboardSkeleton() {
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        {Array.from({ length: 6 }).map((_, idx) => (
          <Card key={idx} className="p-4">
            <Skeleton height={12} width="55%" />
            <div className="mt-3">
              <Skeleton height={28} width="70%" />
            </div>
            <div className="mt-2">
              <Skeleton height={11} width="80%" />
            </div>
          </Card>
        ))}
      </div>
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Card className="p-5 lg:col-span-2">
          <Skeleton height={16} width="35%" />
          <div className="mt-4">
            <Skeleton height={240} />
          </div>
        </Card>
        <Card className="p-5">
          <Skeleton height={16} width="45%" />
          <div className="mt-4">
            <Skeleton height={240} />
          </div>
        </Card>
      </div>
    </div>
  );
}
