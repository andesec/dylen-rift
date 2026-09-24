import React, { useEffect, useRef, useState } from 'react';
import { Compartment, EditorState } from '@codemirror/state';
import { EditorView, basicSetup } from 'codemirror';
import { yaml } from '@codemirror/lang-yaml';
import { markdown } from '@codemirror/lang-markdown';
import { python } from '@codemirror/lang-python';
import { javascript } from '@codemirror/lang-javascript';
import { html } from '@codemirror/lang-html';
import { HighlightStyle, StreamLanguage, syntaxHighlighting } from '@codemirror/language';
import { shell } from '@codemirror/legacy-modes/mode/shell';
import { tags } from '@lezer/highlight';
import { ArrowBendDownRight } from '@phosphor-icons/react';

const softHighlight = HighlightStyle.define([
  { tag: tags.string, color: 'rgb(var(--code-string))' },
  { tag: tags.keyword, color: 'rgb(var(--code-keyword))' },
  { tag: tags.number, color: 'rgb(var(--code-number))' },
  { tag: tags.comment, color: 'rgb(var(--text-muted))', fontStyle: 'italic' },
  { tag: tags.variableName, color: 'rgb(var(--code-variable))' },
]);

interface CodeEditorProps {
  value: string;
  language: 'yaml' | 'markdown' | 'python' | 'javascript' | 'typescript' | 'html' | 'shell' | 'plain';
  onChange?: (value: string) => void;
  readOnly?: boolean;
}

/** CodeMirror 6 source editor with a stable document across React renders. */
export const CodeEditor: React.FC<CodeEditorProps> = ({ value, language, onChange, readOnly = false }) => {
  const host = useRef<HTMLDivElement>(null);
  const editor = useRef<EditorView | null>(null);
  const onChangeRef = useRef(onChange);
  const wrapCompartment = useRef(new Compartment());
  const [wrap, setWrap] = useState(true);

  useEffect(() => { onChangeRef.current = onChange; }, [onChange]);

  useEffect(() => {
    if (!host.current) return;
    const view = new EditorView({
      doc: value,
      parent: host.current,
      extensions: [
        basicSetup,
        language === 'yaml' ? yaml() : language === 'markdown' ? markdown() : language === 'python' ? python() : language === 'javascript' ? javascript() : language === 'typescript' ? javascript({ typescript: true }) : language === 'html' ? html() : language === 'shell' ? StreamLanguage.define(shell) : [],
        syntaxHighlighting(softHighlight),
        wrapCompartment.current.of(wrap ? EditorView.lineWrapping : []),
        EditorState.readOnly.of(readOnly),
        EditorView.updateListener.of((update) => {
          if (update.docChanged && !readOnly) onChangeRef.current?.(update.state.doc.toString());
        }),
      ],
    });
    editor.current = view;
    return () => { view.destroy(); editor.current = null; };
  }, [language, readOnly]);

  useEffect(() => {
    editor.current?.dispatch({ effects: wrapCompartment.current.reconfigure(wrap ? EditorView.lineWrapping : []) });
  }, [wrap]);

  useEffect(() => {
    const view = editor.current;
    if (!view || view.state.doc.toString() === value) return;
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value } });
  }, [value]);

  return <div className="code-editor" aria-label={`${language.toUpperCase()} source`}>
    <div className="code-editor-toolbar"><button type="button" aria-pressed={wrap} aria-label="Wrap lines" title={wrap ? 'Turn line wrapping off' : 'Turn line wrapping on'} onClick={() => setWrap(!wrap)}><ArrowBendDownRight size={15} aria-hidden="true" /></button></div>
    <div className="code-editor-host" ref={host} />
  </div>;
};
