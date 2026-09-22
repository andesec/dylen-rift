import React from 'react';
import { ListChecks as CheckSquare2, ArrowRight } from '@phosphor-icons/react';

interface CoverageMatrixProps {
  summary?: string;
  onViewStatus: () => void;
}

/** Display reported coverage only; the renderer receives no per-test matrix yet. */
export const CoverageMatrix: React.FC<CoverageMatrixProps> = ({ summary, onViewStatus }) => (
  <section className="coverage-page">
    <div className="eyebrow"><CheckSquare2 size={16} />Engagement coverage</div>
    <h1>Know what’s been tested.</h1>
    <p className="coverage-intro">Review the coverage reported for this engagement alongside the conversation and evidence.</p>
    <div className="coverage-summary"><span className="eyebrow">Reported coverage</span>{summary ? <p className="whitespace-pre-wrap">{summary}</p> : <><h2>No coverage reported yet</h2><p>Start with a target and a plan. Coverage reflects the tests recorded during your engagement.</p></>}</div>
    <p className="coverage-detail">Detailed test-by-test coverage is not available in this view.</p>
    <button type="button" className="quiet-button" onClick={onViewStatus}>Review status in conversation<ArrowRight size={15} /></button>
  </section>
);
