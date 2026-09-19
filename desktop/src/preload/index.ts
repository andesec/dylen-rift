import { contextBridge, ipcRenderer } from 'electron';

export interface DylenAPI {
  sendToEngine: (payload: Record<string, unknown>) => void;
  onEngineEvent: (callback: (event: { event: string; data: Record<string, unknown> }) => void) => () => void;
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
};

contextBridge.exposeInMainWorld('dylen', api);
