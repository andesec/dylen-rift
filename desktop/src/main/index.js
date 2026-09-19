var __awaiter = (this && this.__awaiter) || function (thisArg, _arguments, P, generator) {
    function adopt(value) { return value instanceof P ? value : new P(function (resolve) { resolve(value); }); }
    return new (P || (P = Promise))(function (resolve, reject) {
        function fulfilled(value) { try { step(generator.next(value)); } catch (e) { reject(e); } }
        function rejected(value) { try { step(generator["throw"](value)); } catch (e) { reject(e); } }
        function step(result) { result.done ? resolve(result.value) : adopt(result.value).then(fulfilled, rejected); }
        step((generator = generator.apply(thisArg, _arguments || [])).next());
    });
};
var __generator = (this && this.__generator) || function (thisArg, body) {
    var _ = { label: 0, sent: function() { if (t[0] & 1) throw t[1]; return t[1]; }, trys: [], ops: [] }, f, y, t, g = Object.create((typeof Iterator === "function" ? Iterator : Object).prototype);
    return g.next = verb(0), g["throw"] = verb(1), g["return"] = verb(2), typeof Symbol === "function" && (g[Symbol.iterator] = function() { return this; }), g;
    function verb(n) { return function (v) { return step([n, v]); }; }
    function step(op) {
        if (f) throw new TypeError("Generator is already executing.");
        while (g && (g = 0, op[0] && (_ = 0)), _) try {
            if (f = 1, y && (t = op[0] & 2 ? y["return"] : op[0] ? y["throw"] || ((t = y["return"]) && t.call(y), 0) : y.next) && !(t = t.call(y, op[1])).done) return t;
            if (y = 0, t) op = [op[0] & 2, t.value];
            switch (op[0]) {
                case 0: case 1: t = op; break;
                case 4: _.label++; return { value: op[1], done: false };
                case 5: _.label++; y = op[1]; op = [0]; continue;
                case 7: op = _.ops.pop(); _.trys.pop(); continue;
                default:
                    if (!(t = _.trys, t = t.length > 0 && t[t.length - 1]) && (op[0] === 6 || op[0] === 2)) { _ = 0; continue; }
                    if (op[0] === 3 && (!t || (op[1] > t[0] && op[1] < t[3]))) { _.label = op[1]; break; }
                    if (op[0] === 6 && _.label < t[1]) { _.label = t[1]; t = op; break; }
                    if (t && _.label < t[2]) { _.label = t[2]; _.ops.push(op); break; }
                    if (t[2]) _.ops.pop();
                    _.trys.pop(); continue;
            }
            op = body.call(thisArg, _);
        } catch (e) { op = [6, e]; y = 0; } finally { f = t = 0; }
        if (op[0] & 5) throw op[1]; return { value: op[0] ? op[1] : void 0, done: true };
    }
};
var __spreadArray = (this && this.__spreadArray) || function (to, from, pack) {
    if (pack || arguments.length === 2) for (var i = 0, l = from.length, ar; i < l; i++) {
        if (ar || !(i in from)) {
            if (!ar) ar = Array.prototype.slice.call(from, 0, i);
            ar[i] = from[i];
        }
    }
    return to.concat(ar || Array.prototype.slice.call(from));
};
import { app, BrowserWindow, ipcMain, Menu, nativeTheme, shell } from 'electron';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import * as fs from 'fs';
import { PythonBridge } from './pythonBridge';
var __filename = fileURLToPath(import.meta.url);
var __dirname = dirname(__filename);
// Ensure app identity is established before ready
app.name = 'Dylen Pen Tester';
app.setName('Dylen Pen Tester');
var mainWindow = null;
var pythonBridge = null;
function setupMenu() {
    var _this = this;
    var isMac = process.platform === 'darwin';
    var template = __spreadArray(__spreadArray([], (isMac
        ? [
            {
                label: 'Dylen Pen Tester',
                submenu: [
                    { role: 'about', label: 'About Dylen Pen Tester' },
                    { type: 'separator' },
                    { role: 'services' },
                    { type: 'separator' },
                    { role: 'hide', label: 'Hide Dylen Pen Tester' },
                    { role: 'hideOthers' },
                    { role: 'unhide' },
                    { type: 'separator' },
                    { role: 'quit', label: 'Quit Dylen Pen Tester' },
                ],
            },
        ]
        : []), true), [
        {
            label: 'File',
            submenu: [
                {
                    label: 'New Engagement',
                    accelerator: 'CmdOrCtrl+N',
                    click: function () {
                        mainWindow === null || mainWindow === void 0 ? void 0 : mainWindow.webContents.send('menu-action', 'new_session');
                    },
                },
                { type: 'separator' },
                isMac ? { role: 'close' } : { role: 'quit' },
            ],
        },
        {
            label: 'Edit',
            submenu: __spreadArray([
                { role: 'undo' },
                { role: 'redo' },
                { type: 'separator' },
                { role: 'cut' },
                { role: 'copy' },
                { role: 'paste' }
            ], (isMac
                ? [
                    { role: 'pasteAndMatchStyle' },
                    { role: 'delete' },
                    { role: 'selectAll' },
                ]
                : [
                    { role: 'delete' },
                    { type: 'separator' },
                    { role: 'selectAll' },
                ]), true),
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
            submenu: __spreadArray([
                { role: 'minimize' },
                { role: 'zoom' }
            ], (isMac
                ? [
                    { type: 'separator' },
                    { role: 'front' },
                    { type: 'separator' },
                    { role: 'window' },
                ]
                : [{ role: 'close' }]), true),
        },
        {
            role: 'help',
            submenu: [
                {
                    label: 'Dylen Pen Tester Documentation',
                    click: function () { return __awaiter(_this, void 0, void 0, function () {
                        return __generator(this, function (_a) {
                            switch (_a.label) {
                                case 0: return [4 /*yield*/, shell.openExternal('https://github.com/andesec/dylen-pt')];
                                case 1:
                                    _a.sent();
                                    return [2 /*return*/];
                            }
                        });
                    }); },
                },
            ],
        },
    ], false);
    var menu = Menu.buildFromTemplate(template);
    Menu.setApplicationMenu(menu);
}
function createWindow() {
    var cjsPreload = resolve(__dirname, '../preload/index.cjs');
    var jsPreload = resolve(__dirname, '../preload/index.js');
    var preloadPath = fs.existsSync(cjsPreload) ? cjsPreload : jsPreload;
    // Resolve logo icon for window and dock (standard macOS padded ocean-dark icon)
    var iconPath = resolve(__dirname, '../../build/icon.png');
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
    ipcMain.on('set-theme-mode', function (_event, isDark) {
        if (process.platform === 'darwin') {
            nativeTheme.themeSource = isDark ? 'dark' : 'light';
            if (mainWindow && !mainWindow.isDestroyed()) {
                mainWindow.setBackgroundColor(isDark ? '#0d1117' : '#ffffff');
            }
        }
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
