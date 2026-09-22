import React, { useRef, useEffect } from 'react';
import { Pulse, CheckCircle as CheckCircle2, XCircle, CircleNotch as Loader2 } from '@phosphor-icons/react';

export interface CommandStreamItem {
  id: string;
  command: string;
  output: string;
  status: 'running' | 'success' | 'failed';
  exitCode?: number | null;
  durationMs?: number | null;
}

export interface AgentEventItem {
  id: string;
  type: 'text' | 'command' | 'scope_verdict' | 'finding';
  content?: string;
  commandStream?: CommandStreamItem;
  timestamp: string;
}

interface AgentPanelProps {
  events: AgentEventItem[];
}

/** Keep output readable and preserve scroll position while reviewing earlier activity. */
export const AgentPanel: React.FC<AgentPanelProps> = ({ events }) => {
  const scrollRef = useRef<HTMLDivElement>(null);
  const followOutput = useRef(true);
  useEffect(() => {
    if (followOutput.current && scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [events]);

  return (
    <section className="execution-panel" aria-label="Engagement activity">
      <header><div><Pulse size={15} /><span>Activity</span></div></header>
      <div className="execution-feed" ref={scrollRef} onScroll={() => { const feed = scrollRef.current; if (feed) followOutput.current = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80; }}>
        {events.length === 0 ? <p className="execution-empty">No activity yet.</p> : events.map((event) => (
          <div key={event.id} className="execution-entry">
            {event.type === 'command' && event.commandStream ? <div className="command-record">
              <div className="command-heading"><code>{event.commandStream.command}</code><span className={`command-status status-${event.commandStream.status === 'success' ? 'success' : event.commandStream.status === 'failed' ? 'danger' : 'running'}`}>
                {event.commandStream.status === 'running' ? <><Loader2 size={13} className="animate-spin" />Running</> : event.commandStream.status === 'success' ? <><CheckCircle2 size={13} />Complete</> : <><XCircle size={13} />Failed{event.commandStream.exitCode != null ? ` · ${event.commandStream.exitCode}` : ''}</>}
              </span></div>
              <pre>{event.commandStream.output || (event.commandStream.status === 'running' ? 'Waiting for output…' : 'No output recorded.')}</pre>
            </div> : event.content ? <div className="activity-observation">{event.type !== 'text' && <span className="eyebrow">{event.type === 'finding' ? 'Finding' : 'Scope decision'}</span>}<p>{event.content}</p></div> : null}
          </div>
        ))}
      </div>
    </section>
  );
};
