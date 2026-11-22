import { contextBridge, ipcRenderer } from 'electron';

export type RendererEngineMessageType =
  | 'action' | 'ready' | 'get_catalogs' | 'get_sessions' | 'refresh_sessions' | 'policy_edit' | 'help' | 'status'
  | 'workspace_files' | 'workspace_read' | 'workspace_save' | 'script_question' | 'workspace_run' | 'policy_propose'
  | 'resume_session' | 'new_session' | 'set_thinking_level' | 'set_model' | 'set_permission' | 'set_mode' | 'set_experience'
  | 'pause' | 'stop' | 'resume_state' | 'response' | 'restart_engine' | 'terminal_submit' | 'terminal_input_request'
  | 'terminal_resize' | 'terminal_control' | 'rate_policy_review' | 'rate_exception_review' | 'terminal_shell_input';

export interface RendererEngineMessage extends Record<string, unknown> {
  type: RendererEngineMessageType;
}

export interface EngineEventEnvelope {
  event: string;
  data: Record<string, unknown>;
}

export interface DylenAPI {
  sendToEngine: (payload: RendererEngineMessage) => void;
  onEngineEvent: (callback: (event: EngineEventEnvelope) => void) => () => void;
  onMenuAction?: (callback: (action: string) => void) => () => void;
  setThemeMode?: (isDark: boolean) => void;
}

const api: DylenAPI = {
  sendToEngine: (payload) => {
    ipcRenderer.send('send-to-engine', payload);
  },
  onEngineEvent: (callback) => {
    const handler = (_e: Electron.IpcRendererEvent, value: { event: string; data: Record<string, unknown> }) => callback(value);
    ipcRenderer.on('engine-event', handler);
    return () => {
      ipcRenderer.removeListener('engine-event', handler);
    };
  },
  onMenuAction: (callback) => {
    const handler = (_e: Electron.IpcRendererEvent, action: string) => callback(action);
    ipcRenderer.on('menu-action', handler);
    return () => {
      ipcRenderer.removeListener('menu-action', handler);
    };
  },
  setThemeMode: (isDark: boolean) => {
    ipcRenderer.send('set-theme-mode', isDark);
  },
};

contextBridge.exposeInMainWorld('dylen', api);
