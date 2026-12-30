import { useState } from "react";
import { Clock } from "@phosphor-icons/react";
import { api } from "../../lib/api";
import type { QueueView } from "../../lib/types";
import { useNow } from "../../lib/useNow";
import { clockTime } from "./queueStore";

const WARN_BEFORE = 10 * 60 * 1000;

/** Says when testing hours are about to end while something runs, and what is on hold after. */
export function HoursBanner({
  name,
  queue,
  onOpenScope,
}: {
  name: string;
  queue: QueueView;
  onOpenScope: () => void;
}) {
  const [seen, setSeen] = useState<string | null>(null);
  const now = useNow(queue.hoursChangeAt !== null, 10_000);
  const changeAt = queue.hoursChangeAt;
  if (!changeAt) return null;

  const held = queue.open.filter((item) => item.state === "held_by_hours");
  if (held.length > 0) {
    const what = held.length === 1 ? held[0].title : `${held.length} runs`;
    const are = held.length === 1 ? "is" : "are";
    return (
      <div className="notice notice-warn hours-banner" role="status">
        <Clock size={16} />
        <div className="notice-sub">
          {queue.hoursOpen
            ? `${name}: testing hours have started. ${what} ${are} still on hold.`
            : queue.resumesByItself
              ? `${name}: testing hours have ended. ${what} ${held.length === 1 ? "goes" : "go"} on ${clockTime(changeAt)}.`
              : `${name}: testing hours have ended. ${what} ${are} on hold.`}
        </div>
        {!queue.resumesByItself && (
          <button
            type="button"
            className="pbtn pbtn-primary"
            onClick={() => void api.resumeHeldRun(queue.engagementId)}
          >
            {queue.hoursOpen ? "Resume" : `Resume ${clockTime(changeAt)}`}
          </button>
        )}
        <button
          type="button"
          className="pbtn"
          onClick={() => held.forEach((item) => void api.stopQueueItem(item.id))}
        >
          {held.length === 1 ? "Stop it" : "Stop them"}
        </button>
      </div>
    );
  }

  const left = Date.parse(changeAt) - now;
  const running = queue.open.some((item) => item.state === "running");
  if (!queue.hoursOpen || !running || left > WARN_BEFORE || left <= 0 || seen === changeAt) {
    return null;
  }
  return (
    <div className="notice notice-warn hours-banner" role="status">
      <Clock size={16} />
      <div className="notice-sub">
        {name}: testing hours end {clockTime(changeAt)}, in {Math.ceil(left / 60_000)} min. What
        runs then goes on hold.
      </div>
      <button type="button" className="pbtn" onClick={onOpenScope}>
        Change hours
      </button>
      <button type="button" className="pbtn" onClick={() => setSeen(changeAt)}>
        OK
      </button>
    </div>
  );
}
