import { app, BrowserWindow, ipcMain } from 'electron';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import * as fs from 'fs';
import { PythonBridge } from './pythonBridge';
var __filename = fileURLToPath(import.meta.url);
var __dirname = dirname(__filename);
app.setName('Dylen Pentesting Tool');
var mainWindow = null;
var pythonBridge = null;
function createWindow() {
    var cjsPreload = resolve(__dirname, '../preload/index.cjs');
    var jsPreload = resolve(__dirname, '../preload/index.js');
    var preloadPath = fs.existsSync(cjsPreload) ? cjsPreload : jsPreload;
    mainWindow = new BrowserWindow({
        width: 1400,
        height: 900,
        minWidth: 900,
        minHeight: 600,
        title: 'Dylen Pentesting Tool',
        backgroundColor: '#0d1117',
        titleBarStyle: process.platform === 'darwin' ? 'hiddenInset' : 'default',
        trafficLightPosition: { x: 18, y: 16 },
        resizable: true,
        movable: true,
        webPreferences: {
            preload: preloadPath,
            sandbox: false,
            nodeIntegration: false,
            contextIsolation: true,
        },
    });
    if (process.env.VITE_DEV_SERVER_URL) {
        mainWindow.loadURL(process.env.VITE_DEV_SERVER_URL);
    }
    else {
        mainWindow.loadFile(resolve(__dirname, '../renderer/index.html'));
    }
    pythonBridge = new PythonBridge(mainWindow);
    pythonBridge.start();
    mainWindow.webContents.on('did-finish-load', function () {
        if (pythonBridge) {
            pythonBridge.replayCachedEvents();
            pythonBridge.send({ type: 'get_catalogs' });
        }
    });
    mainWindow.on('closed', function () {
        mainWindow = null;
        if (pythonBridge) {
            pythonBridge.kill();
            pythonBridge = null;
        }
    });
}
app.whenReady().then(function () {
    createWindow();
    app.on('activate', function () {
        if (BrowserWindow.getAllWindows().length === 0) {
            createWindow();
        }
    });
});
app.on('window-all-closed', function () {
    if (pythonBridge) {
        pythonBridge.kill();
    }
    if (process.platform !== 'darwin') {
        app.quit();
    }
});
ipcMain.on('send-to-engine', function (_event, payload) {
    if (pythonBridge) {
        pythonBridge.send(payload);
    }
});
