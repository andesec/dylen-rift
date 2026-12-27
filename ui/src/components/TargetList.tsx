import { useEffect, useRef, useState } from "react";

interface TargetListProps {
  targets: string[];
  /** Text typed but not added yet; the parent keeps it so it survives a screen change. */
  draft: string;
  addLabel: string;
  placeholder: string;
  onDraftChange: (next: string) => void;
  onAdd: () => void;
  onRemove: (target: string) => void;
}

/** Scope entries as plain text with a remove button, and a field that appears on Add. */
export function TargetList({
  targets,
  draft,
  addLabel,
  placeholder,
  onDraftChange,
  onAdd,
  onRemove,
}: TargetListProps) {
  const [adding, setAdding] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const addRef = useRef<HTMLButtonElement | null>(null);
  const showInput = adding || draft.length > 0;

  useEffect(() => {
    if (adding) inputRef.current?.focus();
  }, [adding]);

  return (
    <div className="tag-list">
      {targets.map((target) => (
        <span key={target} className="target">
          {target}
          <button
            type="button"
            className="target-x"
            aria-label={`Remove ${target}`}
            data-tip="Remove"
            onClick={() => {
              onRemove(target);
              addRef.current?.focus();
            }}
          >
            ×
          </button>
        </span>
      ))}
      {showInput ? (
        <input
          ref={inputRef}
          type="text"
          className="field-in field-mono"
          value={draft}
          placeholder={placeholder}
          aria-label={addLabel}
          onChange={(e) => onDraftChange(e.target.value)}
          onBlur={() => {
            onAdd();
            setAdding(false);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              onAdd();
            }
            if (e.key === "Escape") {
              onDraftChange("");
              setAdding(false);
              requestAnimationFrame(() => addRef.current?.focus());
            }
          }}
        />
      ) : (
        <button
          ref={addRef}
          type="button"
          className="link-btn"
          onClick={() => setAdding(true)}
        >
          + {addLabel}
        </button>
      )}
    </div>
  );
}
