import React, { useRef, useEffect } from 'react';
import { Terminal, Shield, CheckCircle2, XCircle, Loader2 } from 'lucide-react';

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

export const AgentPanel: React.FC<AgentPanelProps> = ({ events }) => {
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    scrollRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [events]);

  return (
    <div
      className="flex-1 flex flex-col h-full border-l overflow-hidden"
      style={{
        backgroundColor: 'rgb(var(--bg-primary))',
        borderColor: 'rgb(var(--border-default))',
      }}
    >
      {/* Header */}
      <div
        className="px-4 py-3 border-b flex items-center justify-between"
        style={{
          borderColor: 'rgb(var(--border-default))',
          backgroundColor: 'rgb(var(--bg-secondary))',
        }}
      >
        <div className="flex items-center space-x-2">
          <Terminal className="w-4 h-4" style={{ color: 'rgb(var(--text-accent))' }} />
          <span className="font-semibold text-xs tracking-wider uppercase" style={{ color: 'rgb(var(--text-main))' }}>
            Agent Execution Stream
          </span>
        </div>
        <span
          className="text-[10px] font-mono px-2.5 py-0.5 rounded-full border flex items-center space-x-1"
          style={{
            backgroundColor: 'rgb(var(--bg-tertiary))',
            color: 'rgb(var(--text-accent))',
            borderColor: 'rgb(var(--border-default))',
          }}
        >
          <Shield className="w-3 h-3" />
          <span>ScopeGate Guarded</span>
        </span>
      </div>

      {/* Stream Area */}
      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        {events.length === 0 ? (
          <div className="text-center py-24 opacity-60 space-y-2">
            <Terminal className="w-8 h-8 mx-auto" style={{ color: 'rgb(var(--text-accent))' }} />
            <p className="text-xs font-medium" style={{ color: 'rgb(var(--text-main))' }}>
              No active tool execution yet.
            </p>
            <p className="text-[11px]" style={{ color: 'rgb(var(--text-muted))' }}>
              Shell commands, network scans, and evidence records will stream here in real time.
            </p>
          </div>
        ) : (
          events.map((ev) => (
            <div key={ev.id} className="space-y-2">
              {ev.type === 'command' && ev.commandStream && (
                <div
                  className="rounded-2xl border overflow-hidden font-mono text-xs shadow-sm"
                  style={{
                    backgroundColor: 'rgb(var(--bg-secondary))',
                    borderColor: 'rgb(var(--border-default))',
                  }}
                >
                  {/* Command Title Bar */}
                  <div
                    className="px-4 py-2.5 border-b flex items-center justify-between"
                    style={{
                      borderColor: 'rgb(var(--border-default))',
                      backgroundColor: 'rgb(var(--bg-tertiary))',
                    }}
                  >
                    <div className="flex items-center space-x-2 truncate">
                      <span className="font-bold" style={{ color: 'rgb(var(--text-accent))' }}>$</span>
                      <span className="font-bold truncate text-[11px]" style={{ color: 'rgb(var(--text-main))' }}>
                        {ev.commandStream.command}
                      </span>
                    </div>
                    <div className="flex items-center space-x-2 flex-shrink-0">
                      {ev.commandStream.status === 'running' && (
                        <span className="flex items-center space-x-1 text-[10px] animate-pulse" style={{ color: 'rgb(var(--text-accent))' }}>
                          <Loader2 className="w-3 h-3 animate-spin" />
                          <span>Executing</span>
                        </span>
                      )}
                      {ev.commandStream.status === 'success' && (
                        <span className="flex items-center space-x-1 text-[10px] text-green-400">
                          <CheckCircle2 className="w-3 h-3" />
                          <span>Exit 0</span>
                        </span>
                      )}
                      {ev.commandStream.status === 'failed' && (
                        <span className="flex items-center space-x-1 text-[10px] text-red-400">
                          <XCircle className="w-3 h-3" />
                          <span>Exit {ev.commandStream.exitCode ?? 1}</span>
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Output Text */}
                  <div
                    className="p-4 text-[11px] leading-relaxed whitespace-pre-wrap max-h-72 overflow-y-auto"
                    style={{
                      color: 'rgb(var(--terminal-text, var(--text-main)))',
                      backgroundColor: 'rgb(var(--terminal-bg, var(--bg-primary)))',
                    }}
                  >
                    {ev.commandStream.output || <span className="opacity-40 italic">Awaiting output chunks...</span>}
                  </div>
                </div>
              )}

              {ev.type === 'text' && (
                <div
                  className="p-4 rounded-2xl border text-xs leading-relaxed"
                  style={{
                    backgroundColor: 'rgb(var(--bg-secondary))',
                    borderColor: 'rgb(var(--border-default))',
                    color: 'rgb(var(--text-main))',
                  }}
                >
                  {ev.content}
                </div>
              )}
            </div>
          ))
        )}
        <div ref={scrollRef} />
      </div>
    </div>
  );
};
