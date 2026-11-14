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
        this.generation = 0;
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
        var generation = ++this.generation;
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
        var databaseUnavailable = false;
        if (this.process.stdout) {
            var rl = readline.createInterface({ input: this.process.stdout });
            rl.on('line', function (line) {
                try {
                    var parsed = JSON.parse(line.trim());
                    if (parsed.event === 'error' && parsed.data && parsed.data.code === 'DB_UNAVAILABLE') {
                        databaseUnavailable = true;
                        return;
                    }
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
                }
            });
        }
        if (this.process.stderr) {
            this.process.stderr.on('data', function (data) {
                var text = data.toString();
                console.error("[Python Engine stderr] ".concat(text));
            });
        }
        this.process.on('error', function (error) {
            console.error('[PythonBridge] Could not start the engine:', error);
        });
        if (this.process.stdin) {
            this.process.stdin.on('error', function (error) {
                console.error('[PythonBridge] Could not write to the engine:', error);
            });
        }
        this.process.on('close', function (code) {
            console.log("[PythonBridge] Process exited with code ".concat(code));
            _this.isAlive = false;
            var exitEvent = {
                event: 'engine_exit',
                data: { code: code, generation: generation, reason: databaseUnavailable ? 'DB_UNAVAILABLE' : undefined },
            };
            _this.cachedEvents.engine_exit = exitEvent;
            if (_this.window && !_this.window.isDestroyed()) {
                _this.window.webContents.send('engine-event', exitEvent);
            }
        });
    };
    PythonBridge.prototype.send = function (payload) {
        if (payload.type === 'restart_engine') {
            if (!this.isAlive) {
                delete this.cachedEvents.engine_exit;
                this.start();
                this.send({ type: 'ready', instance_id: payload.instance_id });
            }
            return;
        }
        if (payload.type === 'ready' && this.cachedEvents.engine_exit && this.window && !this.window.isDestroyed()) {
            this.window.webContents.send('engine-event', this.cachedEvents.engine_exit);
        }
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
