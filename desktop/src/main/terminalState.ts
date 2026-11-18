import { createRequire } from 'node:module';
import type { Terminal as HeadlessTerminal } from '@xterm/headless';
import { SerializeAddon } from '@xterm/addon-serialize';

// The published package's module field names a missing file. Node's supported
// CommonJS entry exists and must stay external to Vite's package resolver.
const { Terminal } = createRequire(import.meta.url)('@xterm/headless') as typeof import('@xterm/headless');

export interface EngineEnvelope {
  event: string;
  data: Record<string, unknown>;
}

interface HeadlessJob {
  terminal: HeadlessTerminal;
  serializer: SerializeAddon;
  generation: string;
  seq: number;
  cursor: number;
  screenStateAvailable: boolean;
}

const MAX_SNAPSHOT_CHARS = 4 * 1024 * 1024;
const TERMINAL_CONTROL = /\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))/g;

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function integer(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isSafeInteger(value) ? value : fallback;
}

function write(terminal: HeadlessTerminal, value: string): Promise<void> {
  return new Promise((resolve) => terminal.write(value, resolve));
}

/** Preserve completed lines and keep the last redraw of each line. */
function plain(value: string): string {
  return value.replace(TERMINAL_CONTROL, '').split('\n').map((line) => {
    const redraw = line.replace(/\r+$/, '').split('\r');
    return redraw[redraw.length - 1] ?? '';
  }).join('\n');
}

export class TerminalState {
  private readonly jobs = new Map<string, HeadlessJob>();

  public async apply(envelope: EngineEnvelope): Promise<EngineEnvelope | null> {
    if (envelope.event === 'terminal_workspace') return this.applyWorkspace(envelope);
    if (!envelope.event.startsWith('terminal_')) return envelope;
    const jobId = text(envelope.data.job_id);
    const generation = text(envelope.data.generation);
    if (!jobId || !generation) return envelope;
    const seq = integer(envelope.data.seq);
    const job = this.ensure(jobId, generation, integer(envelope.data.cols, 80), integer(envelope.data.rows, 24));
    if (seq && seq <= job.seq) return null;
    if (seq) job.seq = seq;
    if (envelope.event === 'terminal_output') {
      const chunk = text(envelope.data.text);
      const cursor = integer(envelope.data.cursor, job.cursor + chunk.length);
      if (cursor - chunk.length !== job.cursor) job.screenStateAvailable = false;
      await write(job.terminal, chunk);
      job.cursor = cursor;
      return {
        event: 'terminal_frame',
        data: { job_id: jobId, generation, seq: job.seq, cursor: job.cursor, kind: 'delta', text: chunk, plain_text: plain(chunk) },
      };
    }
    return envelope;
  }

  public resize(jobId: string, generation: string, rows: number, cols: number): void {
    const job = this.jobs.get(jobId);
    if (!job || job.generation !== generation) return;
    if (rows < 5 || rows > 200 || cols < 20 || cols > 400) return;
    job.terminal.resize(cols, rows);
  }

  public dispose(): void {
    for (const job of this.jobs.values()) job.terminal.dispose();
    this.jobs.clear();
  }

  private async applyWorkspace(envelope: EngineEnvelope): Promise<EngineEnvelope> {
    const rawJobs = Array.isArray(envelope.data.jobs) ? envelope.data.jobs : [];
    const jobs: Array<Record<string, unknown>> = [];
    for (const raw of rawJobs) {
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
      const snapshot = raw as Record<string, unknown>;
      const jobId = text(snapshot.job_id);
      const generation = text(snapshot.generation);
      if (!jobId || !generation) continue;
      const cursor = integer(snapshot.cursor);
      let job = this.jobs.get(jobId);
      if (!job || job.generation !== generation || cursor < job.cursor) {
        if (job) job.terminal.dispose();
        this.jobs.delete(jobId);
        job = this.ensure(jobId, generation, 80, 24);
      }
      if (cursor !== job.cursor) {
        job.terminal.reset();
        job.screenStateAvailable = integer(snapshot.output_start_cursor) === 0;
        if (job.screenStateAvailable) await write(job.terminal, text(snapshot.output));
        job.cursor = cursor;
      }
      job.seq = Math.max(job.seq, integer(snapshot.seq));
      const serialized = job.serializer.serialize({ scrollback: 2_000 });
      const { output, ...displaySnapshot } = snapshot;
      jobs.push({
        ...displaySnapshot,
        terminal_snapshot: job.screenStateAvailable && serialized.length <= MAX_SNAPSHOT_CHARS ? serialized : '',
        terminal_snapshot_truncated: !job.screenStateAvailable || serialized.length > MAX_SNAPSHOT_CHARS,
        terminal_screen_state_available: job.screenStateAvailable && serialized.length <= MAX_SNAPSHOT_CHARS,
        terminal_plain_text: plain(text(output)).slice(-200_000),
      });
    }
    const retained = new Set(jobs.map((job) => text(job.job_id)));
    for (const [jobId, job] of this.jobs) {
      if (!retained.has(jobId) && this.jobs.size > 32) {
        job.terminal.dispose();
        this.jobs.delete(jobId);
      }
    }
    return { ...envelope, data: { ...envelope.data, jobs } };
  }

  private ensure(jobId: string, generation: string, cols: number, rows: number): HeadlessJob {
    const existing = this.jobs.get(jobId);
    if (existing && existing.generation === generation) return existing;
    if (existing) existing.terminal.dispose();
    const terminal = new Terminal({
      allowProposedApi: true,
      cols: Math.max(20, Math.min(400, cols)),
      rows: Math.max(5, Math.min(200, rows)),
      scrollback: 2_000,
    });
    const serializer = new SerializeAddon();
    terminal.loadAddon(serializer);
    const created = { terminal, serializer, generation, seq: 0, cursor: 0, screenStateAvailable: true };
    this.jobs.set(jobId, created);
    return created;
  }
}
