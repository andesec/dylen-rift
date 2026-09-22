import React, { useState, useEffect } from 'react';
import { X, MagnifyingGlass as Search } from '@phosphor-icons/react';
import { ChoiceOption } from '../types';

interface SelectListModalProps {
  requestId: string | null;
  title: string;
  options: ChoiceOption[];
  onSelect: (requestId: string, key: string | null) => void;
}

/** Search and select a requested option without altering its response key. */
export const SelectListModal: React.FC<SelectListModalProps> = ({ requestId, title, options, onSelect }) => {
  const [filterText, setFilterText] = useState('');
  useEffect(() => { setFilterText(''); }, [requestId]);
  if (!requestId) return null;
  const query = filterText.trim().toLowerCase();
  const filtered = options.filter((option) => option.label.toLowerCase().includes(query) || option.key.toLowerCase().includes(query));

  return (
    <section className="selection-panel" aria-label={title || 'Select an option'}>
      <header><strong>{title || 'Select an option'}</strong><button type="button" className="icon-button" aria-label="Cancel selection" title="Cancel selection" onClick={() => onSelect(requestId, null)}><X size={16} /></button></header>
      {options.length > 4 && <label className="selection-search"><Search size={14} /><input type="search" aria-label="Filter options" placeholder="Find an option…" value={filterText} onChange={(event) => setFilterText(event.target.value)} /></label>}
      <div className="selection-options">
        {filtered.length ? filtered.map((option) => <button type="button" key={option.key} onClick={() => onSelect(requestId, option.key)}><span>{option.label}</span><small>{option.key}</small></button>) : <p className="popover-empty">No matching options.</p>}
      </div>
    </section>
  );
};

export default SelectListModal;
