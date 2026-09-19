import React from 'react';
import ReactMarkdown from 'react-markdown';
import { Compass, CheckCircle2, Clock, PlayCircle, XCircle, AlertTriangle, FileText } from 'lucide-react';
import { PlanData } from '../types';

interface PlanViewProps {
  planData: PlanData | null;
  planMarkdown: string | null;
  themeColors?: any;
}

export const PlanView: React.FC<PlanViewProps> = ({ planData, planMarkdown }) => {
  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'completed':
        return <CheckCircle2 className="w-4 h-4 text-green-400" />;
      case 'running':
        return <PlayCircle className="w-4 h-4 animate-pulse" style={{ color: 'rgb(var(--text-accent))' }} />;
      case 'failed':
        return <XCircle className="w-4 h-4 text-red-400" />;
      case 'skipped':
        return <AlertTriangle className="w-4 h-4 text-amber-400" />;
      default:
        return <Clock className="w-4 h-4 opacity-50" style={{ color: 'rgb(var(--text-muted))' }} />;
    }
  };

  return (
    <div
      className="flex-1 flex flex-col h-full p-6 overflow-y-auto"
      style={{ backgroundColor: 'rgb(var(--bg-primary))' }}
    >
      <div className="max-w-4xl mx-auto w-full space-y-6">
        {/* Header */}
        <div className="border-b pb-4 flex items-center justify-between" style={{ borderColor: 'rgb(var(--border-default))' }}>
          <div>
            <h2 className="text-lg font-semibold flex items-center space-x-2" style={{ color: 'rgb(var(--text-main))' }}>
              <Compass className="w-5 h-5" style={{ color: 'rgb(var(--text-accent))' }} />
              <span>Engagement Plan & Methodology</span>
            </h2>
            <p className="text-xs opacity-60 mt-1" style={{ color: 'rgb(var(--text-muted))' }}>
              Plan-first architecture: Research Plan → Testing Plan → Exploit Execution.
            </p>
          </div>
          {planData?.phase && (
            <span
              className="px-2.5 py-1 rounded-xl font-mono text-xs font-semibold uppercase border"
              style={{
                backgroundColor: 'rgb(var(--bg-secondary))',
                color: 'rgb(var(--text-accent))',
                borderColor: 'rgb(var(--border-default))',
              }}
            >
              Phase: {planData.phase}
            </span>
          )}
        </div>

        {/* Structured Steps Tracker */}
        {planData?.steps && planData.steps.length > 0 ? (
          <div className="space-y-3">
            <h3 className="text-xs font-bold tracking-wider uppercase opacity-70" style={{ color: 'rgb(var(--text-muted))' }}>
              Execution Steps
            </h3>
            <div
              className="border rounded-2xl divide-y overflow-hidden shadow-sm"
              style={{
                backgroundColor: 'rgb(var(--bg-secondary))',
                borderColor: 'rgb(var(--border-default))',
                divideColor: 'rgb(var(--border-default))',
              }}
            >
              {planData.steps.map((step, idx) => (
                <div key={idx} className="p-3.5 flex items-start justify-between space-x-4">
                  <div className="flex items-start space-x-3">
                    <div className="mt-0.5">{getStatusIcon(step.status)}</div>
                    <div>
                      <h4 className="text-xs font-semibold" style={{ color: 'rgb(var(--text-main))' }}>
                        {step.index}. {step.title}
                      </h4>
                      {step.command && (
                        <div
                          className="mt-1.5 font-mono text-[11px] px-2.5 py-1 rounded-lg border"
                          style={{
                            backgroundColor: 'rgb(var(--bg-primary))',
                            borderColor: 'rgb(var(--border-default))',
                            color: 'rgb(var(--text-accent))',
                          }}
                        >
                          $ {step.command}
                        </div>
                      )}
                    </div>
                  </div>
                  <span
                    className="text-[10px] font-mono uppercase px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: 'rgb(var(--bg-primary))',
                      borderColor: 'rgb(var(--border-default))',
                      color: 'rgb(var(--text-muted))',
                    }}
                  >
                    {step.status}
                  </span>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {/* Render Full Plan Markdown */}
        {planMarkdown ? (
          <div className="space-y-3">
            <h3 className="text-xs font-bold tracking-wider uppercase flex items-center space-x-1.5 opacity-70" style={{ color: 'rgb(var(--text-muted))' }}>
              <FileText className="w-3.5 h-3.5" />
              <span>Full Methodology Plan</span>
            </h3>
            <div
              className="border rounded-2xl p-6 markdown-body shadow-sm"
              style={{
                backgroundColor: 'rgb(var(--bg-secondary))',
                borderColor: 'rgb(var(--border-default))',
              }}
            >
              <ReactMarkdown>{planMarkdown}</ReactMarkdown>
            </div>
          </div>
        ) : !planData?.steps ? (
          <div
            className="text-center py-20 border border-dashed rounded-2xl space-y-2 opacity-60"
            style={{ borderColor: 'rgb(var(--border-default))' }}
          >
            <Compass className="w-8 h-8 mx-auto" style={{ color: 'rgb(var(--text-accent))' }} />
            <p className="text-sm font-medium" style={{ color: 'rgb(var(--text-main))' }}>No active plan mounted yet.</p>
            <p className="text-xs" style={{ color: 'rgb(var(--text-muted))' }}>Specify your target in the chat to generate the research and testing plan.</p>
          </div>
        ) : null}
      </div>
    </div>
  );
};
