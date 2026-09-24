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
        return { markdown: `# Engagement discovery policy\n\n- Methods: ${plan.automatic_methods.join(', ')}\n- Requests: ${plan.max_auto_requests}\n- Minimum interval: ${plan.min_interval_seconds} seconds\n- Concurrency: ${plan.max_concurrency}\n- Response cap: ${plan.max_response_bytes} bytes\n- Standard paths: ${(plan.standard_paths || []).join(', ')}\n- Extra exact paths: ${(plan.additional_get_paths || []).join(', ') || 'none'}\n- Observed HTML paths: ${plan.allow_observed_html_paths ? 'allowed' : 'disabled'}\n- Approved-host DNS lookup: ${plan.automatic_dns_lookup ? 'allowed' : 'disabled'}` };
      }
      const lines = [
        `# ${plan.title || 'Untitled plan'}`,
        plan.summary || '',
        '## Objective', plan.objective || '',
        '## Background', plan.background || '',
        '## Methodology', plan.methodology || '',
      ];
      if (Array.isArray(plan.assumptions) && plan.assumptions.length) lines.push('## Assumptions', ...plan.assumptions.map((item: string) => `- ${item}`));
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
