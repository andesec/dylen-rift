import { spawn } from 'child_process';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import { app } from 'electron';
import * as readline from 'readline';
const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
export class PythonBridge {
    constructor(window, onTrustedDecision, onEngineEvent) {
        this.process = null;
        this.window = null;
        this.isAlive = false;
        this.generation = 0;
        this.cachedEvents = {};
        this.eventQueue = Promise.resolve();
        this.decisionQueue = Promise.resolve();
        this.window = window;
        this.onTrustedDecision = onTrustedDecision;
        this.onEngineEvent = onEngineEvent;
    }
    replayCachedEvents() {
        if (this.window && !this.window.isDestroyed()) {
            for (const event of Object.values(this.cachedEvents)) {
                this.window.webContents.send('engine-event', event);
            }
        }
    }
    start() {
        const rootDir = app.isPackaged ? resolve(process.resourcesPath, 'backend') : resolve(__dirname, '../../..');
        const generation = ++this.generation;
        const pythonCmd = app.isPackaged
            ? resolve(rootDir, 'python/bin/python3.13')
            : process.platform === 'win32' ? resolve(rootDir, '.venv/Scripts/python.exe') : resolve(rootDir, '.venv/bin/python');
        // Finder launches need the host's standard Docker/OrbStack locations too.
        const packagedEnvironment = app.isPackaged ? {
            PYTHONPATH: resolve(rootDir, 'site-packages'),
            PYTHONHOME: resolve(rootDir, 'python'),
            PYTHONDONTWRITEBYTECODE: '1',
            PATH: [resolve(app.getPath('home'), '.orbstack/bin'), '/opt/homebrew/bin', '/usr/local/bin', process.env.PATH || '/usr/bin:/bin:/usr/sbin:/sbin'].join(':'),
        } : {};
        console.log(`[PythonBridge] Launching Python engine from ${rootDir}...`);
        this.process = spawn(pythonCmd, ['-m', 'app', '--desktop'], {
            cwd: rootDir,
            env: {
                ...process.env,
                ...packagedEnvironment,
                PYTHONUNBUFFERED: '1',
                DYLEN_DESKTOP: '1',
            },
            stdio: ['pipe', 'pipe', 'pipe'],
        });
        this.isAlive = true;
        let databaseUnavailable = false;
        let configErrorMessage = null;
        if (this.process.stdout) {
            const rl = readline.createInterface({ input: this.process.stdout });
            rl.on('line', (line) => {
                try {
                    const parsed = JSON.parse(line.trim());
                    if (!parsed || typeof parsed !== 'object' || typeof parsed.event !== 'string' || !parsed.data || typeof parsed.data !== 'object' || Array.isArray(parsed.data))
                        return;
                    if (parsed.event === 'error' && parsed.data?.code === 'DB_UNAVAILABLE') {
                        databaseUnavailable = true;
                        return;
                    }
                    if (parsed.event === 'error' && parsed.data?.code === 'CONFIG_ERROR') {
                        configErrorMessage = String(parsed.data.message || 'Configuration is incomplete.');
                        return;
                    }
                    if (parsed.event === 'trusted_decision_request') {
                        const request = parsed.data;
                        this.decisionQueue = this.decisionQueue.then(async () => {
                            try {
                                const decision = await this.onTrustedDecision(request);
                                this.send({ type: 'trusted_decision_result', challenge_id: request.challenge_id, digest: request.digest, decision });
                            }
                            catch {
                                this.send({ type: 'trusted_decision_result', challenge_id: request.challenge_id, digest: request.digest, decision: request.cancel_key });
                            }
                        });
                        return;
                    }
                    this.eventQueue = this.eventQueue.then(async () => {
                        const outgoing = await this.onEngineEvent(parsed);
                        if (!outgoing)
                            return;
                        if (outgoing.event === 'models_catalog' || outgoing.event === 'sessions_catalog' || outgoing.event === 'terminal_workspace') {
                            this.cachedEvents[outgoing.event] = outgoing;
                        }
                        if (this.window && !this.window.isDestroyed())
                            this.window.webContents.send('engine-event', outgoing);
                    }).catch((error) => {
                        console.error('[PythonBridge] Could not process an engine event:', error);
                    });
                }
                catch {
                    const trimmed = line.trim();
                    console.log(`[Python Engine stdout] ${trimmed}`);
                }
            });
        }
        if (this.process.stderr) {
            this.process.stderr.on('data', (data) => {
                const text = data.toString();
                console.error(`[Python Engine stderr] ${text}`);
            });
        }
        this.process.on('error', (error) => {
            console.error('[PythonBridge] Could not start the engine:', error);
        });
        this.process.stdin?.on('error', (error) => {
            console.error('[PythonBridge] Could not write to the engine:', error);
        });
        this.process.on('close', (code) => {
            console.log(`[PythonBridge] Process exited with code ${code}`);
            this.isAlive = false;
            const exitEvent = {
                event: 'engine_exit',
                data: {
                    code,
                    generation,
                    reason: databaseUnavailable ? 'DB_UNAVAILABLE' : configErrorMessage ? 'CONFIG_ERROR' : undefined,
                    message: configErrorMessage || undefined,
                },
            };
            this.cachedEvents.engine_exit = exitEvent;
            if (this.window && !this.window.isDestroyed()) {
                this.window.webContents.send('engine-event', exitEvent);
            }
        });
    }
    send(payload) {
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
            const line = JSON.stringify(payload) + '\n';
            this.process.stdin.write(line);
        }
    }
    kill() {
        if (this.process) {
            this.process.kill();
            this.process = null;
            this.isAlive = false;
        }
    }
}
