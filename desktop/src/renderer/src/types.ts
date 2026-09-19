export interface EngineEvent {
  event: string;
  data: Record<string, any>;
}

export interface MessageItem {
  id: string;
  sender: 'user' | 'agent' | 'system' | 'coach';
  text: string;
  isMarkdown?: boolean;
  thinking?: string;
  timestamp: string;
}

export interface ChoiceOption {
  key: string;
  label: string;
}

export interface PendingPrompt {
  id: string;
  prompt: string;
  default?: string;
  placeholder?: string;
}

export interface PendingChoice {
  id: string;
  question: string;
  options: ChoiceOption[];
  default?: string;
}

export interface PlanStep {
  index: number;
  title: string;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'skipped';
  command?: string;
}

export interface PlanData {
  id: string;
  title: string;
  markdown?: string;
  phase?: string;
  total_steps?: number;
  steps?: PlanStep[];
}

export interface StatusState {
  model?: string;
  thinking_level?: string;
  phase?: string;
  permissions?: string;
  coverage?: string;
  usage?: string;
}
