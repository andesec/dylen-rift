import React from 'react';
import { Check, ChevronRight, RotateCw } from 'lucide-react';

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

  // 4. GLM / Kimi: 2-state toggle (off, on)
  if (family === 'glm' || id.includes('glm') || family === 'kimi' || id.includes('kimi')) {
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

export const ModelPickerPopover: React.FC<ModelPickerPopoverProps> = ({
  isOpen,
  models,
  currentModelId,
  thinkingLevel = 'medium',
  onClose,
  onSelectModel,
  onSelectThinkingLevel,
}) => {
  if (!isOpen) return null;

  const currentModel = models.find(
    (m) => m.id === currentModelId || currentModelId.includes(m.id)
  );

  const availableLevels = getModelReasoningLevels(currentModel, currentModelId);

  // Find index of current thinking level in available levels
  const matchedIndex = availableLevels.findIndex(
    (l) =>
      l.key.toLowerCase() === thinkingLevel.toLowerCase() ||
      l.label.toLowerCase() === thinkingLevel.toLowerCase()
  );

  const currentLevelIndex = matchedIndex >= 0 ? matchedIndex : Math.max(0, availableLevels.length - 1);
  const activeLevel = availableLevels[currentLevelIndex] || null;

  const totalSteps = availableLevels.length - 1;
  const progressPercent = totalSteps > 0 ? (currentLevelIndex / totalSteps) * 100 : 100;

  const handleSliderClick = (index: number) => {
    const level = availableLevels[index];
    if (level && onSelectThinkingLevel) {
      onSelectThinkingLevel(level.key);
    }
  };

  const handleModelChange = (newModelId: string) => {
    const targetModel = models.find((m) => m.id === newModelId);
    const targetLevels = getModelReasoningLevels(targetModel, newModelId);

    // If new model doesn't support current thinking level, pick default or closest valid
    if (targetLevels.length > 0 && onSelectThinkingLevel) {
      const alreadySupported = targetLevels.some(
        (l) => l.key.toLowerCase() === thinkingLevel.toLowerCase()
      );
      if (!alreadySupported) {
        const fallback = targetModel?.defaultReasoning
          ? targetLevels.find((l) => l.key.toLowerCase() === targetModel.defaultReasoning?.toLowerCase())
          : targetLevels[Math.floor(targetLevels.length / 2)] || targetLevels[0];
        if (fallback) {
          onSelectThinkingLevel(fallback.key);
        }
      }
    }

    onSelectModel(newModelId);
    onClose();
  };

  return (
    <div
      className="absolute bottom-full mb-2 right-0 w-80 rounded-2xl border shadow-2xl overflow-hidden z-50 p-3 space-y-3 animate-in fade-in zoom-in-95 duration-100"
      style={{
        backgroundColor: 'rgb(var(--bg-secondary))',
        borderColor: 'rgb(var(--border-default))',
      }}
    >
      {/* Reasoning Section (Only rendered if model supports reasoning levels) */}
      {availableLevels.length > 0 ? (
        <div className="space-y-2">
          <div className="flex items-center justify-between px-1">
            <div className="flex items-center space-x-1 cursor-pointer group">
              <span className="font-semibold text-xs text-blue-500 hover:underline">
                {activeLevel?.label}
              </span>
              <ChevronRight className="w-3 h-3 text-blue-500 opacity-80" />
            </div>
            {currentModel?.defaultReasoning && (
              <button
                type="button"
                onClick={() =>
                  onSelectThinkingLevel && onSelectThinkingLevel(currentModel.defaultReasoning!)
                }
                title="Reset to default effort"
                className="p-1 rounded-md hover:bg-white/10 text-gray-400 hover:text-gray-200 transition-colors cursor-pointer"
              >
                <RotateCw className="w-3 h-3" />
              </button>
            )}
          </div>

          <div className="text-[11px] font-mono text-gray-500 px-1 truncate -mt-1">
            {currentModel?.name || currentModelId}
          </div>

          {/* Dynamic Slider track with exact number of stops for this model */}
          <div className="px-1 py-1">
            <div className="relative h-6 flex items-center select-none">
              {/* Track background */}
              <div className="w-full h-3.5 rounded-full bg-gray-200 dark:bg-gray-700/80 overflow-hidden relative cursor-pointer flex items-center">
                {/* Blue active fill */}
                <div
                  className="h-full bg-blue-500 rounded-full transition-all duration-150"
                  style={{
                    width: `${progressPercent}%`,
                  }}
                />
              </div>

              {/* Exact dots for available levels */}
              <div className="absolute inset-0 flex items-center justify-between px-2 pointer-events-none">
                {availableLevels.map((lvl, i) => (
                  <div
                    key={lvl.key}
                    className={`w-1.5 h-1.5 rounded-full transition-colors ${
                      i <= currentLevelIndex ? 'bg-white shadow-sm' : 'bg-gray-400 dark:bg-gray-500'
                    }`}
                  />
                ))}
              </div>

              {/* Circular Thumb Knob */}
              <div
                className="absolute top-1/2 -translate-y-1/2 w-5 h-5 rounded-full bg-white shadow-md border border-gray-300 pointer-events-none transition-all duration-150"
                style={{
                  left: `calc(${progressPercent}% - ${
                    currentLevelIndex === 0 ? 0 : currentLevelIndex === totalSteps ? 20 : 10
                  }px)`,
                }}
              />

              {/* Invisible click targets across exactly availableLevels.length stops */}
              <div
                className="absolute inset-0 grid cursor-pointer"
                style={{
                  gridTemplateColumns: `repeat(${availableLevels.length}, minmax(0, 1fr))`,
                }}
              >
                {availableLevels.map((lvl, i) => (
                  <div
                    key={lvl.key}
                    onClick={() => handleSliderClick(i)}
                    title={`Reasoning Effort: ${lvl.label}`}
                    className="h-full w-full"
                  />
                ))}
              </div>
            </div>
          </div>
        </div>
      ) : (
        <div className="px-1 py-2 text-[11px] text-gray-500 dark:text-gray-400 italic">
          Reasoning effort is not configurable for this model.
        </div>
      )}

      {/* Model Selection List */}
      <div
        className="pt-2 border-t space-y-1 max-h-48 overflow-y-auto"
        style={{ borderColor: 'rgb(var(--border-default))' }}
      >
        <div className="text-[10px] font-mono uppercase tracking-wider text-gray-400 px-1 mb-1">
          Select Model
        </div>
        {models.map((m) => {
          const isSelected = m.id === currentModelId || currentModelId.includes(m.id);
          const modelLevels = getModelReasoningLevels(m, m.id);

          return (
            <button
              key={m.id}
              type="button"
              onClick={() => handleModelChange(m.id)}
              className={`w-full text-left px-2.5 py-2 rounded-xl text-xs flex items-center justify-between transition-all cursor-pointer ${
                isSelected
                  ? 'bg-blue-500/10 text-blue-500 font-semibold'
                  : 'hover:bg-white/5 text-gray-700 dark:text-gray-300'
              }`}
            >
              <div className="truncate flex-1 pr-2">
                <div className="truncate font-medium flex items-center space-x-1.5">
                  <span>{m.name || m.id}</span>
                  {modelLevels.length > 0 && (
                    <span className="text-[9px] font-mono px-1.5 py-0.2 rounded bg-black/10 dark:bg-white/10 text-gray-400 font-normal">
                      {modelLevels.length} tiers
                    </span>
                  )}
                </div>
                {m.description && (
                  <div className="text-[10px] opacity-60 truncate text-gray-400">
                    {m.description}
                  </div>
                )}
              </div>
              {isSelected && <Check className="w-4 h-4 text-blue-500 flex-shrink-0" />}
            </button>
          );
        })}
      </div>
    </div>
  );
};
export default ModelPickerPopover;
