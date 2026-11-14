import { spawn, ChildProcess } from 'child_process';
import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import { BrowserWindow } from 'electron';
import * as readline from 'readline';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

export class PythonBridge {
  private process: ChildProcess | null = null;
  private window: BrowserWindow | null = null;
  private isAlive = false;
  private generation = 0;
  private cachedEvents: Record<string, any> = {};

  constructor(window: BrowserWindow) {
    this.window = window;
  }

  public replayCachedEvents() {
    if (this.window && !this.window.isDestroyed()) {
      for (const event of Object.values(this.cachedEvents)) {
        this.window.webContents.send('engine-event', event);
      }
    }
  }

  public start() {
    const rootDir = resolve(__dirname, '../../..');
    const generation = ++this.generation;
    
    // Attempt python binary in uv virtualenv or default python
    const venvPython = resolve(rootDir, '.venv/bin/python');
    const pythonCmd = process.platform === 'win32' 
      ? resolve(rootDir, '.venv/Scripts/python.exe')
      : venvPython;

    console.log(`[PythonBridge] Launching Python engine from ${rootDir}...`);

    this.process = spawn(pythonCmd, ['-m', 'app', '--desktop'], {
      cwd: rootDir,
      env: {
        ...process.env,
        PYTHONUNBUFFERED: '1',
        DYLEN_DESKTOP: '1',
      },
      stdio: ['pipe', 'pipe', 'pipe'],
    });

    this.isAlive = true;

    let databaseUnavailable = false;

    if (this.process.stdout) {
      const rl = readline.createInterface({ input: this.process.stdout });
      rl.on('line', (line) => {
        try {
          const parsed = JSON.parse(line.trim());
          if (parsed.event === 'error' && parsed.data?.code === 'DB_UNAVAILABLE') {
            databaseUnavailable = true;
            return;
          }
          if (parsed.event === 'models_catalog' || parsed.event === 'sessions_catalog') {
            this.cachedEvents[parsed.event] = parsed;
          }
          if (this.window && !this.window.isDestroyed()) {
            this.window.webContents.send('engine-event', parsed);
          }
        } catch {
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
        data: { code, generation, reason: databaseUnavailable ? 'DB_UNAVAILABLE' : undefined },
      };
      this.cachedEvents.engine_exit = exitEvent;
      if (this.window && !this.window.isDestroyed()) {
        this.window.webContents.send('engine-event', exitEvent);
      }
    });
  }

  public send(payload: Record<string, unknown>) {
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

  public kill() {
    if (this.process) {
      this.process.kill();
      this.process = null;
      this.isAlive = false;
    }
  }
}
