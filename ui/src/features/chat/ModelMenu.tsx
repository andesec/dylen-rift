import { useEffect, useState } from "react";
import { PopoverButton } from "../../components/PopoverButton";
import { formatShare, formatUsd, levelName, modelName, unknownCosts } from "../../lib/aiFormat";
import { api } from "../../lib/api";
import type { AiConnection, AiModel, AiTotals, ThinkingLevel } from "../../lib/types";
import type { ModelPick } from "./chatStore";

export interface OfferedModel {
  connection: AiConnection;
  model: AiModel;
}

/** A choice of this model, at the wanted level when it has that one. */
export function pickOf(
  { connection, model }: OfferedModel,
  wanted: ThinkingLevel | null = null,
): ModelPick {
  return {
    connectionId: connection.id,
    modelId: model.reported.id,
    level: wanted && model.levels.includes(wanted) ? wanted : model.startLevel,
  };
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
  return (
    <PopoverButton
      text={current ? modelName(current.model) : "Choose a model"}
      label="Model"
      className="model-menu"
    >
      {(close) => {
        const choose = (action: () => void) => {
          close();
          action();
        };
        return (
          <>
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
            <Spend engagementId={engagementId} />
            <div className="pop-row">
              <button type="button" className="link-btn" onClick={() => choose(onOpenActivity)}>
                AI activity
              </button>
              <button type="button" className="link-btn" onClick={() => choose(onOpenConnections)}>
                AI connections
              </button>
            </div>
          </>
        );
      }}
    </PopoverButton>
  );
}

function Spend({ engagementId }: { engagementId: string }) {
  const [totals, setTotals] = useState<AiTotals | null>(null);
  useEffect(() => {
    api
      .getAiTotals(engagementId)
      .then(setTotals)
      .catch((err) => console.error("[Dylen Rift] AI totals", err));
  }, [engagementId]);

  if (!totals || totals.calls === 0) return null;
  return (
    <>
      <div className="pop-row">
        <span>From cache</span>
        <strong>
          {totals.input > 0 ? formatShare(totals.cacheRead, totals.input) : "Unknown"}
        </strong>
      </div>
      <div className="pop-row">
        <span>Spent in this engagement</span>
        <strong>{[formatUsd(totals.cost), unknownCosts(totals)].filter(Boolean).join(", ")}</strong>
      </div>
    </>
  );
}

interface ThinkingMenuProps {
  model: AiModel;
  level: ThinkingLevel;
  onPick: (level: ThinkingLevel) => void;
}

/** How long the model thinks before it answers. Only shows levels the model really has. */
export function ThinkingMenu({ model, level, onPick }: ThinkingMenuProps) {
  return (
    <PopoverButton
      text={`Thinking: ${levelName(level, model.levels)}`}
      label="Thinking"
      className="thinking-menu"
    >
      {(close) => (
        <>
          {model.levels.map((option) => (
            <button
              key={option}
              type="button"
              className="pop-opt"
              aria-pressed={option === level}
              onClick={() => {
                close();
                onPick(option);
              }}
            >
              <strong>{levelName(option, model.levels)}</strong>
            </button>
          ))}
          <p className="hint pop-hint">
            More thinking helps with hard questions, but is slower and usually costs more.
          </p>
        </>
      )}
    </PopoverButton>
  );
}
