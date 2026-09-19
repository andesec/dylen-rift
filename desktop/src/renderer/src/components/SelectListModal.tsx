import React, { useState, useEffect } from 'react';
import { ListFilter, X, Search } from 'lucide-react';
import { ChoiceOption } from '../types';

interface SelectListModalProps {
  requestId: string | null;
  title: string;
  options: ChoiceOption[];
  onSelect: (requestId: string, key: string | null) => void;
}

export const SelectListModal: React.FC<SelectListModalProps> = ({
  requestId,
  title,
  options,
  onSelect,
}) => {
  const [filterText, setFilterText] = useState('');

  useEffect(() => {
    setFilterText('');
  }, [requestId]);

  if (!requestId) return null;

  const filtered = options.filter(
    (o) =>
      o.label.toLowerCase().includes(filterText.toLowerCase()) ||
      o.key.toLowerCase().includes(filterText.toLowerCase())
  );

  return (
    <div className="w-full mb-3 animate-in fade-in slide-in-from-bottom-2 duration-150">
      <div
        className="rounded-2xl border shadow-xl overflow-hidden flex flex-col max-h-64 transition-all"
        style={{
          backgroundColor: 'rgb(var(--bg-secondary))',
          borderColor: 'rgb(var(--border-default))',
        }}
      >
        {/* Header */}
        <div
          className="px-4 py-3 border-b flex items-center justify-between"
          style={{
            borderColor: 'rgb(var(--border-default))',
            backgroundColor: 'rgb(var(--bg-primary))',
          }}
        >
          <div className="flex items-center space-x-2">
            <ListFilter className="w-4 h-4" style={{ color: 'rgb(var(--text-accent))' }} />
            <span className="font-semibold text-xs" style={{ color: 'rgb(var(--text-main))' }}>
              {title || 'Select Option'}
            </span>
            <span className="text-[10px] opacity-50 font-mono" style={{ color: 'rgb(var(--text-muted))' }}>
              ({filtered.length} available)
            </span>
          </div>

          <button
            type="button"
            onClick={() => onSelect(requestId, null)}
            className="p-1 rounded-lg hover:bg-white/10 transition-colors cursor-pointer"
            style={{ color: 'rgb(var(--text-muted))' }}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Quick Search */}
        {options.length > 4 && (
          <div className="px-3 pt-2 pb-1">
            <div
              className="flex items-center space-x-2 px-2.5 py-1.5 rounded-xl border text-xs"
              style={{
                backgroundColor: 'rgb(var(--bg-primary))',
                borderColor: 'rgb(var(--border-default))',
                color: 'rgb(var(--text-main))',
              }}
            >
              <Search className="w-3.5 h-3.5 opacity-50" />
              <input
                type="text"
                value={filterText}
                onChange={(e) => setFilterText(e.target.value)}
                placeholder="Filter options..."
                className="bg-transparent outline-none w-full text-xs font-sans"
                style={{ color: 'rgb(var(--text-main))' }}
              />
            </div>
          </div>
        )}

        {/* Options List */}
        <div className="p-2 overflow-y-auto space-y-1 flex-1 max-h-48">
          {filtered.length === 0 ? (
            <div className="text-center py-4 text-xs opacity-50" style={{ color: 'rgb(var(--text-muted))' }}>
              No matching options found.
            </div>
          ) : (
            filtered.map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => onSelect(requestId, opt.key)}
                className="w-full text-left px-3 py-2 rounded-xl text-xs font-medium transition-all flex items-center justify-between hover:opacity-95 active:scale-98 cursor-pointer group"
                style={{
                  backgroundColor: 'rgb(var(--bg-tertiary))',
                  color: 'rgb(var(--text-main))',
                  border: '1px solid rgb(var(--border-default))',
                }}
              >
                <span className="truncate flex-1">{opt.label}</span>
                <span
                  className="font-mono text-[10px] px-2 py-0.5 rounded opacity-70 ml-2 flex-shrink-0"
                  style={{
                    backgroundColor: 'rgb(var(--bg-primary))',
                    color: 'rgb(var(--text-accent))',
                  }}
                >
                  {opt.key}
                </span>
              </button>
            ))
          )}
        </div>
      </div>
    </div>
  );
};
export default SelectListModal;
