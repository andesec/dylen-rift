import React, { useEffect, useRef, useState } from 'react';
import { DotsSixVertical, DotsSix } from '@phosphor-icons/react';

interface SplitWorkspaceProps {
  split: boolean;
  swapped: boolean;
  conversation: React.ReactNode;
  activity: React.ReactNode;
}

/** Resize the conversation with pointer capture or arrow keys in either panel order. */
export const SplitWorkspace: React.FC<SplitWorkspaceProps> = ({ split, swapped, conversation, activity }) => {
  const [conversationPercent, setConversationPercent] = useState(68);
  const [stacked, setStacked] = useState(() => window.matchMedia('(max-width: 1050px)').matches);
  const container = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const query = window.matchMedia('(max-width: 1050px)');
    const update = () => setStacked(query.matches);
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);

  /** Keep both panels usable at the ends of the drag range. */
  const resize = (percent: number) => setConversationPercent(Math.max(30, Math.min(80, percent)));
  const first = swapped ? 100 - conversationPercent : conversationPercent;
  const tracks = `${first}fr 8px ${100 - first}fr`;
  const style: React.CSSProperties = !split ? {} : stacked ? { gridTemplateRows: tracks } : { gridTemplateColumns: tracks };

  return (
    <div ref={container} className={`conversation-workspace ${split ? 'is-split' : ''} ${stacked ? 'is-stacked' : ''}`} style={style}>
      <div className="conversation-panel" style={{ order: split && swapped ? 2 : 0 }}>{conversation}</div>
      {split && <>
        <div
          className="workspace-divider"
          style={{ order: 1 }}
          role="separator"
          tabIndex={0}
          aria-label="Resize conversation panel"
          aria-orientation={stacked ? 'horizontal' : 'vertical'}
          aria-valuemin={30}
          aria-valuemax={80}
          aria-valuenow={Math.round(conversationPercent)}
          aria-valuetext={`Conversation ${Math.round(conversationPercent)} percent`}
          title="Drag to resize. Arrow keys adjust; double-click resets."
          onDoubleClick={() => setConversationPercent(68)}
          onPointerDown={(event) => {
            if (event.button !== 0) return;
            event.preventDefault();
            event.currentTarget.focus();
            event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={(event) => {
            if (!event.currentTarget.hasPointerCapture(event.pointerId) || !container.current) return;
            const bounds = container.current.getBoundingClientRect();
            const position = stacked ? event.clientY - bounds.top : event.clientX - bounds.left;
            const size = stacked ? bounds.height : bounds.width;
            if (size <= 8) return;
            const percent = (position - 4) / (size - 8) * 100;
            resize(swapped ? 100 - percent : percent);
          }}
          onPointerUp={(event) => {
            if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
          }}
          onKeyDown={(event) => {
            const decrease = stacked ? 'ArrowUp' : 'ArrowLeft';
            const increase = stacked ? 'ArrowDown' : 'ArrowRight';
            if (event.key === decrease || event.key === increase) {
              event.preventDefault();
              resize(conversationPercent + (event.key === increase ? 2 : -2) * (swapped ? -1 : 1));
            } else if (event.key === 'Home' || event.key === 'End') {
              event.preventDefault();
              resize(event.key === 'Home' ? 30 : 80);
            }
          }}
        >{stacked ? <DotsSix size={12} /> : <DotsSixVertical size={12} />}</div>
        <div className="activity-panel" style={{ order: swapped ? 0 : 2 }}>{activity}</div>
      </>}
    </div>
  );
};
