import { useSlidingMark } from "../lib/useSlidingMark";

interface SegmentedProps<T extends string> {
  label: string;
  value: T;
  options: readonly { value: T; label: string; disabled?: boolean }[];
  onChange: (next: T) => void;
}

/** A small picker for a few choices; the highlight slides to the chosen one. */
export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: SegmentedProps<T>) {
  const { groupRef, markRef } = useSlidingMark<HTMLDivElement>(value);
  return (
    <div ref={groupRef} className="seg" role="group" aria-label={label}>
      <span ref={markRef} className="seg-mark" aria-hidden="true" />
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          className={`seg-b ${option.value === value ? "active" : ""}`}
          aria-pressed={option.value === value}
          disabled={option.disabled}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
