var __assign = (this && this.__assign) || function () {
    __assign = Object.assign || function(t) {
        for (var s, i = 1, n = arguments.length; i < n; i++) {
            s = arguments[i];
            for (var p in s) if (Object.prototype.hasOwnProperty.call(s, p))
                t[p] = s[p];
        }
        return t;
    };
    return __assign.apply(this, arguments);
};
import { spawn } from 'child_process';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import * as readline from 'readline';
var __filename = fileURLToPath(import.meta.url);
var __dirname = dirname(__filename);
var PythonBridge = /** @class */ (function () {
    function PythonBridge(window) {
        this.process = null;
        this.window = null;
        this.isAlive = false;
        this.cachedEvents = {};
        this.window = window;
    }
    PythonBridge.prototype.replayCachedEvents = function () {
        if (this.window && !this.window.isDestroyed()) {
            for (var _i = 0, _a = Object.values(this.cachedEvents); _i < _a.length; _i++) {
                var event_1 = _a[_i];
                this.window.webContents.send('engine-event', event_1);
            }
        }
    };
    PythonBridge.prototype.start = function () {
        var _this = this;
        var rootDir = resolve(__dirname, '../../..');
        // Attempt python binary in uv virtualenv or default python
        var venvPython = resolve(rootDir, '.venv/bin/python');
        var pythonCmd = process.platform === 'win32'
            ? resolve(rootDir, '.venv/Scripts/python.exe')
            : venvPython;
        console.log("[PythonBridge] Launching Python engine from ".concat(rootDir, "..."));
        this.process = spawn(pythonCmd, ['-m', 'app', '--desktop'], {
            cwd: rootDir,
            env: __assign(__assign({}, process.env), { PYTHONUNBUFFERED: '1', DYLEN_DESKTOP: '1' }),
            stdio: ['pipe', 'pipe', 'pipe'],
        });
        this.isAlive = true;
        var lastStderr = '';
        if (this.process.stdout) {
            var rl = readline.createInterface({ input: this.process.stdout });
            rl.on('line', function (line) {
                try {
                    var parsed = JSON.parse(line.trim());
                    if (parsed.event === 'models_catalog' || parsed.event === 'sessions_catalog') {
                        _this.cachedEvents[parsed.event] = parsed;
                    }
                    if (_this.window && !_this.window.isDestroyed()) {
                        _this.window.webContents.send('engine-event', parsed);
                    }
                }
                catch (_a) {
                    var trimmed = line.trim();
                    console.log("[Python Engine stdout] ".concat(trimmed));
                    if (trimmed && (trimmed.toLowerCase().includes('cannot reach postgresql') || trimmed.toLowerCase().includes('error'))) {
                        if (_this.window && !_this.window.isDestroyed()) {
                            _this.window.webContents.send('engine-event', {
                                event: 'error',
                                data: { message: trimmed },
                            });
                        }
                    }
                }
            });
        }
        if (this.process.stderr) {
            this.process.stderr.on('data', function (data) {
                var text = data.toString();
                lastStderr = (lastStderr + text).slice(-4000);
                console.error("[Python Engine stderr] ".concat(text));
            });
        }
        this.process.on('close', function (code) {
            console.log("[PythonBridge] Process exited with code ".concat(code));
            _this.isAlive = false;
            if (_this.window && !_this.window.isDestroyed()) {
                _this.window.webContents.send('engine-event', {
                    event: 'engine_exit',
                    data: { code: code, error: lastStderr.trim() },
                });
            }
        });
    };
    PythonBridge.prototype.send = function (payload) {
        if (this.process && this.process.stdin && this.isAlive) {
            var line = JSON.stringify(payload) + '\n';
            this.process.stdin.write(line);
        }
    };
    PythonBridge.prototype.kill = function () {
        if (this.process) {
            this.process.kill();
            this.process = null;
            this.isAlive = false;
        }
    };
    return PythonBridge;
}());
export { PythonBridge };
