import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import type { TerminalJobState, TerminalJobView, TerminalWorkspaceActions, TerminalWorkspaceController } from '../types';

const FINAL_STATES = new Set<TerminalJobState>(['completed', 'failed', 'timed_out', 'interrupted', 'blocked', 'error', 'canceled']);
const MIN_HEIGHT = 168;
const DEFAULT_HEIGHT = 248;

interface TerminalDockProps {
  workspace: TerminalWorkspaceController;
  jobs: readonly TerminalJobView[];
  selectedJobId: string | null;
  onSelectJob: (jobId: string | null) => void;
  onHide: () => void;
}

/** Read a theme triplet as a color xterm can apply. */
function themeColor(variable: string, fallback: string): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(variable).trim();
  return value ? `rgb(${value})` : fallback;
}

/** Build the terminal palette from the active theme tokens. */
function terminalTheme() {
  return {
    background: themeColor('--bg-primary', '#111111'),
    foreground: themeColor('--text-main', '#f5f5f5'),
    cursor: themeColor('--text-accent', '#d7b15e'),
    selectionBackground: themeColor('--text-accent', '#d7b15e'),
  };
}

/** Whole-second timeout text, or null when it is not an integer string. */
function wholeSeconds(value: string): number | null {
  if (!/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) ? parsed : null;
}

/** Render one job's supplied screen without accepting process input. */
const TerminalScreen: React.FC<{ job: TerminalJobView; actions: TerminalWorkspaceActions; live: boolean }> = ({ job, actions, live }) => {
  const hostRef = useRef<HTMLDivElement>(null);
  const liveRef = useRef(live);
  liveRef.current = live;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const term = new Terminal({
      allowProposedApi: false,
      disableStdin: true,
      cursorBlink: false,
      cursorInactiveStyle: 'none',
      convertEol: false,
      fontFamily: '"Ubuntu Mono", ui-monospace, monospace',
      fontSize: 13,
      scrollback: 10_000,
      screenReaderMode: true,
      theme: terminalTheme(),
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    const prior = document.activeElement;
    term.open(host);
    if (prior instanceof HTMLElement && document.contains(prior)) prior.focus();
    else if (document.activeElement instanceof HTMLElement && host.contains(document.activeElement)) document.activeElement.blur();

    let appliedSeq = 0;
    let appliedCursor = -1;
    const writeSnapshot = (snapshot: TerminalJobView) => {
      if (snapshot.jobId !== job.jobId || snapshot.generation !== job.generation) return;
      if (snapshot.seq === appliedSeq && snapshot.cursor === appliedCursor) return;
      term.reset();
      if (snapshot.terminalSnapshot) term.write(snapshot.terminalSnapshot);
      appliedSeq = snapshot.seq;
      appliedCursor = snapshot.cursor;
    };
    const writeFrame = (frame: { jobId: string; generation: string; seq: number; text: string }) => {
      if (frame.jobId !== job.jobId || frame.generation !== job.generation || frame.seq <= appliedSeq) return;
      term.write(frame.text);
      appliedSeq = frame.seq;
    };
    const unsubscribeOutput = actions.subscribeOutput(job.jobId, writeFrame);
    const unsubscribeSnapshot = actions.subscribeSnapshot(job.jobId, writeSnapshot);

    let lastSent = '';
    let frame = 0;
    const publishSize = () => {
      frame = 0;
      if (!host.isConnected || host.clientWidth < 40 || host.clientHeight < 40) return;
      fit.fit();
      const cols = Math.max(20, Math.min(400, term.cols));
      const rows = Math.max(5, Math.min(200, term.rows));
      if (term.cols !== cols || term.rows !== rows) term.resize(cols, rows);
      if (!liveRef.current) return;
      const size = `${rows}x${cols}`;
      if (size === lastSent) return;
      lastSent = size;
      actions.resize(job.jobId, rows, cols);
    };
    const scheduleSize = () => {
      if (frame) return;
      frame = window.requestAnimationFrame(publishSize);
    };
    const observer = new ResizeObserver(scheduleSize);
    observer.observe(host);
    scheduleSize();
    const themeObserver = new MutationObserver(() => { term.options.theme = terminalTheme(); });
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-mode', 'data-theme'] });

    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      observer.disconnect();
      themeObserver.disconnect();
      unsubscribeOutput();
      unsubscribeSnapshot();
      term.dispose();
    };
  }, [actions, job.generation, job.jobId, job.screenStateAvailable]);

  return job.screenStateAvailable
    ? <div ref={hostRef} className="terminal-screen" role="region" aria-label={`Terminal output for action ${job.actionId}`} />
    : <div className="terminal-screen" role="region" aria-label={`Plain text output for action ${job.actionId}`}><p>Screen state is unavailable. Showing the retained text log.</p><pre>{job.plainTextFallback}</pre></div>;
};

/** Show the session's retained output while letting the reader scroll back. */
const TerminalHistory: React.FC<{ jobs: readonly TerminalJobView[] }> = ({ jobs }) => {
  const historyRef = useRef<HTMLDivElement>(null);
  const followOutput = useRef(true);

  useLayoutEffect(() => {
    const history = historyRef.current;
    if (history && followOutput.current) history.scrollTop = history.scrollHeight;
  }, [jobs]);

  return (
    <div
      ref={historyRef}
      className="terminal-history"
      role="region"
      aria-label="Command history"
      tabIndex={0}
      onScroll={(event) => {
        const history = event.currentTarget;
        followOutput.current = history.scrollHeight - history.scrollTop - history.clientHeight < 24;
      }}
    >
      <ol>
        {jobs.map((job) => (
          <li key={job.jobId}>
            <div className="terminal-history-heading">
              <span>Action #{job.actionId} · {job.state.replaceAll('_', ' ')}</span>
              {job.outputTruncated && <span>Output truncated</span>}
            </div>
            {job.command && <code>$ {job.command}</code>}
            {job.plainTextFallback && <pre>{job.plainTextFallback}</pre>}
          </li>
        ))}
      </ol>
    </div>
  );
};

/** Live terminal dock. Hiding it leaves the job running. */
export const TerminalDock: React.FC<TerminalDockProps> = ({ workspace, jobs, selectedJobId, onSelectJob, onHide }) => {
  const { view, actions } = workspace;
  const [height, setHeight] = useState(DEFAULT_HEIGHT);
  const [command, setCommand] = useState('');
  const [purpose, setPurpose] = useState('');
  const [timeoutText, setTimeoutText] = useState('120');
  const [commandNotice, setCommandNotice] = useState<string | null>(null);
  const [inputText, setInputText] = useState('');
  const [inputPurpose, setInputPurpose] = useState('');
  const [inputMode, setInputMode] = useState<'text' | 'secret'>('text');
  const [secretRef, setSecretRef] = useState('');
  const [inputNotice, setInputNotice] = useState<string | null>(null);
  const [commandOpen, setCommandOpen] = useState(false);
  const dockRef = useRef<HTMLElement>(null);
  const job = jobs.find((item) => item.jobId === selectedJobId) ?? null;
  const live = job != null && !FINAL_STATES.has(job.state);
  const canStage = live && job?.owner === 'operator' && view.waiting === 'idle';
  const controlsReady = live && view.waiting === 'idle';
  const stateLabel = job ? job.state.replaceAll('_', ' ') : '';
  const waitingCopy = view.waiting === 'request' ? 'Waiting for the terminal request.'
    : view.waiting === 'native_decision' ? 'Waiting for a native confirmation — this screen cannot approve it.'
    : view.waiting === 'policy_apply' ? 'Waiting for the policy review — this screen cannot apply it.' : null;
  const truncatedNote = job && (job.snapshotTruncated || job.outputTruncated) ? ' Output was truncated.' : '';
  const statusCopy = view.error ?? (view.readiness.state !== 'ready'
    ? view.readiness.message
    : waitingCopy ?? (view.suspended ? 'Target actions are paused.' : job && !live ? `This job is ${stateLabel}. History is read-only.${truncatedNote}` : truncatedNote || null));

  const resizeDock = (next: number) => {
    const limit = Math.max(MIN_HEIGHT, Math.min(window.innerHeight * 0.7, next));
    setHeight(limit);
  };

  return (
    <section id="terminal-dock" ref={dockRef} className="terminal-dock" style={{ height }} aria-label="Terminal">
      <div
        className="terminal-dock-resizer"
        role="separator"
        tabIndex={0}
        aria-orientation="horizontal"
        aria-valuemin={MIN_HEIGHT}
        aria-valuemax={Math.round(window.innerHeight * 0.7)}
        aria-valuenow={Math.round(height)}
        aria-label="Resize terminal"
        title="Drag to resize the terminal. Arrow keys adjust."
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.preventDefault();
          event.currentTarget.focus();
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onPointerMove={(event) => {
          if (!event.currentTarget.hasPointerCapture(event.pointerId) || !dockRef.current) return;
          const bounds = dockRef.current.getBoundingClientRect();
          resizeDock(bounds.bottom - event.clientY);
        }}
        onPointerUp={(event) => {
          if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
        }}
        onKeyDown={(event) => {
          if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
            event.preventDefault();
            resizeDock(height + (event.key === 'ArrowUp' ? 16 : -16));
          }
        }}
      />
      <header className="terminal-dock-toolbar">
        <label className="terminal-job-picker">
          <span>Terminal</span>
          <select aria-label="Terminal view" value={job?.jobId ?? ''} onChange={(event) => onSelectJob(event.target.value || null)}>
            <option value="">Command history</option>
            {jobs.map((item) => {
              const commandLabel = item.command ? ` · ${item.command.slice(0, 60)}` : '';
              return <option key={item.jobId} value={item.jobId}>Action #{item.actionId} · {item.state.replaceAll('_', ' ')}{commandLabel}</option>;
            })}
          </select>
        </label>
        {job && <span className={`terminal-owner is-${job.owner}`}>{job.owner === 'operator' ? 'You have input' : 'Agent has input'}</span>}
        {job && job.evidenceId != null && <span className="terminal-evidence" title="The finalized evidence record for this job.">Evidence #{job.evidenceId}</span>}
        <div className="terminal-controls">
          {job && <>
            <button type="button" disabled={!controlsReady || job.owner !== 'agent'} title={job.owner === 'operator' ? 'You already have input.' : controlsReady ? 'Take input from the agent. This does not approve a command.' : `Unavailable while the job is ${stateLabel}.`} onClick={() => actions.takeControl(job.jobId)}>Take control</button>
            <button type="button" disabled={!controlsReady || job.owner !== 'operator'} title={job.owner === 'agent' ? 'The agent already has input.' : controlsReady ? 'Return input to the agent. Earlier input is not repeated.' : `Unavailable while the job is ${stateLabel}.`} onClick={() => actions.returnToAgent(job.jobId)}>Return to agent</button>
            <button type="button" disabled={!controlsReady} title={controlsReady ? 'Send an interrupt to the running job.' : `Unavailable while the job is ${stateLabel}.`} onClick={() => actions.interrupt(job.jobId)}>Interrupt</button>
            <button type="button" className="is-stop" disabled={!controlsReady} title={controlsReady ? 'Stop the job. Hiding the terminal does not stop it.' : `Unavailable while the job is ${stateLabel}.`} onClick={() => actions.stop(job.jobId)}>Stop</button>
          </>}
          <button type="button" onClick={onHide} title="Hide the terminal. The job keeps running.">Hide terminal</button>
        </div>
      </header>
      {statusCopy && <p className={view.error ? 'terminal-banner is-alert' : 'terminal-banner'} role={view.error ? 'alert' : 'status'}>{statusCopy}{view.readiness.state !== 'ready' && view.readiness.recoverable && !view.error && <span> <button type="button" onClick={() => actions.refresh()}>Refresh</button></span>}</p>}
      <div className="terminal-screen-wrap">
        {job
          ? <TerminalScreen key={`${job.jobId}:${job.generation}`} job={job} actions={actions} live={live} />
          : jobs.length > 0
            ? <TerminalHistory key={jobs[0].sessionId} jobs={jobs} />
            : <p className="terminal-empty">No commands have run in this session.</p>}
      </div>
      {job?.manualHandoff && job.state === 'running' ? <p className="terminal-hint" role="status">
        {job.owner === 'agent'
          ? 'The agent could not continue this job. Check the terminal output. If the program needs input, choose Take control, or choose Stop to end the job.'
          : 'You have control. Check the terminal output and respond if the program needs input, or choose Stop to end the job.'}
      </p> : job && live && job.owner === 'agent' && <p className="terminal-hint">Take control to stage input. Owning the terminal does not approve it.</p>}
      {job && canStage && (
        <form
          className="terminal-input"
          onSubmit={(event) => {
            event.preventDefault();
            if (!inputPurpose.trim()) {
              setInputNotice('Enter a purpose. The runtime checks it before asking for confirmation.');
              return;
            }
            if (inputMode === 'secret') {
              if (!secretRef) {
                setInputNotice('Choose a secret reference. Plaintext credentials are not entered here.');
                return;
              }
              setInputNotice(null);
              actions.stageInput(job.jobId, { secretRef, purpose: inputPurpose.trim() });
              return;
            }
            setInputNotice(null);
            actions.stageInput(job.jobId, { text: inputText, purpose: inputPurpose.trim() });
          }}
        >
          <div className="terminal-input-mode" role="radiogroup" aria-label="Input kind">
            <label><input type="radio" name="terminal-input-mode" checked={inputMode === 'text'} onChange={() => setInputMode('text')} />Text</label>
            <label><input type="radio" name="terminal-input-mode" checked={inputMode === 'secret'} onChange={() => setInputMode('secret')} />Secret reference</label>
          </div>
          {inputMode === 'text'
            ? <label>Input<textarea value={inputText} onChange={(event) => setInputText(event.target.value)} rows={2} spellCheck={false} autoComplete="off" /></label>
            : <label>Secret reference<select value={secretRef} onChange={(event) => setSecretRef(event.target.value)}><option value="">Choose a reference</option>{view.secretRefs.map((ref) => <option key={ref} value={ref}>{ref}</option>)}</select></label>}
          {inputMode === 'secret' && view.secretRefs.length === 0 && <p>No secret references are available.</p>}
          <label>Purpose<input value={inputPurpose} onChange={(event) => setInputPurpose(event.target.value)} autoComplete="off" /></label>
          <button type="submit">Stage input for review</button>
          {inputNotice && <p role="status">{inputNotice}</p>}
          <p>Staging asks for a native confirmation. Owning the terminal does not send the input.</p>
        </form>
      )}
      <div className="terminal-dock-footer">
        {view.queue && <span title="Live gateway queue: unsent versus actively sending operations.">{view.queue.queued} queued, {view.queue.active} active</span>}
        <button type="button" aria-expanded={commandOpen} onClick={() => setCommandOpen((open) => !open)}>{commandOpen ? 'Hide command form' : 'Run a command'}</button>
      </div>
      {commandOpen && (
        <form
          className="terminal-command"
          onSubmit={(event) => {
            event.preventDefault();
            const timeoutSeconds = wholeSeconds(timeoutText);
            if (!command.trim() || !purpose.trim() || timeoutSeconds == null) {
              setCommandNotice('Enter a command, a purpose, and a whole number of seconds. This submits the command for review.');
              return;
            }
            setCommandNotice(null);
            actions.submit(command.trim(), purpose.trim(), timeoutSeconds);
          }}
        >
          <label>Command<input value={command} onChange={(event) => setCommand(event.target.value)} spellCheck={false} autoComplete="off" /></label>
          <label>Purpose<input value={purpose} onChange={(event) => setPurpose(event.target.value)} autoComplete="off" /></label>
          <label>Timeout seconds<input value={timeoutText} onChange={(event) => setTimeoutText(event.target.value)} inputMode="numeric" autoComplete="off" /></label>
          <button type="submit" disabled={view.waiting === 'request'} title="Submit this command for review. It does not start until it is accepted.">Submit for review</button>
          {commandNotice && <p role="status">{commandNotice}</p>}
        </form>
      )}
    </section>
  );
};
