import type { ReactNode } from "react";

export type StateTone = "quiet" | "accent" | "warn" | "red";

/** A state shown as an icon; its name is read out and shown on hover. */
export function StateIcon({
  label,
  tone = "quiet",
  children,
}: {
  label: string;
  tone?: StateTone;
  children: ReactNode;
}) {
  return (
    <span className={`st st-${tone}`} role="img" aria-label={label} data-tip={label}>
      {children}
    </span>
  );
}
