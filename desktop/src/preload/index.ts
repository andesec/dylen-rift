import { contextBridge, ipcRenderer } from 'electron';

export interface DylenAPI {
  sendToEngine: (payload: Record<string, unknown>) => void;
  onEngineEvent: (callback: (event: { event: string; data: Record<string, unknown> }) => void) => () => void;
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
