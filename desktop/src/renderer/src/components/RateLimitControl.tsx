import React, { useState } from 'react';
import type { RatePeriod, RequestBudgetView, TerminalPendingExceptionView, TerminalQueueView, TerminalRateView, TerminalWorkspaceView } from '../types';

interface RateLimitControlProps {
  rate: TerminalRateView | null;
  budget: RequestBudgetView;
  suspended: boolean;
  waiting: TerminalWorkspaceView['waiting'];
  queue: TerminalQueueView | null;
  pendingException: TerminalPendingExceptionView | null;
  onReviewRate: (count: string, per: RatePeriod) => void;
}

const PERIODS: readonly RatePeriod[] = ['second', 'minute'];

/** Keep rate editing primary and request accounting available on demand. */
export const RateLimitControl: React.FC<RateLimitControlProps> = ({ rate, budget, suspended, waiting, queue, pendingException, onReviewRate }) => {
  const [count, setCount] = useState(rate?.count ?? '');
  const [per, setPer] = useState<RatePeriod>(rate?.per ?? 'minute');
  const [draftSource, setDraftSource] = useState(rate ? `${rate.count}/${rate.per}` : '');
  const supplied = rate ? `${rate.count}/${rate.per}` : '';
  if (supplied !== draftSource) {
    setDraftSource(supplied);
    setCount(rate?.count ?? '');
    setPer(rate?.per ?? 'minute');
  }

  const reviewPending = waiting === 'policy_apply';
  const hasEngagement = rate !== null || budget.state === 'ready';

  return (
    <section className="rate-control" aria-label="Engagement request rate">
      {!hasEngagement ? (
        <p className="rate-control-empty">Open or resume an engagement to set its request rate.</p>
      ) : (
      <>
      <form
        className="rate-control-form"
        onSubmit={(event) => {
          event.preventDefault();
          onReviewRate(count, per);
        }}
      >
        <div className="rate-control-heading"><strong>Rate limit</strong>{rate && <span>Current: {rate.label}</span>}</div>
        <div className="rate-control-pair">
          <span>Allow</span>
          <input id="rate-count" aria-label="Request count" value={count} inputMode="decimal" autoComplete="off" spellCheck={false} onChange={(event) => setCount(event.target.value)} />
          <span>requests per</span>
          <select id="rate-period" aria-label="Rate period" value={per} onChange={(event) => setPer(event.target.value === 'second' ? 'second' : 'minute')}>
            {PERIODS.map((period) => <option key={period} value={period}>{period}</option>)}
          </select>
        </div>
        <div className="rate-control-actions"><span>Applies after your confirmation.</span><button type="submit" disabled={reviewPending} title={reviewPending ? 'A rate review is already waiting for confirmation.' : 'Review this request rate before applying it.'}>{reviewPending ? 'Awaiting confirmation…' : 'Review change'}</button></div>
      </form>
      {reviewPending && <p className="rate-control-notice" role="status">Confirm or cancel the rate change in the confirmation dialog.</p>}
      {suspended && <p className="rate-control-notice" role="status">Target actions are paused.</p>}
      <details className="rate-control-details">
        <summary><span>Request usage</span><span className="rate-control-remaining">{budget.state === 'ready' ? `${budget.remaining} of ${budget.limit} remaining` : 'Unavailable'}</span></summary>
        {budget.state !== 'ready' ? <p>{budget.label}</p> : <dl className="rate-control-budget">
          <div><dt>Limit</dt><dd>{budget.limit}</dd></div>
          <div><dt>Used</dt><dd>{budget.used}</dd></div>
          <div><dt>Sent</dt><dd>{budget.sent}</dd></div>
          <div><dt>Confirmed</dt><dd>{budget.confirmed}</dd></div>
          <div><dt>Reserved</dt><dd>{budget.reserved}</dd></div>
          <div><dt>Uncertain</dt><dd>{budget.uncertain}</dd></div>
          {queue && <div><dt>Queue</dt><dd>{queue.queued} queued · {queue.active} active</dd></div>}
        </dl>}
      </details>
      {pendingException && (
        <div className="rate-control-exception" role="status">
          <strong>Rate cap suspended for this run.</strong>{' '}
          <span>Destinations: {pendingException.destinations.length ? pendingException.destinations.join(', ') : 'none listed'} · Protocols: {pendingException.protocols.length ? pendingException.protocols.join(', ') : 'none listed'} · Ports: {pendingException.ports.length ? pendingException.ports.join(', ') : 'none listed'}</span>{' '}
          <span>Waived: {pendingException.waivedControls.length ? pendingException.waivedControls.join(', ') : 'rate only'}. Ordinary traffic stays paused; normal pacing resumes after.</span>
        </div>
      )}
      </>
      )}
    </section>
  );
};
