import { contextBridge, ipcRenderer } from 'electron';
const api = {
    sendToEngine: (payload) => {
        ipcRenderer.send('send-to-engine', payload);
    },
    onEngineEvent: (callback) => {
        const handler = (_e, value) => callback(value);
        ipcRenderer.on('engine-event', handler);
        return () => {
            ipcRenderer.removeListener('engine-event', handler);
        };
    },
    onMenuAction: (callback) => {
        const handler = (_e, action) => callback(action);
        ipcRenderer.on('menu-action', handler);
        return () => {
            ipcRenderer.removeListener('menu-action', handler);
        };
    },
    setThemeMode: (isDark) => {
        ipcRenderer.send('set-theme-mode', isDark);
    },
};
contextBridge.exposeInMainWorld('dylen', api);
