import { useState } from "react";
import type { TestingHours } from "../../lib/types";

const DAY = 24 * 60;

function wrapDay(minutes: number): number {
  return ((minutes % DAY) + DAY) % DAY;
}

function toClock(minutes: number): string {
  const hours = String(Math.floor(minutes / 60)).padStart(2, "0");
  return `${hours}:${String(minutes % 60).padStart(2, "0")}`;
}

/** Minutes this place is behind UTC, as it is today. */
function offset(): number {
  return new Date().getTimezoneOffset();
}

/** When testing is allowed, entered in the user's own time and kept in UTC. */
export function TestingHoursRow({
  hours,
  onChange,
}: {
  hours: TestingHours;
  onChange: (next: TestingHours) => void;
}) {
  const local = (utc: number) => toClock(wrapDay(utc - offset()));
  const set = (field: "startMinuteUtc" | "endMinuteUtc", clock: string) => {
    const [h, m] = clock.split(":").map(Number);
    // The field is empty while a time is being typed.
    if (Number.isNaN(h) || Number.isNaN(m)) return;
    onChange({ ...hours, [field]: wrapDay(h * 60 + m + offset()) });
  };
  return (
    <div className="setting-row">
      <div className="sr-info">
        <div className="sr-name">Testing hours</div>
        <div className="sr-desc">
          {hours.enabled
            ? `Your time. That is ${toClock(hours.startMinuteUtc)} to ${toClock(hours.endMinuteUtc)} UTC, and stays so when clocks change. Outside these hours nothing leaves the container.`
            : "Any time. Turn on to only allow testing during certain hours."}
        </div>
      </div>
      <div className="sr-ctrl">
        {hours.enabled && (
          <>
            <input
              type="time"
              className="field-in field-sm"
              aria-label="Testing starts"
              value={local(hours.startMinuteUtc)}
              onChange={(e) => set("startMinuteUtc", e.target.value)}
            />
            <span>to</span>
            <input
              type="time"
              className="field-in field-sm"
              aria-label="Testing ends"
              value={local(hours.endMinuteUtc)}
              onChange={(e) => set("endMinuteUtc", e.target.value)}
            />
          </>
        )}
        <button
          type="button"
          className="switch"
          role="switch"
          aria-checked={hours.enabled}
          aria-label="Testing hours"
          onClick={() =>
            onChange(
              hours.startMinuteUtc === hours.endMinuteUtc
                ? {
                    enabled: !hours.enabled,
                    // Nothing was ever chosen: start with the working day here.
                    startMinuteUtc: wrapDay(9 * 60 + offset()),
                    endMinuteUtc: wrapDay(17 * 60 + offset()),
                  }
                : { ...hours, enabled: !hours.enabled },
            )
          }
        />
      </div>
    </div>
  );
}

/** A number that can be turned off. Off means no limit. */
export function LimitRow({
  name,
  description,
  unit,
  value,
  usual,
  onChange,
}: {
  name: string;
  description: string;
  unit?: string;
  value: number | null;
  /** Where it starts when it is turned on. */
  usual: number;
  onChange: (next: number | null) => void;
}) {
  // Kept as typed, so a field can be empty for a moment without becoming a limit of zero.
  const [text, setText] = useState<string | null>(null);
  return (
    <div className="setting-row">
      <div className="sr-info">
        <div className="sr-name">{name}</div>
        <div className="sr-desc">{value === null ? "No limit." : description}</div>
      </div>
      <div className="sr-ctrl">
        {value !== null && (
          <>
            {unit && <span>{unit}</span>}
            <input
              type="number"
              min={1}
              className="field-sm"
              aria-label={name}
              value={text ?? String(value)}
              onChange={(e) => {
                setText(e.target.value);
                const next = Number(e.target.value);
                if (next >= 1) onChange(unit ? next : Math.floor(next));
              }}
              onBlur={() => setText(null)}
            />
          </>
        )}
        <button
          type="button"
          className="switch"
          role="switch"
          aria-checked={value !== null}
          aria-label={`Limit: ${name}`}
          onClick={() => onChange(value === null ? usual : null)}
        />
      </div>
    </div>
  );
}
