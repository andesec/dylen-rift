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
};
contextBridge.exposeInMainWorld('dylen', api);
