import { contextBridge, ipcRenderer } from 'electron';
var api = {
    sendToEngine: function (payload) {
        ipcRenderer.send('send-to-engine', payload);
    },
    onEngineEvent: function (callback) {
        var handler = function (_e, value) { return callback(value); };
        ipcRenderer.on('engine-event', handler);
        return function () {
            ipcRenderer.removeListener('engine-event', handler);
        };
    },
    onMenuAction: function (callback) {
        var handler = function (_e, action) { return callback(action); };
        ipcRenderer.on('menu-action', handler);
        return function () {
            ipcRenderer.removeListener('menu-action', handler);
        };
    },
    setThemeMode: function (isDark) {
        ipcRenderer.send('set-theme-mode', isDark);
    },
};
contextBridge.exposeInMainWorld('dylen', api);
