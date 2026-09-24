import React, { useEffect, useState } from 'react';
import { CodeEditor } from './CodeEditor';
import { MarkdownContent } from './MarkdownContent';
import { WorkspaceFileSelection } from '../types';

interface EngagementFilesProps {
  files: string[];
  selected: WorkspaceFileSelection | null;
  discussion: { name: string; question: string; answer: string }[];
  error: string | null;
  onClose: () => void;
  onOpen: (name: string) => void;
  onSave: (name: string, content: string) => void;
  onAsk: (name: string, question: string) => void;
  onRun: (name: string) => void;
}

const languageFor = (name: string): 'python' | 'javascript' | 'typescript' | 'shell' | 'markdown' | 'yaml' | 'plain' => {
  if (name.endsWith('.py')) return 'python';
  if (name.endsWith('.js')) return 'javascript';
  if (name.endsWith('.ts')) return 'typescript';
  if (['.sh', '.bash', '.zsh'].some((extension) => name.endsWith(extension))) return 'shell';
  if (name.endsWith('.md')) return 'markdown';
  if (name.endsWith('.yaml') || name.endsWith('.yml')) return 'yaml';
  return 'plain';
};

/** One file viewer/editor plus a focused discussion about the selected file. */
export const EngagementFiles: React.FC<EngagementFilesProps> = ({ files, selected, discussion, error, onClose, onOpen, onSave, onAsk, onRun }) => {
  const [name, setName] = useState('');
  const [content, setContent] = useState('');
  const [question, setQuestion] = useState('');
  const [view, setView] = useState<'source' | 'preview'>('source');

  useEffect(() => {
    if (selected) { setName(selected.name); setContent(selected.content); setView('source'); }
  }, [selected]);

  const selectedImage = selected?.name === name ? selected.image_data_url : undefined;
  const markdown = !selectedImage && name.endsWith('.md');
  const canSave = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/.test(name) && !name.startsWith('.') && ['.py', '.sh', '.bash', '.zsh', '.js', '.ts', '.md', '.txt', '.json', '.yaml', '.yml'].some((extension) => name.endsWith(extension));

  return <div className="editor-backdrop" role="dialog" aria-modal="true" aria-label="Engagement files">
    <div className="files-panel">
      <header className="files-header"><div><h2>Engagement files</h2><p>Notes, scripts, and browser evidence saved only for this engagement. Script runs require review; their network requests are not scope-gated.</p></div><button type="button" onClick={onClose} aria-label="Close files">Close</button></header>
      {error && <p className="files-error" role="alert">{error}</p>}
      <div className="files-layout">
        <aside className="files-list" aria-label="Saved files"><button type="button" onClick={() => { setName(''); setContent(''); setView('source'); }}>+ New file</button>{files.map((file) => <button type="button" key={file} aria-current={file === name} onClick={() => onOpen(file)}>{file}</button>)}</aside>
        <div className="files-main">
          <div className="files-toolbar"><input aria-label="Filename" placeholder="analysis.py" value={name} readOnly={Boolean(selectedImage)} onChange={(event) => setName(event.target.value)} />{markdown && <div className="editor-tabs"><button type="button" aria-pressed={view === 'source'} onClick={() => setView('source')}>Markdown</button><button type="button" aria-pressed={view === 'preview'} onClick={() => setView('preview')}>View</button></div>}<button type="button" disabled={!canSave} onClick={() => onSave(name, content)}>Save file</button>{selected && !selectedImage && ['.py', '.sh', '.bash', '.zsh'].some((extension) => name.endsWith(extension)) && <button type="button" disabled={content !== selected.content || name !== selected.name} title={content !== selected.content ? 'Save changes before requesting a run' : undefined} onClick={() => onRun(name)}>Request run</button>}</div>
          {selectedImage ? <div className="files-image-preview"><img src={selectedImage} alt={`Saved browser screenshot ${name}`} /></div> : markdown && view === 'preview' ? <div className="files-preview markdown-body"><MarkdownContent>{content}</MarkdownContent></div> : <CodeEditor value={content} language={languageFor(name)} onChange={setContent} />}
        </div>
        <section className="files-chat" aria-label="Ask about this file"><h3>Ask about this file</h3><p>{selectedImage ? 'Ask about visible page content, controls, or errors.' : 'Ask how the file works or why a step matters.'}</p><div className="files-chat-history">{discussion.filter((item) => item.name === name).map((item, index) => <div className="files-answer markdown-body" key={`${name}-${index}`}><strong>You: {item.question}</strong><MarkdownContent>{item.answer}</MarkdownContent></div>)}</div><textarea aria-label="Question about file" value={question} onChange={(event) => setQuestion(event.target.value)} placeholder={selectedImage ? 'What is visible in this screenshot?' : 'What does this script check?'} /><button type="button" disabled={!selected || selected.name !== name || selected.content !== content || !question.trim()} onClick={() => { onAsk(name, question.trim()); setQuestion(''); }}>Ask</button></section>
      </div>
    </div>
  </div>;
};
