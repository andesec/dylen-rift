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

    let lastStderr = '';

    if (this.process.stdout) {
      const rl = readline.createInterface({ input: this.process.stdout });
      rl.on('line', (line) => {
        try {
          const parsed = JSON.parse(line.trim());
          if (parsed.event === 'models_catalog' || parsed.event === 'sessions_catalog') {
            this.cachedEvents[parsed.event] = parsed;
          }
          if (this.window && !this.window.isDestroyed()) {
            this.window.webContents.send('engine-event', parsed);
          }
        } catch {
          const trimmed = line.trim();
          console.log(`[Python Engine stdout] ${trimmed}`);
          if (trimmed && (trimmed.toLowerCase().includes('cannot reach postgresql') || trimmed.toLowerCase().includes('error'))) {
            if (this.window && !this.window.isDestroyed()) {
              this.window.webContents.send('engine-event', {
                event: 'error',
                data: { message: trimmed },
              });
            }
          }
        }
      });
    }

    if (this.process.stderr) {
      this.process.stderr.on('data', (data) => {
        const text = data.toString();
        lastStderr = (lastStderr + text).slice(-4000);
        console.error(`[Python Engine stderr] ${text}`);
      });
    }

    this.process.on('close', (code) => {
      console.log(`[PythonBridge] Process exited with code ${code}`);
      this.isAlive = false;
      if (this.window && !this.window.isDestroyed()) {
        this.window.webContents.send('engine-event', {
          event: 'engine_exit',
          data: { code, error: lastStderr.trim() },
        });
      }
    });
  }

  public send(payload: Record<string, unknown>) {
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
