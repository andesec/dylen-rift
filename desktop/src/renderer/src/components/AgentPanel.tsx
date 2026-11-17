import React, { useEffect, useRef, useState } from 'react';
import { Pulse, CheckCircle as CheckCircle2, XCircle, CircleNotch as Loader2, ArrowDown, CaretDown, CodeBlock } from '@phosphor-icons/react';
import { CodeEditor } from './CodeEditor';

export interface CommandStreamItem {
  id: string;
  command: string;
  output: string;
  status: 'running' | 'success' | 'failed';
  exitCode?: number | null;
  durationMs?: number | null;
}

export interface ObservationItem {
  kind: string;
  status: string;
  command?: string;
  output: string;
  evidenceId?: number;
  exitCode?: number;
  actionId?: number;
  scopeRule?: string;
}

export interface AgentEventItem {
  id: string;
  type: 'text' | 'command' | 'observation' | 'scope_verdict' | 'finding' | 'objective';
  content?: string;
  commandStream?: CommandStreamItem;
  observation?: ObservationItem;
  timestamp: string;
}

interface AgentPanelProps {
  events: AgentEventItem[];
  focusAction?: { actionId: number; nonce: number } | null;
  terminalActionIds?: ReadonlySet<number>;
  onOpenTerminal?: (actionId: number) => void;
}

interface ActivityResult {
  title: string;
  command?: string;
  output: string;
  status?: string;
  exitCode?: number | null;
  timestamp: string;
  actionId?: number;
  evidenceId?: number;
  scopeRule?: string;
}

/** Retain status and code boundaries in activity from both current and older sessions. */
function resultFromEvent(event: AgentEventItem): ActivityResult | null {
  if (event.observation) {
    return {
      title: event.observation.kind === 'shell' ? 'Command result' : event.observation.kind === 'http' ? 'HTTP result' : `${event.observation.kind.replace(/_/g, ' ')} result`,
      command: event.observation.command,
      output: event.observation.output,
      status: event.observation.status,
      exitCode: event.observation.exitCode,
      actionId: event.observation.actionId,
      evidenceId: event.observation.evidenceId,
      scopeRule: event.observation.scopeRule,
      timestamp: event.timestamp,
    };
  }
  if (event.commandStream) {
    return {
      title: 'Tool action',
      command: event.commandStream.command,
      output: event.commandStream.output,
      status: event.commandStream.status,
      exitCode: event.commandStream.exitCode,
      timestamp: event.timestamp,
    };
  }
  if (!event.content) return null;
  const content = event.content.trim();
  const lines = content.split('\n');
  const commandLine = lines.find((line) => line.startsWith('command: '));
  const legacyCommand = content.startsWith('$ ') ? content.match(/^\$\s([\s\S]*?)\s\[([a-z_]+)(?:\s+exit\s+(\d+))?(?:\s*[·•]\s*[^\]]+)?\](?:\n|$)/) : null;
  const statusLine = lines.find((line) => line.startsWith('status: '));
  const outputIndex = lines.indexOf('output:');
  if (commandLine || legacyCommand) {
    return {
      title: 'Command result',
      command: commandLine ? commandLine.slice('command: '.length) : legacyCommand?.[1],
      output: outputIndex >= 0 ? lines.slice(outputIndex + 1).join('\n') : legacyCommand ? content.slice(legacyCommand[0].length).trim() : lines.slice(2).join('\n'),
      status: statusLine?.slice('status: '.length).split(' ')[0] || legacyCommand?.[2],
      exitCode: legacyCommand?.[3] ? Number(legacyCommand[3]) : undefined,
      timestamp: event.timestamp,
    };
  }
  return {
    title: event.type === 'finding' ? 'Finding' : event.type === 'scope_verdict' ? 'Scope decision' : 'Update',
    output: content,
    timestamp: event.timestamp,
  };
}

/** Syntax-highlight output only when its format is recognizable. */
function outputLanguage(output: string): 'javascript' | 'html' | 'shell' | 'plain' {
  const trimmed = output.trimStart();
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) return 'javascript';
  if (trimmed.startsWith('<')) return 'html';
  if (/^(?:\$ |#!|curl |python |node |grep |rg )/m.test(trimmed)) return 'shell';
  return 'plain';
}

/** Show readable output first; mount an output editor only on request. */
const ActivityCard: React.FC<{ result: ActivityResult; terminalActionIds?: ReadonlySet<number>; onOpenTerminal?: (actionId: number) => void }> = ({ result, terminalActionIds, onOpenTerminal }) => {
  const [expanded, setExpanded] = useState(false);
  const [editorOpen, setEditorOpen] = useState(false);
  const status = result.status || '';
  const success = ['ok', 'success', 'recorded', 'answered', 'finished'].includes(status);
  const running = status === 'running';
  const statusLabel = status.replace(/_/g, ' ');
  const hasLongOutput = result.output.length > 420 || result.output.split('\n').length > 6;
  const preview = hasLongOutput && !expanded ? result.output.slice(0, 420).split('\n').slice(0, 6).join('\n') : result.output;
  const approvedUrl = result.title === 'Command result' && result.scopeRule?.startsWith('url:') ? result.scopeRule.slice(4) : null;

  return (
    <article className="activity-card">
      <div className="activity-card-heading">
        <strong>{result.title}</strong>
        <span className="activity-card-meta">{result.actionId != null && <span>#{result.actionId}</span>}{result.actionId != null && terminalActionIds?.has(result.actionId) && onOpenTerminal && <button type="button" className="activity-terminal-link" onClick={() => onOpenTerminal(result.actionId as number)}>Open terminal</button>}{result.timestamp}</span>
      </div>
      {result.command && <div className="activity-command-preview">{result.title === 'Command result' && <span>$</span>}<code>{result.command}</code></div>}
      {result.evidenceId != null && <p className="activity-evidence">Evidence #{result.evidenceId}</p>}
      {approvedUrl && <p className="activity-scope">Approved URL: {approvedUrl}</p>}
      {status && <div className={`activity-result-status status-${running ? 'running' : success ? 'success' : 'danger'}`}>
        {running ? <Loader2 size={13} className="animate-spin" /> : success ? <CheckCircle2 size={13} /> : <XCircle size={13} />}
        <span>{statusLabel}{result.exitCode != null && !success ? ` · exit ${result.exitCode}` : ''}</span>
      </div>}
      {result.output.trim() && (editorOpen ? <div className="activity-output-editor"><CodeEditor value={result.output} language={outputLanguage(result.output)} readOnly /></div> : <pre className={`activity-output-preview ${expanded ? 'is-expanded' : ''}`}>{preview}</pre>)}
      {!result.output.trim() && running && <span className="activity-waiting">Waiting for output…</span>}
      {result.output.trim() && <div className="activity-card-actions">
        {hasLongOutput && !editorOpen && <button type="button" className="activity-detail-toggle" aria-expanded={expanded} aria-label={expanded ? 'Show less output' : 'Show full output'} title={expanded ? 'Show less output' : 'Show full output'} onClick={() => setExpanded(!expanded)}><CaretDown size={15} className={expanded ? 'is-open' : ''} /></button>}
        <button type="button" className="activity-detail-toggle" aria-pressed={editorOpen} aria-label={editorOpen ? 'Show plain output' : 'Open output in editor'} title={editorOpen ? 'Show plain output' : 'Open output in editor'} onClick={() => setEditorOpen(!editorOpen)}><CodeBlock size={16} /></button>
      </div>}
    </article>
  );
};

/** Keep output readable and preserve scroll position while reviewing earlier activity. */
export const AgentPanel: React.FC<AgentPanelProps> = ({ events, focusAction = null, terminalActionIds, onOpenTerminal }) => {
  const scrollRef = useRef<HTMLDivElement>(null);
  const focusedNonce = useRef<number | null>(null);
  const highlightTimer = useRef<number | null>(null);
  const followOutput = useRef(true);
  const [isFollowing, setIsFollowing] = useState(true);
  const [highlightedAction, setHighlightedAction] = useState<number | null>(null);
  useEffect(() => {
    if (followOutput.current && scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [events]);

  useEffect(() => {
    if (!focusAction || focusedNonce.current === focusAction.nonce) return;
    const entry = scrollRef.current?.querySelector<HTMLElement>(`[data-action-id="${focusAction.actionId}"]`);
    if (!entry) return;
    focusedNonce.current = focusAction.nonce;
    followOutput.current = false;
    setIsFollowing(false);
    setHighlightedAction(focusAction.actionId);
    entry.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'center' });
    if (highlightTimer.current != null) window.clearTimeout(highlightTimer.current);
    highlightTimer.current = window.setTimeout(() => setHighlightedAction(null), 2200);
  }, [focusAction, events]);

  useEffect(() => () => { if (highlightTimer.current != null) window.clearTimeout(highlightTimer.current); }, []);

  return (
    <section className="execution-panel" aria-label="Engagement activity">
      <header><div><Pulse size={15} /><span>Activity</span></div></header>
      <div className="execution-feed" ref={scrollRef} onScroll={() => { const feed = scrollRef.current; if (feed) { const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80; followOutput.current = nearBottom; setIsFollowing(nearBottom); } }}>
        {events.length === 0 ? <p className="execution-empty">No activity yet.</p> : events.map((event) => event.type === 'objective'
          ? <div key={event.id} className="execution-objective"><h3>{event.content}</h3></div>
          : <div key={event.id} className={`execution-entry ${event.observation?.actionId === highlightedAction ? 'activity-focused' : ''}`} data-action-id={event.observation?.actionId}><ActivityCard result={resultFromEvent(event) || { title: 'Update', output: '', timestamp: event.timestamp }} terminalActionIds={terminalActionIds} onOpenTerminal={onOpenTerminal} /></div>)}
      </div>
      {!isFollowing && <button type="button" className="activity-continue" onClick={() => { followOutput.current = true; setIsFollowing(true); if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight; }}><ArrowDown size={13} />Continue to bottom</button>}
    </section>
  );
};
