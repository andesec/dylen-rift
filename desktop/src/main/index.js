import { app, BrowserWindow, dialog, ipcMain, Menu, nativeTheme, powerMonitor, shell } from 'electron';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import * as fs from 'fs';
import { PythonBridge } from './pythonBridge';
import { TerminalState } from './terminalState';
const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
// Keep saved renderer preferences in their existing directory across the rebrand.
const userDataPath = resolve(app.getPath('appData'), 'Dylen Pen Tester');
fs.mkdirSync(userDataPath, { recursive: true });
app.setPath('userData', userDataPath);
// Ensure app identity is established before ready
app.name = 'Dylen Rift';
app.setName('Dylen Rift');
let mainWindow = null;
let pythonBridge = null;
const terminalState = new TerminalState();
const RENDERER_ENGINE_MESSAGES = new Set([
    'action', 'ready', 'get_catalogs', 'get_sessions', 'refresh_sessions', 'policy_edit', 'help', 'status',
    'workspace_files', 'workspace_read', 'workspace_save', 'script_question', 'workspace_run', 'policy_propose',
    'resume_session', 'new_session', 'set_thinking_level', 'set_model', 'set_permission', 'set_mode', 'set_experience',
    'pause', 'stop', 'resume_state', 'response', 'restart_engine', 'terminal_submit', 'terminal_input_request',
    'terminal_resize', 'terminal_control', 'rate_policy_review', 'rate_exception_review', 'terminal_shell_input',
]);
function trustedRenderer(event) {
    if (!mainWindow || mainWindow.isDestroyed() || event.sender !== mainWindow.webContents || event.senderFrame !== mainWindow.webContents.mainFrame)
        return false;
    try {
        const source = new URL(event.senderFrame.url);
        if (source.protocol === 'file:')
            return true;
        const dev = process.env.VITE_DEV_SERVER_URL;
        return !!dev && source.origin === new URL(dev).origin;
    }
    catch {
        return false;
    }
}
async function confirmTrustedDecision(request) {
    if (!mainWindow || mainWindow.isDestroyed())
        return request.cancel_key;
    if (!/^[a-f0-9]{32}$/.test(request.challenge_id) || !/^[a-f0-9]{64}$/.test(request.digest) || !Array.isArray(request.choices) || request.choices.length < 1 || request.choices.length > 3) {
        return request.cancel_key;
    }
    const choices = request.choices.filter((choice) => choice && typeof choice.key === 'string' && typeof choice.label === 'string');
    if (choices.length !== request.choices.length || !choices.some((choice) => choice.key === request.cancel_key))
        return request.cancel_key;
    const cancelId = choices.findIndex((choice) => choice.key === request.cancel_key);
    const result = await dialog.showMessageBox(mainWindow, {
        type: 'warning',
        title: request.title.slice(0, 120),
        message: request.message.slice(0, 500),
        detail: request.detail?.slice(0, 4000),
        buttons: choices.map((choice) => choice.label.slice(0, 120)),
        cancelId,
        defaultId: cancelId,
        noLink: true,
    });
    return choices[result.response]?.key ?? request.cancel_key;
}
function setupMenu() {
    const isMac = process.platform === 'darwin';
    const template = [
        ...(isMac
            ? [
                {
                    label: 'Dylen Rift',
                    submenu: [
                        { role: 'about', label: 'About Dylen Rift' },
                        { type: 'separator' },
                        { role: 'services' },
                        { type: 'separator' },
                        { role: 'hide', label: 'Hide Dylen Rift' },
                        { role: 'hideOthers' },
                        { role: 'unhide' },
                        { type: 'separator' },
                        { role: 'quit', label: 'Quit Dylen Rift' },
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
                { type: 'separator' },
                isMac ? { role: 'close' } : { role: 'quit' },
            ],
        },
        {
            label: 'Edit',
            submenu: [
                { role: 'undo' },
                { role: 'redo' },
                { type: 'separator' },
                { role: 'cut' },
                { role: 'copy' },
                { role: 'paste' },
                ...(isMac
                    ? [
                        { role: 'pasteAndMatchStyle' },
                        { role: 'delete' },
                        { role: 'selectAll' },
                    ]
                    : [
                        { role: 'delete' },
                        { type: 'separator' },
                        { role: 'selectAll' },
                    ]),
            ],
        },
        {
            label: 'View',
            submenu: [
                { role: 'reload' },
                { role: 'forceReload' },
                { role: 'toggleDevTools' },
                { type: 'separator' },
                { role: 'resetZoom' },
                { role: 'zoomIn' },
                { role: 'zoomOut' },
                { type: 'separator' },
                { role: 'togglefullscreen' },
            ],
        },
        {
            label: 'Window',
            submenu: [
                { role: 'minimize' },
                { role: 'zoom' },
                ...(isMac
                    ? [
                        { type: 'separator' },
                        { role: 'front' },
                        { type: 'separator' },
                        { role: 'window' },
                    ]
                    : [{ role: 'close' }]),
            ],
        },
        {
            role: 'help',
            submenu: [
                {
                    label: 'Dylen Rift Documentation',
                    click: async () => {
                        await shell.openExternal('https://github.com/andesec/dylen-rift');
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
    // Use the Rift icon for the native window and Dock.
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
        title: 'Dylen Rift',
        backgroundColor: '#0d1117',
        titleBarStyle: process.platform === 'darwin' ? 'hidden' : 'default',
        trafficLightPosition: process.platform === 'darwin' ? { x: 16, y: 16 } : undefined,
        resizable: true,
        movable: true,
        icon: iconPath,
        webPreferences: {
            preload: preloadPath,
            sandbox: true,
            nodeIntegration: false,
            contextIsolation: true,
        },
    });
    const devServer = process.env.VITE_DEV_SERVER_URL;
    let connectSource = "'self'";
    const scriptSources = ["'self'"];
    if (devServer) {
        const devUrl = new URL(devServer);
        const websocketUrl = `${devUrl.protocol === 'https:' ? 'wss:' : 'ws:'}//${devUrl.host}`;
        connectSource = `'self' ${websocketUrl}`;
        // Development only: Vite serves the refresh preamble and client bootstrap
        // as inline scripts plus modules from its exact origin. Production keeps
        // script-src 'self' with no inline script allowance.
        scriptSources.push("'unsafe-inline'", `${devUrl.protocol}//${devUrl.host}`);
    }
    const contentSecurityPolicy = [
        "default-src 'self'",
        `script-src ${scriptSources.join(' ')}`,
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        `connect-src ${connectSource}`,
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-src 'none'",
        "frame-ancestors 'none'",
    ].join('; ');
    mainWindow.webContents.session.webRequest.onHeadersReceived((details, callback) => {
        callback({ responseHeaders: { ...details.responseHeaders, 'Content-Security-Policy': [contentSecurityPolicy] } });
    });
    // Keep macOS native window controls, shadow, and frame theme synced with renderer
    ipcMain.removeAllListeners('set-theme-mode');
    ipcMain.on('set-theme-mode', (event, isDark) => {
        if (!trustedRenderer(event) || typeof isDark !== 'boolean')
            return;
        if (process.platform === 'darwin') {
            nativeTheme.themeSource = isDark ? 'dark' : 'light';
            if (mainWindow && !mainWindow.isDestroyed()) {
                mainWindow.setBackgroundColor(isDark ? '#0d1117' : '#ffffff');
            }
        }
    });
    if (devServer) {
        mainWindow.loadURL(devServer);
    }
    else {
        mainWindow.loadFile(resolve(__dirname, '../renderer/index.html'));
    }
    mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    mainWindow.webContents.on('will-navigate', (event, url) => {
        if (url !== mainWindow?.webContents.getURL())
            event.preventDefault();
    });
    pythonBridge = new PythonBridge(mainWindow, confirmTrustedDecision, (event) => terminalState.apply(event));
    pythonBridge.start();
    mainWindow.webContents.on('did-finish-load', () => {
        if (pythonBridge) {
            pythonBridge.replayCachedEvents();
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
    powerMonitor.on('suspend', () => pythonBridge?.send({ type: 'runtime_suspend' }));
    powerMonitor.on('resume', () => pythonBridge?.send({ type: 'runtime_resume' }));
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
ipcMain.on('send-to-engine', (event, payload) => {
    if (!trustedRenderer(event) || !payload || typeof payload !== 'object' || Array.isArray(payload))
        return;
    const type = payload.type;
    if (typeof type !== 'string' || !RENDERER_ENGINE_MESSAGES.has(type) || type === 'trusted_decision_result')
        return;
    if (Buffer.byteLength(JSON.stringify(payload), 'utf8') > 65536)
        return;
    if (type === 'terminal_resize') {
        const data = payload;
        if (typeof data.job_id === 'string' && typeof data.generation === 'string' && typeof data.rows === 'number' && typeof data.cols === 'number') {
            terminalState.resize(data.job_id, data.generation, data.rows, data.cols);
        }
    }
    pythonBridge?.send(payload);
});
app.on('before-quit', () => terminalState.dispose());
