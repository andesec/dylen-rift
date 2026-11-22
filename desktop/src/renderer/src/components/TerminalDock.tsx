import React, { useEffect, useRef, useState, useCallback } from 'react';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import type { TerminalJobState, TerminalJobView, TerminalWorkspaceActions, TerminalWorkspaceController } from '../types';

const FINAL_STATES = new Set<TerminalJobState>(['completed', 'failed', 'timed_out', 'interrupted', 'blocked', 'error', 'canceled']);
const MIN_HEIGHT = 220;
const DEFAULT_HEIGHT = 340;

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

/** Build the xterm palette from the active theme tokens. */
function buildXtermTheme() {
  return {
    background: themeColor('--bg-primary', '#0d1117'),
    foreground: themeColor('--text-main', '#e6edf3'),
    cursor: themeColor('--text-accent', '#d7b15e'),
    cursorAccent: themeColor('--bg-primary', '#0d1117'),
    selectionBackground: themeColor('--text-accent', '#d7b15e') + '55',
    black:         '#0d1117',
    red:           '#ff7b72',
    green:         '#3fb950',
    yellow:        '#d29922',
    blue:          '#58a6ff',
    magenta:       '#bc8cff',
    cyan:          '#39c5cf',
    white:         '#b1bac4',
    brightBlack:   '#6e7681',
    brightRed:     '#ffa198',
    brightGreen:   '#56d364',
    brightYellow:  '#e3b341',
    brightBlue:    '#79c0ff',
    brightMagenta: '#d2a8ff',
    brightCyan:    '#56d4dd',
    brightWhite:   '#f0f6fc',
  };
}

/** Short tab label for a job. */
function tabLabel(job: TerminalJobView): string {
  if (job.jobId.startsWith('tests-')) return 'Tests';
  if (job.jobId.startsWith('shell-') || job.command === 'shared shell') {
    return 'Terminal';
  }
  const command = job.command.replace(/\s+/g, ' ').trim();
  return `#${job.actionId}${command ? ` ${command}` : ''}`;
}

/** State dot colour class for a job. */
function jobDotClass(job: TerminalJobView): string {
  if (job.state === 'running') return 'is-running';
  if (job.state === 'preparing' || job.state === 'stopping') return 'is-pending';
  if (FINAL_STATES.has(job.state) && job.state !== 'completed') return 'is-error';
  return 'is-done';
}

/**
 * One live xterm.js pane, always mounted in the DOM; shown/hidden via CSS
 * so each buffer survives tab switches without re-mounting.
 */
const TerminalPane: React.FC<{
  job: TerminalJobView;
  actions: TerminalWorkspaceActions;
  live: boolean;
  visible: boolean;
}> = ({ job, actions, live, visible }) => {
  const hostRef = useRef<HTMLDivElement>(null);
  const liveRef = useRef(live);
  liveRef.current = live;
  const sharedShell = job.jobId.startsWith('shell-');
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);

  /* Mount xterm once per job generation. */
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const term = new Terminal({
      allowProposedApi: false,
      disableStdin: !live || !sharedShell,
      cursorBlink: true,
      convertEol: false,
      fontFamily: '"Cascadia Code", "Fira Code", "JetBrains Mono", "Ubuntu Mono", ui-monospace, monospace',
      fontSize: 13,
      lineHeight: 1.2,
      letterSpacing: 0,
      scrollback: 20_000,
      screenReaderMode: true,
      theme: buildXtermTheme(),
      allowTransparency: false,
    });

    const fit = new FitAddon();
    term.loadAddon(fit);
    termRef.current = term;
    fitRef.current = fit;

    /* Ctrl+C copies a selection; otherwise it interrupts the foreground process. */
    term.attachCustomKeyEventHandler((event: KeyboardEvent) => {
      if (event.ctrlKey && event.key.toLowerCase() === 'c' && event.type === 'keydown') {
        if (term.hasSelection()) {
          if (navigator.clipboard) {
            void navigator.clipboard.writeText(term.getSelection()).catch(() => undefined);
          }
          return false;
        }
        /* The Tests tab is read-only and has no runtime job to interrupt. */
        if (job.jobId.startsWith('tests-')) return false;
        actions.interrupt(job.jobId);
        return false;
      }
      return true;
    });

    /* Only the shared shell accepts direct keystrokes; script jobs stay staged. */
    const dataSub = term.onData((data: string) => {
      if (!liveRef.current || !sharedShell) return;
      actions.sendShellInput(job.jobId, data);
    });

    /* Open without stealing focus from Discuss. */
    const prior = document.activeElement;
    term.open(host);
    if (prior instanceof HTMLElement && document.contains(prior)) prior.focus();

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

    const unsubOutput = actions.subscribeOutput(job.jobId, writeFrame);
    const unsubSnapshot = actions.subscribeSnapshot(job.jobId, writeSnapshot);

    let lastSent = '';
    let raf = 0;

    const publishSize = () => {
      raf = 0;
      if (!host.isConnected || host.clientWidth < 40 || host.clientHeight < 40) return;
      fit.fit();
      const cols = Math.max(20, Math.min(400, term.cols));
      const rows = Math.max(5, Math.min(200, term.rows));
      if (term.cols !== cols || term.rows !== rows) term.resize(cols, rows);
      if (!liveRef.current || job.jobId.startsWith('tests-')) return;
      const size = `${rows}x${cols}`;
      if (size === lastSent) return;
      lastSent = size;
      actions.resize(job.jobId, rows, cols);
    };

    const scheduleSize = () => {
      if (raf) return;
      raf = window.requestAnimationFrame(publishSize);
    };

    const sizeObserver = new ResizeObserver(scheduleSize);
    sizeObserver.observe(host);
    scheduleSize();

    const themeObserver = new MutationObserver(() => {
      term.options.theme = buildXtermTheme();
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class', 'data-mode', 'data-theme'],
    });

    return () => {
      if (raf) window.cancelAnimationFrame(raf);
      sizeObserver.disconnect();
      themeObserver.disconnect();
      dataSub.dispose();
      unsubOutput();
      unsubSnapshot();
      term.dispose();
      termRef.current = null;
      fitRef.current = null;
    };
  }, [actions, job.generation, job.jobId, job.screenStateAvailable]);

  /* Update stdin state when job becomes live or stops. */
  useEffect(() => {
    if (termRef.current) {
      termRef.current.options.disableStdin = !live || !sharedShell;
    }
  }, [live, sharedShell]);

  /* Refit when this pane becomes visible. */
  useEffect(() => {
    if (!visible) return;
    const fit = fitRef.current;
    const term = termRef.current;
    if (!fit || !term) return;
    const raf = window.requestAnimationFrame(() => {
      fit.fit();
      const cols = Math.max(20, Math.min(400, term.cols));
      const rows = Math.max(5, Math.min(200, term.rows));
      if (term.cols !== cols || term.rows !== rows) term.resize(cols, rows);
    });
    return () => window.cancelAnimationFrame(raf);
  }, [visible]);

  if (!job.screenStateAvailable) {
    return (
      <div
        className="terminal-pane terminal-pane-fallback"
        hidden={!visible}
        role="region"
        aria-label={`Plain text output for action ${job.actionId}`}
      >
        <p className="terminal-fallback-notice">Screen state unavailable — showing retained text log.</p>
        <pre className="terminal-fallback-pre">{job.plainTextFallback}</pre>
      </div>
    );
  }

  return (
    <div
      ref={hostRef}
      className="terminal-pane"
      hidden={!visible}
      role="region"
      aria-label={job.jobId.startsWith('tests-') ? 'Live test actions' : `Terminal for action ${job.actionId}`}
      onClick={() => termRef.current?.focus()}
    />
  );
};

/** Live terminal dock — tabbed xterm layout replacing the old select picker. */
export const TerminalDock: React.FC<TerminalDockProps> = ({ workspace, jobs, selectedJobId, onSelectJob, onHide }) => {
  const { view, actions } = workspace;
  const [height, setHeight] = useState(DEFAULT_HEIGHT);
  const [inputText, setInputText] = useState('');
  const [inputPurpose, setInputPurpose] = useState('');
  const [inputMode, setInputMode] = useState<'text' | 'secret'>('text');
  const [secretRef, setSecretRef] = useState('');
  const [inputNotice, setInputNotice] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState<Set<string>>(() => new Set());
  const dockRef = useRef<HTMLElement>(null);
  const tabListRef = useRef<HTMLElement>(null);

  const shellJobs = jobs.filter((item) => item.jobId.startsWith('shell-'));
  const liveShellJob = shellJobs.find((item) => !FINAL_STATES.has(item.state)) ?? null;
  const shellJob = liveShellJob ?? shellJobs.find((item) => item.jobId === selectedJobId) ?? shellJobs[0] ?? null;
  const otherJobs = jobs.filter((item) => !item.jobId.startsWith('shell-') && (!FINAL_STATES.has(item.state) || item.jobId === selectedJobId));
  const displayJobs = [shellJob, ...otherJobs]
    .filter((item): item is TerminalJobView => item !== null)
    .filter((item, index, list) => list.findIndex((candidate) => candidate.jobId === item.jobId && candidate.generation === item.generation) === index)
    .filter((item) => !dismissed.has(`${item.jobId}:${item.generation}`));
  const job = displayJobs.find((item) => item.jobId === selectedJobId) ?? displayJobs[0] ?? null;
  const activeJobId = job?.jobId ?? null;
  const sharedShell = job != null && job.jobId.startsWith('shell-');
  const testsTab = job != null && job.jobId.startsWith('tests-');
  const live = job != null && !FINAL_STATES.has(job.state);
  const liveSharedShell = liveShellJob != null;
  const canStage = live && job?.owner === 'operator' && view.waiting === 'idle' && !sharedShell && !testsTab;
  const controlsReady = live && view.waiting === 'idle';
  const stateLabel = job ? job.state.replaceAll('_', ' ') : '';

  useEffect(() => {
    if (!selectedJobId) return;
    setDismissed((previous) => {
      if (!previous.has(selectedJobId)) return previous;
      const next = new Set(previous);
      next.delete(selectedJobId);
      return next;
    });
  }, [selectedJobId]);

  const closeTab = (item: TerminalJobView) => {
    const key = `${item.jobId}:${item.generation}`;
    setDismissed((previous) => new Set(previous).add(key));
    if (item.jobId === selectedJobId) {
      const fallback = displayJobs.find((candidate) => candidate.jobId !== item.jobId) ?? null;
      onSelectJob(fallback ? fallback.jobId : null);
    }
  };

  const waitingCopy =
    view.waiting === 'request' ? 'Waiting for the terminal request.' :
    view.waiting === 'native_decision' ? 'Waiting for native confirmation — this screen cannot approve it.' :
    view.waiting === 'policy_apply' ? 'Waiting for policy review — this screen cannot apply it.' : null;

  const truncatedNote = job && (job.snapshotTruncated || job.outputTruncated) ? ' Output was truncated.' : '';
  const handoffCopy = job?.manualHandoff && job.state === 'running'
    ? (job.owner === 'agent'
        ? 'The agent could not continue. Check output. Use Take to respond, or Stop to end the job.'
        : 'You have control. Respond if the program needs input, or Stop to end the job.')
    : null;
  const statusCopy = view.error ??
    (view.readiness.state !== 'ready' ? view.readiness.message :
      waitingCopy ?? (view.suspended ? 'Target actions are paused.' :
        handoffCopy ??
        (job && !live ? `Job is ${stateLabel}. Its output is read-only.${truncatedNote}` :
        !liveSharedShell && !testsTab ? 'The shared shell is not running. Choose Start shell to reopen it.' :
        truncatedNote || null)));

  const resizeDock = useCallback((next: number) => {
    setHeight(Math.max(MIN_HEIGHT, Math.min(window.innerHeight * 0.75, next)));
  }, []);

  /* Keyboard navigation for tab strip. */
  const handleTabKeyDown = (event: React.KeyboardEvent<HTMLElement>, index: number) => {
    const tabs = tabListRef.current?.querySelectorAll<HTMLElement>('[role="tab"]');
    if (!tabs) return;
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      (tabs[(index + 1) % tabs.length]).focus();
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      (tabs[(index - 1 + tabs.length) % tabs.length]).focus();
    }
  };

  return (
    <section id="terminal-dock" ref={dockRef} className="terminal-dock" style={{ height }} aria-label="Terminal">
      {/* Resize handle */}
      <div
        className="terminal-dock-resizer"
        role="separator"
        tabIndex={0}
        aria-orientation="horizontal"
        aria-valuemin={MIN_HEIGHT}
        aria-valuemax={Math.round(window.innerHeight * 0.75)}
        aria-valuenow={Math.round(height)}
        aria-label="Resize terminal"
        title="Drag to resize. Arrow keys adjust."
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          e.preventDefault();
          e.currentTarget.focus();
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          if (!e.currentTarget.hasPointerCapture(e.pointerId) || !dockRef.current) return;
          resizeDock(dockRef.current.getBoundingClientRect().bottom - e.clientY);
        }}
        onPointerUp={(e) => {
          if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
        }}
        onKeyDown={(e) => {
          if (e.key === 'ArrowUp') { e.preventDefault(); resizeDock(height + 16); }
          if (e.key === 'ArrowDown') { e.preventDefault(); resizeDock(height - 16); }
        }}
      />

      {/* Toolbar: tab strip + controls */}
      <header className="terminal-dock-toolbar">
        {/* Tab strip */}
        <nav ref={tabListRef} className="terminal-tabs" role="tablist" aria-label="Terminal sessions">
          {displayJobs.map((item, i) => (
            <div
              key={`${item.jobId}:${item.generation}`}
              role="tab"
              className="terminal-tab"
              aria-selected={item.jobId === activeJobId}
              tabIndex={item.jobId === activeJobId ? 0 : -1}
              onClick={() => onSelectJob(item.jobId)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelectJob(item.jobId);
                  return;
                }
                handleTabKeyDown(e, i);
              }}
              title={item.jobId.startsWith('tests-') ? 'Managed HTTP and browser actions for this session' : `Action #${item.actionId} · ${item.state.replaceAll('_', ' ')}${item.command ? ` · ${item.command}` : ''}`}
            >
              {!item.jobId.startsWith('tests-') && <span className={`terminal-tab-dot ${jobDotClass(item)}`} aria-hidden="true" />}
              <span className="terminal-tab-label">{tabLabel(item)}</span>
              {!item.jobId.startsWith('shell-') && !item.jobId.startsWith('tests-') && (
                <button
                  type="button"
                  className="terminal-tab-close"
                  aria-label={`Close ${tabLabel(item)}`}
                  title="Close this tab. The job keeps running."
                  onClick={(event) => {
                    event.stopPropagation();
                    closeTab(item);
                  }}
                  onKeyDown={(event) => event.stopPropagation()}
                >×</button>
              )}
            </div>
          ))}
        </nav>

        {/* Right-side controls */}
        <div className="terminal-controls">
          {view.queue && (view.queue.queued > 0 || view.queue.active > 0) && (
            <span className="terminal-queue" title="Gateway queue: unsent vs actively sending.">
              {view.queue.queued} queued · {view.queue.active} active
            </span>
          )}
          {job && !sharedShell && !testsTab && (
            <span className={`terminal-owner is-${job.owner}`}>
              {job.owner === 'operator' ? 'You' : 'Agent'}
            </span>
          )}
          {job && !sharedShell && !testsTab && job.evidenceId != null && (
            <span className="terminal-evidence" title="Finalized evidence record for this job.">
              Ev #{job.evidenceId}
            </span>
          )}
          {job && !sharedShell && !testsTab && (
            <>
              <button
                type="button"
                disabled={!controlsReady || job.owner !== 'agent'}
                title={job.owner === 'operator' ? 'You already have input.' : controlsReady ? 'Take input from the agent.' : `Unavailable (${stateLabel}).`}
                onClick={() => actions.takeControl(job.jobId)}
              >Take</button>
              <button
                type="button"
                disabled={!controlsReady || job.owner !== 'operator'}
                title={job.owner === 'agent' ? 'Agent already has input.' : controlsReady ? 'Return input to the agent.' : `Unavailable (${stateLabel}).`}
                onClick={() => actions.returnToAgent(job.jobId)}
              >Return</button>
              <button
                type="button"
                disabled={!controlsReady}
                title={controlsReady ? 'Send Ctrl+C interrupt to the job.' : `Unavailable (${stateLabel}).`}
                onClick={() => actions.interrupt(job.jobId)}
              >Interrupt</button>
              <button
                type="button"
                className="is-stop"
                disabled={!controlsReady}
                title={controlsReady ? 'Stop the job. Hiding the terminal does not stop it.' : `Unavailable (${stateLabel}).`}
                onClick={() => actions.stop(job.jobId)}
              >Stop</button>
            </>
          )}
          {!liveSharedShell && (
            <button
              type="button"
              className="terminal-start-shell"
              disabled={view.waiting !== 'idle'}
              title="Start the engagement's shared shell."
              onClick={() => actions.startShell()}
            >Start shell</button>
          )}
          <button type="button" onClick={onHide} title="Hide the terminal. The job keeps running.">✕</button>
        </div>
      </header>

      {/* Status banner */}
      {statusCopy && (
        <p className={view.error ? 'terminal-banner is-alert' : 'terminal-banner'} role={view.error ? 'alert' : 'status'}>
          {statusCopy}
          {view.readiness.state !== 'ready' && view.readiness.recoverable && !view.error && (
            <span> <button type="button" onClick={() => actions.refresh()}>Refresh</button></span>
          )}
        </p>
      )}

      {/* Pane stack — all job panes mount here, shown/hidden by the hidden attribute */}
      <div className="terminal-pane-stack" role="presentation">
        {!job && (
          <p className="terminal-empty">The shared shell is not running.</p>
        )}

        {/* One xterm pane per visible job, always mounted, hidden when not selected */}
        {displayJobs.map((item) => (
          <TerminalPane
            key={`${item.jobId}:${item.generation}`}
            job={item}
            actions={actions}
            live={!FINAL_STATES.has(item.state)}
            visible={item.jobId === activeJobId}
          />
        ))}
      </div>

      {/* Operator input form for isolated script jobs; the shared shell is typed directly. */}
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
            ? <label>Input<textarea value={inputText} onChange={(e) => setInputText(e.target.value)} rows={2} spellCheck={false} autoComplete="off" /></label>
            : <label>Secret<select value={secretRef} onChange={(e) => setSecretRef(e.target.value)}>
                <option value="">Choose a reference</option>
                {view.secretRefs.map((r) => <option key={r} value={r}>{r}</option>)}
              </select></label>
          }
          {inputMode === 'secret' && view.secretRefs.length === 0 && <p>No secret references available.</p>}
          <label>Purpose<input value={inputPurpose} onChange={(e) => setInputPurpose(e.target.value)} autoComplete="off" /></label>
          <button type="submit">Stage for review</button>
          {inputNotice && <p role="status">{inputNotice}</p>}
          <p>Staging requires a native confirmation. Ownership does not send the input.</p>
        </form>
      )}

    </section>
  );
};
