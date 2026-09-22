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
  kind?: 'message' | 'plan';
  title?: string;
  collapsed?: boolean;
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

export interface StatusState {
  model?: string;
  thinking_level?: string;
  phase?: string;
  permissions?: string;
  coverage?: string;
  usage?: string;
}
