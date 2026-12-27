import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { CaretDown } from "@phosphor-icons/react";
import { api } from "../../lib/api";
import { formatShare, formatUsd, modelName, unknownCosts } from "../../lib/aiFormat";
import { placeNear } from "../../lib/placeNear";
import type { AiConnection, AiModel, AiTotals } from "../../lib/types";
import { useDismiss } from "../../lib/useDismiss";
import type { ModelPick } from "./chatStore";

export interface OfferedModel {
  connection: AiConnection;
  model: AiModel;
}

export function pickOf({ connection, model }: OfferedModel): ModelPick {
  return { connectionId: connection.id, modelId: model.reported.id };
}

interface ModelMenuProps {
  engagementId: string;
  offered: OfferedModel[];
  current: OfferedModel | null;
  localAiOnly: boolean;
  onPick: (pick: ModelPick) => void;
  onOpenActivity: () => void;
  onOpenConnections: () => void;
}

/** The model for this chat, and what the engagement's AI use has cost so far. */
export function ModelMenu({
  engagementId,
  offered,
  current,
  localAiOnly,
  onPick,
  onOpenActivity,
  onOpenConnections,
}: ModelMenuProps) {
  const [open, setOpen] = useState(false);
  const [totals, setTotals] = useState<AiTotals | null>(null);
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(open, wrapRef, menuRef, close);

  useEffect(() => {
    if (!open) return;
    api
      .getAiTotals(engagementId)
      .then(setTotals)
      .catch((err) => console.error("[Dylen Rift] AI totals", err));
  }, [open, engagementId]);

  useLayoutEffect(() => {
    if (!open || !menuRef.current || !wrapRef.current) return;
    placeNear(menuRef.current, wrapRef.current, "end", 6);
  }, [open, totals]);

  const choose = (action: () => void) => {
    setOpen(false);
    action();
  };

  return (
    <span ref={wrapRef} className="menu-wrap">
      <button
        type="button"
        className="c-meta"
        aria-expanded={open}
        data-tip={open ? undefined : "Choose a model"}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="c-meta-text">{current ? modelName(current.model) : "Choose a model"}</span>
        <CaretDown size={11} />
      </button>
      {open && (
        <div ref={menuRef} className="menu model-menu" role="group" aria-label="Model">
          <div className="model-menu-list">
            {offered.map((option) => {
              const { connection, model } = option;
              const local = model.runsOn === "own_device";
              const noTools = (model.reported.tools ?? model.own.tools) === false;
              return (
                <button
                  key={`${connection.id} ${model.reported.id}`}
                  type="button"
                  className="pop-opt"
                  aria-pressed={current?.model === model}
                  disabled={localAiOnly && !local}
                  onClick={() => choose(() => onPick(pickOf(option)))}
                >
                  <strong>{modelName(model)}</strong>
                  <span>
                    {connection.name} · {local ? "On your own device" : "Cloud"}
                    {noTools ? " · Chat only, can’t look things up" : ""}
                    {localAiOnly && !local ? " · Off, Local AI only is on" : ""}
                  </span>
                </button>
              );
            })}
          </div>
          {totals && totals.calls > 0 && (
            <>
              <div className="pop-row">
                <span>From cache</span>
                <strong>
                  {totals.input > 0 ? formatShare(totals.cacheRead, totals.input) : "Unknown"}
                </strong>
              </div>
              <div className="pop-row">
                <span>Spent in this engagement</span>
                <strong>
                  {[formatUsd(totals.cost), unknownCosts(totals)].filter(Boolean).join(", ")}
                </strong>
              </div>
            </>
          )}
          <div className="pop-row">
            <button type="button" className="link-btn" onClick={() => choose(onOpenActivity)}>
              AI activity
            </button>
            <button type="button" className="link-btn" onClick={() => choose(onOpenConnections)}>
              AI connections
            </button>
          </div>
        </div>
      )}
    </span>
  );
}
