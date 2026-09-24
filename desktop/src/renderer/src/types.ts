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
  kind?: 'message' | 'plan' | 'step_result';
  title?: string;
  ordinal?: number;
  actionId?: number;
  status?: string;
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
  secret?: boolean;
}

export interface PendingChoice {
  id: string;
  question: string;
  options: ChoiceOption[];
  default?: string;
}

export interface WorkspaceFileSelection {
  name: string;
  content: string;
  image_data_url?: string;
}

export interface StatusState {
  model?: string;
  thinking_level?: string;
  phase?: string;
  permissions?: string;
  coverage?: string;
  usage?: string;
  experience?: 'professional' | 'learning';
  policy_version?: string;
  now?: {
    objective?: string;
    hypothesis?: string;
    expected_signal?: string;
    current_action?: string;
    last_evidence?: string;
    next_proposed_step?: string;
    next_checkpoint?: string;
    scope?: string;
    status?: string;
    evidence_refs?: number[];
    unresolved_questions?: string[];
  };
  coverage_matrix?: Array<{ ref: string; title: string; category: string; status: string; notes: string; evidence_id: number | null }>;
}
