import React, { useEffect, useId, useRef, useState } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

interface MarkdownContentProps {
  children: string;
}

type MermaidTheme = 'dark' | 'neutral';

/** Render one Mermaid code block with the active application theme. */
const MermaidDiagram: React.FC<{ chart: string }> = ({ chart }) => {
  const reactId = useId();
  const revision = useRef(0);
  const [svg, setSvg] = useState('');
  const [failed, setFailed] = useState(false);
  const [theme, setTheme] = useState<MermaidTheme>(
    () => document.documentElement.dataset.theme === 'dark' ? 'dark' : 'neutral',
  );

  useEffect(() => {
    const observer = new MutationObserver(() => {
      setTheme(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'neutral');
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    let cancelled = false;
    const diagramId = `mermaid-${reactId.replace(/[^a-zA-Z0-9_-]/g, '')}-${++revision.current}`;
    setSvg('');
    setFailed(false);

    void import('mermaid')
      .then(async ({ default: mermaid }) => {
        mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme });
        const rendered = await mermaid.render(diagramId, chart);
        if (!cancelled) setSvg(rendered.svg);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
        console.error('[markdown] Mermaid diagram rendering failed');
      });

    return () => {
      cancelled = true;
    };
  }, [chart, reactId, theme]);

  if (failed) {
    return (
      <div className="mermaid-error" role="alert">
        <p>This diagram could not be rendered.</p>
        <pre><code>{chart}</code></pre>
      </div>
    );
  }
  if (!svg) return <div className="mermaid-loading" role="status">Rendering diagram…</div>;

  const orientation = /^\s*(?:flowchart|graph)\s+(?:LR|RL)\b/im.test(chart) ? 'is-horizontal' : 'is-vertical';
  return (
    <figure className={`mermaid-diagram ${orientation}`} aria-label="Plan flow diagram">
      <div className="mermaid-canvas" dangerouslySetInnerHTML={{ __html: svg }} />
    </figure>
  );
};

const MARKDOWN_COMPONENTS: Components = {
  pre({ children }) {
    const child = React.Children.toArray(children)[0];
    if (
      React.isValidElement<{ className?: string; children?: React.ReactNode }>(child)
      && child.props.className?.split(' ').includes('language-mermaid')
    ) {
      return <MermaidDiagram chart={String(child.props.children).replace(/\n$/, '')} />;
    }
    return <pre>{children}</pre>;
  },
};
const REMARK_PLUGINS = [remarkGfm];

/** Render generated Markdown with GFM tables and Mermaid diagrams. */
export const MarkdownContent: React.FC<MarkdownContentProps> = ({ children }) => (
  <ReactMarkdown remarkPlugins={REMARK_PLUGINS} components={MARKDOWN_COMPONENTS}>{children}</ReactMarkdown>
);
