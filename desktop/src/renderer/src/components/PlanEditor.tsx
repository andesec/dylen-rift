import React, { useMemo, useState } from 'react';
import YAML from 'yaml';
import { CodeEditor } from './CodeEditor';
import { MarkdownContent } from './MarkdownContent';

interface PlanEditorProps {
  value: string;
  onChange: (value: string) => void;
}

/** Edit the structured plan while previewing its readable document. */
export const PlanEditor: React.FC<PlanEditorProps> = ({ value, onChange }) => {
  const [tab, setTab] = useState<'source' | 'view'>('source');
  const preview = useMemo(() => {
    try {
      const plan = YAML.parse(value);
      if (!plan || typeof plan !== 'object') return { error: 'Enter a YAML plan to preview it.' };
      if (Array.isArray(plan.automatic_methods)) {
        return { markdown: `# Engagement configuration\n\n- Permission mode: ${plan.permission_mode}\n- Automatic methods: ${plan.automatic_methods.join(', ')}\n- Paths requiring review: ${(plan.review_paths || []).join(', ') || 'none'}\n- Request limit: ${plan.max_auto_requests}; extension: ${plan.request_extension_size}\n- Response cap: ${plan.max_response_bytes} bytes; extension: ${plan.response_extension_size} bytes\n- Request body limit: ${plan.max_request_body_bytes} bytes\n- Maximum turns per objective: ${plan.max_turns_per_objective}\n- Minimum interval: ${plan.min_interval_seconds} seconds; concurrency: ${plan.max_concurrency}\n- Browser: ${plan.browser_enabled ? 'enabled' : 'disabled'}\n- Scripts: ${plan.scripts_enabled ? 'enabled with review' : 'disabled'}\n- Approved-host DNS lookup: ${plan.automatic_dns_lookup ? 'allowed' : 'disabled'}` };
      }
      const lines = [
        `# ${plan.title || 'Untitled plan'}`,
        plan.summary || '',
        '## Objective', plan.objective || '',
        '## Background', plan.background || '',
        '## Methodology', plan.methodology || '',
      ];
      if (Array.isArray(plan.assumptions) && plan.assumptions.length) lines.push('## Assumptions', ...plan.assumptions.map((item: string) => `- ${item}`));
      if (Array.isArray(plan.priority_refs) && plan.priority_refs.length) lines.push('## Initial priorities', 'These references guide the investigation order; they do not reduce framework coverage.', ...plan.priority_refs.map((item: string) => `- \`${item}\``));
      if (Array.isArray(plan.application_hypotheses) && plan.application_hypotheses.length) lines.push('## Application hypotheses', ...plan.application_hypotheses.map((item: string) => `- ${item}`));
      if (Array.isArray(plan.steps)) {
        lines.push('## Steps');
        for (const step of plan.steps) lines.push(`### ${step.ordinal || ''}. ${step.title || 'Step'}`, step.purpose || '', `Target: \`${step.http_url || step.target || 'unspecified'}\``, step.expected_info || '', step.command ? `Reviewed command: \`${step.command}\`` : '');
      }
      if (Array.isArray(plan.out_of_scope)) lines.push('## Out of scope', ...plan.out_of_scope.map((item: string) => `- ${item}`));
      if (Array.isArray(plan.references) && plan.references.length) lines.push('## References', ...plan.references.map((item: { label: string; url?: string }) => `- ${item.url ? `[${item.label}](${item.url})` : item.label}`));
      return { markdown: lines.join('\n\n') };
    } catch {
      return { error: 'The YAML cannot be previewed yet. Finish editing its structure.' };
    }
  }, [value]);

  return <div className="plan-editor">
    <div className="editor-tabs" role="tablist" aria-label="Plan editor view"><button type="button" role="tab" aria-selected={tab === 'source'} onClick={() => setTab('source')}>YAML source</button><button type="button" role="tab" aria-selected={tab === 'view'} onClick={() => setTab('view')}>Rendered view</button></div>
    {tab === 'source' ? <CodeEditor value={value} language="yaml" onChange={onChange} /> : <div className="plan-editor-preview markdown-body">{preview.error ? <p role="alert">{preview.error}</p> : <MarkdownContent>{preview.markdown || ''}</MarkdownContent>}</div>}
  </div>;
};
