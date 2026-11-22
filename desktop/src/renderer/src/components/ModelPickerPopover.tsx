import React, { useEffect, useState } from 'react';
import { Check, CaretLeft, CaretRight, ArrowCounterClockwise } from '@phosphor-icons/react';

export interface ReasoningOption {
  key: string;
  label: string;
}

export interface ModelItem {
  id: string;
  name: string;
  family?: string;
  reasoningLevels?: string[];
  defaultReasoning?: string;
  description?: string;
}

export const KNOWN_REASONING_LEVELS: Record<string, ReasoningOption> = {
  off: { key: 'off', label: 'Off' },
  disabled: { key: 'disabled', label: 'Off' },
  on: { key: 'on', label: 'On' },
  enabled: { key: 'enabled', label: 'On' },
  minimal: { key: 'minimal', label: 'Minimal' },
  low: { key: 'low', label: 'Low' },
  medium: { key: 'medium', label: 'Medium' },
  high: { key: 'high', label: 'High' },
  xhigh: { key: 'xhigh', label: 'Extra High' },
  max: { key: 'max', label: 'Max' },
};

/**
 * Resolves the available reasoning levels for a given model.
 */
export function getModelReasoningLevels(model: ModelItem | undefined, modelId: string): ReasoningOption[] {
  if (model?.reasoningLevels && Array.isArray(model.reasoningLevels)) {
    if (model.reasoningLevels.length === 0) return [];
    return model.reasoningLevels.map(
      (k) => KNOWN_REASONING_LEVELS[k.toLowerCase()] || { key: k, label: k.charAt(0).toUpperCase() + k.slice(1) }
    );
  }

  const id = (model?.id || modelId).toLowerCase();
  const family = (model?.family || '').toLowerCase();

  // 1. DeepSeek: 5 levels (minimal, low, medium, high, xhigh)
  if (family === 'deepseek' || id.includes('deepseek')) {
    return [
      KNOWN_REASONING_LEVELS.minimal,
      KNOWN_REASONING_LEVELS.low,
      KNOWN_REASONING_LEVELS.medium,
      KNOWN_REASONING_LEVELS.high,
      KNOWN_REASONING_LEVELS.xhigh,
    ];
  }

  // 2. Muse Spark (Responses wire): 3 levels (low, medium, high)
  if (family === 'muse-spark' || id.includes('muse-spark')) {
    return [
      KNOWN_REASONING_LEVELS.low,
      KNOWN_REASONING_LEVELS.medium,
      KNOWN_REASONING_LEVELS.high,
    ];
  }

  // 3. MiMo V2.5 Pro / Anthropic / Qwen: 3 levels (low, medium, high)
  if (family === 'mimo' || id.includes('mimo') || family === 'qwen' || id.includes('qwen') || id.includes('minimax')) {
    return [
      KNOWN_REASONING_LEVELS.low,
      KNOWN_REASONING_LEVELS.medium,
      KNOWN_REASONING_LEVELS.high,
    ];
  }

  // 4. GLM / Kimi: GLM-5.3 uses the graded OpenCode Go ladder (low/high/max); other GLM and Kimi use a 2-state toggle (off, on)
  if (family === 'glm' || id.includes('glm') || family === 'kimi' || id.includes('kimi')) {
    const graded = id.includes('glm-5.3') || id.includes('glm5.3') || id.includes('glm-5-3') || id.includes('glm-5p3');
    if (graded) {
      return [KNOWN_REASONING_LEVELS.low, KNOWN_REASONING_LEVELS.high, KNOWN_REASONING_LEVELS.max];
    }
    return [
      KNOWN_REASONING_LEVELS.off,
      KNOWN_REASONING_LEVELS.on,
    ];
  }

  // 5. OpenAI o-series reasoning models (o1, o3, o3-mini): 3 levels (low, medium, high)
  if (id.startsWith('o1') || id.startsWith('o3')) {
    return [
      KNOWN_REASONING_LEVELS.low,
      KNOWN_REASONING_LEVELS.medium,
      KNOWN_REASONING_LEVELS.high,
    ];
  }

  // 6. Non-reasoning models: No reasoning controls
  if (id.includes('gpt-4') || id.includes('gpt-3') || id.includes('turbo')) {
    return [];
  }

  // Default fallback for general reasoning models
  return [
    KNOWN_REASONING_LEVELS.low,
    KNOWN_REASONING_LEVELS.medium,
    KNOWN_REASONING_LEVELS.high,
  ];
}

interface ModelPickerPopoverProps {
  isOpen: boolean;
  models: ModelItem[];
  currentModelId: string;
  thinkingLevel?: string;
  onClose: () => void;
  onSelectModel: (modelId: string) => void;
  onSelectThinkingLevel?: (level: string) => void;
}

/** Model names and effort share one popover, with a separate view for each. */
export const ModelPickerPopover: React.FC<ModelPickerPopoverProps> = ({ isOpen, models, currentModelId, thinkingLevel = 'medium', onClose, onSelectModel, onSelectThinkingLevel }) => {
  const [showModels, setShowModels] = useState(false);
  useEffect(() => { if (!isOpen) setShowModels(false); }, [isOpen]);
  if (!isOpen) return null;

  const currentModel = models.find((model) => model.id === currentModelId || currentModelId.includes(model.id));
  const levels = getModelReasoningLevels(currentModel, currentModelId);
  const activeIndex = levels.findIndex((level) => level.key.toLowerCase() === thinkingLevel.toLowerCase() || level.label.toLowerCase() === thinkingLevel.toLowerCase());
  const activeLevel = levels[activeIndex];
  const progress = levels.length > 1 && activeIndex >= 0 ? activeIndex / (levels.length - 1) * 100 : 0;

  /** Preserve the existing model-change contract for supported reasoning settings. */
  const handleModelChange = (modelId: string) => {
    const targetModel = models.find((model) => model.id === modelId);
    const targetLevels = getModelReasoningLevels(targetModel, modelId);
    if (targetLevels.length > 0 && onSelectThinkingLevel && !targetLevels.some((level) => level.key.toLowerCase() === thinkingLevel.toLowerCase())) {
      const nextLevel = targetModel?.defaultReasoning ? targetLevels.find((level) => level.key.toLowerCase() === targetModel.defaultReasoning?.toLowerCase()) : targetLevels[Math.floor(targetLevels.length / 2)];
      if (nextLevel) onSelectThinkingLevel(nextLevel.key);
    }
    onSelectModel(modelId);
    onClose();
  };

  return (
    <div className="composer-popover model-popover" role="region" aria-label={showModels ? 'Select model' : 'Reasoning effort'}>
      {showModels ? <>
        <div className="model-list-heading">
          <button type="button" className="icon-button" onClick={() => setShowModels(false)} aria-label="Back to reasoning effort" title="Back to effort"><CaretLeft size={15} /></button>
          <span>Select model</span>
        </div>
        <div className="model-list">
          {models.length === 0 && <p className="popover-empty">No models available yet.</p>}
          {models.map((model) => (
            <button type="button" key={model.id} className="model-option" aria-pressed={model.id === currentModel?.id} onClick={() => handleModelChange(model.id)}>
              <span>{model.name || model.id}</span>
              {model.id === currentModel?.id && <Check size={16} />}
            </button>
          ))}
        </div>
      </> : <div className="effort-panel">
        <div className="effort-heading">
          <label htmlFor="reasoning-effort">{levels.length ? activeLevel?.label || 'Select effort' : 'No reasoning setting'}</label>
          {currentModel?.defaultReasoning && onSelectThinkingLevel ? (
            <button type="button" className="icon-button" title="Reset effort" aria-label="Reset reasoning effort" onClick={() => onSelectThinkingLevel(currentModel.defaultReasoning!)}><ArrowCounterClockwise size={17} /></button>
          ) : null}
        </div>
        <button type="button" className="effort-model" onClick={() => setShowModels(true)} aria-label={`Change model: ${currentModel?.name || currentModelId}`}>
          <span>{currentModel?.name || currentModelId}</span><CaretRight size={13} />
        </button>
        {levels.length > 0 && (
          <div className="effort-slider" data-known={activeIndex >= 0} style={{ '--effort-progress': `${progress}%` } as React.CSSProperties}>
            <div className="effort-track" aria-hidden="true"><div className="effort-fill" /></div>
            <div className="effort-ticks" aria-hidden="true">
              {levels.map((level) => <span key={level.key} />)}
            </div>
            <input
              id="reasoning-effort"
              type="range"
              min={0}
              max={Math.max(0, levels.length - 1)}
              step={1}
              value={Math.max(0, activeIndex)}
              disabled={!onSelectThinkingLevel || levels.length < 2}
              aria-label="Reasoning effort"
              aria-valuetext={activeLevel?.label || 'Not reported'}
              onChange={(event) => onSelectThinkingLevel?.(levels[Number(event.target.value)].key)}
            />
          </div>
        )}
      </div>}
    </div>
  );
};

export default ModelPickerPopover;
