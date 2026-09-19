import { app, BrowserWindow, ipcMain } from 'electron';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import * as fs from 'fs';
import { PythonBridge } from './pythonBridge';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

app.setName('Dylen Pentesting Tool');

let mainWindow: BrowserWindow | null = null;
let pythonBridge: PythonBridge | null = null;

function createWindow() {
  const cjsPreload = resolve(__dirname, '../preload/index.cjs');
  const jsPreload = resolve(__dirname, '../preload/index.js');
  const preloadPath = fs.existsSync(cjsPreload) ? cjsPreload : jsPreload;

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
  } else {
    mainWindow.loadFile(resolve(__dirname, '../renderer/index.html'));
  }

  pythonBridge = new PythonBridge(mainWindow);
  pythonBridge.start();

  mainWindow.webContents.on('did-finish-load', () => {
    if (pythonBridge) {
      pythonBridge.replayCachedEvents();
      pythonBridge.send({ type: 'get_catalogs' });
    }
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
    if (pythonBridge) {
      pythonBridge.kill();
      pythonBridge = null;
    }
  });
}

app.whenReady().then(() => {
  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on('window-all-closed', () => {
  if (pythonBridge) {
    pythonBridge.kill();
  }
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

ipcMain.on('send-to-engine', (_event, payload) => {
  if (pythonBridge) {
    pythonBridge.send(payload);
  }
});
