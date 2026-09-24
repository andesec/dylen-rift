import React, { useMemo, useState } from 'react';
import { ListChecks as CheckSquare2, ArrowRight } from '@phosphor-icons/react';

interface CoverageRow {
  ref: string;
  title: string;
  category: string;
  status: string;
  notes: string;
  evidence_id: number | null;
}

interface CoverageMatrixProps {
  summary?: string;
  rows: CoverageRow[];
  onViewStatus: () => void;
}

const STATUSES = ['all', 'pass', 'fail', 'pending', 'na', 'skipped', 'blocked', 'error'];

/** Show every in-scope catalog item, including tests that remain unresolved. */
export const CoverageMatrix: React.FC<CoverageMatrixProps> = ({ summary, rows, onViewStatus }) => {
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const counts = useMemo(() => Object.fromEntries(STATUSES.map((status) => [status, status === 'all' ? rows.length : rows.filter((row) => row.status === status).length])), [rows]);
  const visible = useMemo(() => rows.filter((row) => (filter === 'all' || row.status === filter) && `${row.ref} ${row.title} ${row.category} ${row.notes}`.toLowerCase().includes(query.toLowerCase())), [rows, filter, query]);

  return <section className="coverage-page">
    <div className="eyebrow"><CheckSquare2 size={16} />Engagement coverage</div>
    <h1>What has been tested</h1>
    <p className="coverage-intro">Every in-scope framework item remains visible. Unresolved work and failures stay distinct from operator skips.</p>
    {rows.length === 0 ? <div className="coverage-summary"><h2>No testing plan approved yet</h2><p>Approve a plan to see its complete framework coverage here.</p><button type="button" className="quiet-button" onClick={onViewStatus}>Review status<ArrowRight size={15} /></button></div> : <>
      <div className="coverage-filters" role="group" aria-label="Filter coverage status">{STATUSES.map((status) => <button type="button" key={status} aria-pressed={filter === status} onClick={() => setFilter(status)}>{status === 'pending' ? 'Unresolved' : status === 'fail' ? 'Finding' : status === 'pass' ? 'Clean' : status}<span>{counts[status]}</span></button>)}</div>
      <label className="coverage-search">Find a test<input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Reference, title, category, or note" /></label>
      <div className="coverage-table-wrap"><table className="coverage-table"><thead><tr><th>Reference</th><th>Test</th><th>Status</th><th>Evidence and notes</th></tr></thead><tbody>{visible.map((row) => <tr key={row.ref}><td><code>{row.ref}</code></td><td><strong>{row.title}</strong><small>{row.category}</small></td><td><span className={`coverage-status coverage-${row.status}`}>{row.status === 'pending' ? 'Unresolved' : row.status}</span></td><td>{row.evidence_id != null && <div className="coverage-evidence">Evidence #{row.evidence_id}</div>}<div className="coverage-note">{row.notes || 'No observation recorded'}</div></td></tr>)}</tbody></table>{visible.length === 0 && <p className="coverage-empty">No tests match this filter.</p>}</div>
    </>}
    {summary && <p className="coverage-detail">{summary}</p>}
  </section>;
};
