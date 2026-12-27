import { useCallback, useEffect, useState } from "react";
import {
  ArrowClockwise,
  ArrowLeft,
  CheckCircle,
  CircleNotch,
  Prohibit,
  StopCircle,
  WarningCircle,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { StateIcon } from "../../components/StateIcon";
import { callCost, formatShare, formatTokens, formatUsd, levelName } from "../../lib/aiFormat";
import { api, toUserError } from "../../lib/api";
import type { AiCall, AiTotals, Engagement } from "../../lib/types";

const PAGE = 200;

const PURPOSES: Record<AiCall["purpose"], string> = {
  chat: "Answer in Chat",
  summary: "Shorten a long chat",
};

function CallState({ call }: { call: AiCall }) {
  switch (call.status) {
    case "pending":
      return (
        <StateIcon label="Running">
          <CircleNotch size={16} className="spin" />
        </StateIcon>
      );
    case "done":
      return (
        <StateIcon label="Done">
          <CheckCircle size={16} />
        </StateIcon>
      );
    case "stopped":
      return (
        <StateIcon label="Stopped by you">
          <StopCircle size={16} />
        </StateIcon>
      );
    case "refused":
      return (
        <StateIcon label="The model declined">
          <Prohibit size={16} />
        </StateIcon>
      );
    default:
      return (
        <StateIcon
          label={call.error ?? (call.status === "cut_off" ? "Cut off when Rift closed" : "Failed")}
          tone="warn"
        >
          <WarningCircle size={16} />
        </StateIcon>
      );
  }
}

function startTime(iso: string): string {
  const at = new Date(iso);
  const today = at.toDateString() === new Date().toDateString();
  return today
    ? at.toLocaleTimeString()
    : at.toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
}

interface AiActivityViewProps {
  engagement: Engagement;
  /** `null` goes back to whichever chat was open. */
  onOpenChat: (threadId: string | null) => void;
}

export function AiActivityView({ engagement, onOpenChat }: AiActivityViewProps) {
  const [calls, setCalls] = useState<AiCall[] | null>(null);
  const [totals, setTotals] = useState<AiTotals | null>(null);
  const [limit, setLimit] = useState(PAGE);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [list, sums] = await Promise.all([
        api.listAiCalls(engagement.id, limit),
        api.getAiTotals(engagement.id),
      ]);
      setCalls(list);
      setTotals(sums);
      setError(null);
    } catch (err) {
      setError(toUserError(err, "Could not load the AI activity."));
    }
  }, [engagement.id, limit]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">AI activity</h1>
            <p className="sheet-sub">
              Every AI call in {engagement.name}, what it was for and what it cost.
            </p>
          </div>
          <div className="btn-group">
            <IconButton label="Refresh" onClick={() => void load()}>
              <ArrowClockwise size={16} />
            </IconButton>
            <button type="button" className="pbtn" onClick={() => onOpenChat(null)}>
              <ArrowLeft size={13} />
              Chat
            </button>
          </div>
        </div>

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{error}</div>
          </div>
        )}

        {totals && totals.calls === 0 && (
          <p className="hint">No AI calls yet. They appear here once you ask something in Chat.</p>
        )}

        {totals && totals.calls > 0 && calls && (
          <>
            <div className="stat-strip">
              <div>
                <div className="stat-val">{formatUsd(totals.cost)}</div>
                <div className="stat-k">
                  Spent{totals.unknownCosts > 0 ? `, plus ${totals.unknownCosts} unknown` : ""}
                </div>
              </div>
              <div>
                <div className="stat-val">{totals.calls}</div>
                <div className="stat-k">Calls</div>
              </div>
              <div>
                <div className="stat-val">
                  {totals.input > 0 ? formatShare(totals.cacheRead, totals.input) : "Unknown"}
                </div>
                <div className="stat-k">Input from cache</div>
              </div>
              <div>
                <div className="stat-val">{totals.failed}</div>
                <div className="stat-k">Failed</div>
              </div>
            </div>

            <div className="at">
              <div className="at-row at-head">
                <span />
                <span>For</span>
                <span>Model</span>
                <span className="num">Input</span>
                <span className="num">Cached</span>
                <span className="num">Output</span>
                <span className="num">Cost</span>
                <span className="num">Started</span>
              </div>
              {calls.map((call) => {
                const { input, cacheRead, output } = call.usage;
                return (
                  <button
                    key={call.id}
                    type="button"
                    className="at-row"
                    disabled={call.threadId === null}
                    data-tip={call.threadId ? "Open this chat" : undefined}
                    onClick={() => onOpenChat(call.threadId)}
                  >
                    <CallState call={call} />
                    <span>{PURPOSES[call.purpose]}</span>
                    <span className="at-dim">
                      {call.modelName}
                      {call.host ? ` · ${call.host}` : ""}
                      {call.level ? ` · Thinking ${levelName(call.level).toLowerCase()}` : ""}
                    </span>
                    <span className="num">{input === null ? "–" : formatTokens(input)}</span>
                    <span className="num">
                      {input && cacheRead !== null ? formatShare(cacheRead, input) : "–"}
                    </span>
                    <span className="num">{output === null ? "–" : formatTokens(output)}</span>
                    <span className="num">{callCost(call)}</span>
                    <span className="num at-dim">{startTime(call.startedAt)}</span>
                  </button>
                );
              })}
            </div>
            {calls.length === limit && (
              <div>
                <button type="button" className="pbtn" onClick={() => setLimit(limit + PAGE)}>
                  Show older calls
                </button>
              </div>
            )}
            <p className="hint">
              “~” marks a cost worked out from the list price, because the provider didn’t name one.
              Unknown costs are left out of the sum.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
