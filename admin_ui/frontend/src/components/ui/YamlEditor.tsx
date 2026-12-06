import { useEffect, useState } from 'react';
import Editor from '@monaco-editor/react';
import { TextArea } from './TextArea';

const loadLocalHighlight = () => import('./yamlHighlight');

interface Props {
    loadHighlight?: () => Promise<unknown>;
    value: string;
    readOnly: boolean;
    onChange: (value: string) => void;
}

export function YamlEditor({ value, readOnly, onChange, loadHighlight = loadLocalHighlight }: Props) {
    const [mode, setMode] = useState<'starting' | 'highlighted' | 'plain'>('starting');
    useEffect(() => {
        let active = true;
        const change = (next: 'plain' | 'highlighted') => {
            if (active) setMode(current => current === 'starting' ? next : current);
        };
        const timer = window.setTimeout(() => change('plain'), 4000);
        // Resolve the local language bundle before mounting the rich editor.
        loadHighlight().then(() => change('highlighted'), () => change('plain'));
        return () => { active = false; window.clearTimeout(timer); };
    }, [loadHighlight]);

    if (mode === 'highlighted') return <Editor height="100%" defaultLanguage="yaml"
        theme={document.documentElement.classList.contains('dark') ? 'vs-dark' : 'vs'}
        value={value} onChange={next => onChange(next ?? '')}
        options={{ ariaLabel: 'YAML editor', readOnly, minimap: {enabled: false}, fontSize: 14, scrollBeyondLastLine: false, wordWrap: 'on' }}/>;

    return <div className="flex h-full flex-col">
        {mode === 'plain' && <p role="status" className="px-3 py-1 text-sm text-muted-foreground">Plain text editor</p>}
        <TextArea aria-label="YAML editor" spellCheck={false} readOnly={readOnly} value={value}
            className="min-h-64 flex-1 resize-none rounded-none font-mono"
            onFocus={() => setMode('plain')}
            onChange={event => { setMode('plain'); onChange(event.target.value); }}/>
    </div>;
}
