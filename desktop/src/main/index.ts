import { app, BrowserWindow, ipcMain, Menu, nativeTheme, shell } from 'electron';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import * as fs from 'fs';
import { PythonBridge } from './pythonBridge';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

// Ensure app identity is established before ready
app.name = 'Dylen Pen Tester';
app.setName('Dylen Pen Tester');

let mainWindow: BrowserWindow | null = null;
let pythonBridge: PythonBridge | null = null;

function setupMenu() {
  const isMac = process.platform === 'darwin';

  const template: Electron.MenuItemConstructorOptions[] = [
    ...(isMac
      ? [
          {
            label: 'Dylen Pen Tester',
            submenu: [
              { role: 'about' as const, label: 'About Dylen Pen Tester' },
              { type: 'separator' as const },
              { role: 'services' as const },
              { type: 'separator' as const },
              { role: 'hide' as const, label: 'Hide Dylen Pen Tester' },
              { role: 'hideOthers' as const },
              { role: 'unhide' as const },
              { type: 'separator' as const },
              { role: 'quit' as const, label: 'Quit Dylen Pen Tester' },
            ],
          },
        ]
      : []),
    {
      label: 'File',
      submenu: [
        {
          label: 'New Engagement',
          accelerator: 'CmdOrCtrl+N',
          click: () => {
            mainWindow?.webContents.send('menu-action', 'new_session');
          },
        },
        { type: 'separator' as const },
        isMac ? { role: 'close' as const } : { role: 'quit' as const },
      ],
    },
    {
      label: 'Edit',
      submenu: [
        { role: 'undo' as const },
        { role: 'redo' as const },
        { type: 'separator' as const },
        { role: 'cut' as const },
        { role: 'copy' as const },
        { role: 'paste' as const },
        ...(isMac
          ? [
              { role: 'pasteAndMatchStyle' as const },
              { role: 'delete' as const },
              { role: 'selectAll' as const },
            ]
          : [
              { role: 'delete' as const },
              { type: 'separator' as const },
              { role: 'selectAll' as const },
            ]),
      ],
    },
    {
      label: 'View',
      submenu: [
        { role: 'reload' as const },
        { role: 'forceReload' as const },
        { role: 'toggleDevTools' as const },
        { type: 'separator' as const },
        { role: 'resetZoom' as const },
        { role: 'zoomIn' as const },
        { role: 'zoomOut' as const },
        { type: 'separator' as const },
        { role: 'togglefullscreen' as const },
      ],
    },
    {
      label: 'Window',
      submenu: [
        { role: 'minimize' as const },
        { role: 'zoom' as const },
        ...(isMac
          ? [
              { type: 'separator' as const },
              { role: 'front' as const },
              { type: 'separator' as const },
              { role: 'window' as const },
            ]
          : [{ role: 'close' as const }]),
      ],
    },
    {
      role: 'help' as const,
      submenu: [
        {
          label: 'Dylen Pen Tester Documentation',
          click: async () => {
            await shell.openExternal('https://github.com/andesec/dylen-pt');
          },
        },
      ],
    },
  ];

  const menu = Menu.buildFromTemplate(template);
  Menu.setApplicationMenu(menu);
}

function createWindow() {
  const cjsPreload = resolve(__dirname, '../preload/index.cjs');
  const jsPreload = resolve(__dirname, '../preload/index.js');
  const preloadPath = fs.existsSync(cjsPreload) ? cjsPreload : jsPreload;

  // Resolve logo icon for window and dock (standard macOS padded ocean-dark icon)
  const iconPath = resolve(__dirname, '../../build/icon.png');

  if (process.platform === 'darwin' && app.dock) {
    app.dock.setIcon(iconPath);
  }

  setupMenu();

  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 900,
    minHeight: 600,
    title: 'Dylen Pen Tester',
    backgroundColor: '#0d1117',
    titleBarStyle: process.platform === 'darwin' ? 'hidden' : 'default',
    trafficLightPosition: process.platform === 'darwin' ? { x: 16, y: 16 } : undefined,
    resizable: true,
    movable: true,
    icon: iconPath,
    webPreferences: {
      preload: preloadPath,
      sandbox: false,
      nodeIntegration: false,
      contextIsolation: true,
    },
  });

  // Keep macOS native window controls, shadow, and frame theme synced with renderer
  ipcMain.on('set-theme-mode', (_event, isDark: boolean) => {
    if (process.platform === 'darwin') {
      nativeTheme.themeSource = isDark ? 'dark' : 'light';
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.setBackgroundColor(isDark ? '#0d1117' : '#ffffff');
      }
    }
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
