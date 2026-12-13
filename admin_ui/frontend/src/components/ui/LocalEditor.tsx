import { useEffect, useState, type Ref } from 'react';
import Editor, { type EditorProps } from '@monaco-editor/react';
import { TextArea } from './TextArea';

const loadLocalHighlight = () => import('./localMonaco');

interface Props extends Pick<EditorProps, 'defaultLanguage' | 'theme' | 'options' | 'onMount'> {
    loadHighlight?: () => Promise<unknown>;
    value: string;
    onChange: (value: string) => void;
    plainRef?: Ref<HTMLTextAreaElement>;
}

export function LocalEditor({ value, onChange, plainRef, loadHighlight = loadLocalHighlight, ...editor }: Props) {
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

    if (mode === 'highlighted') return <Editor {...editor} height="100%"
        value={value} onChange={next => onChange(next ?? '')}/>;

    return <div className="flex h-full flex-col">
        {mode === 'plain' && <p role="status" className="px-3 py-1 text-sm text-muted-foreground">Plain text editor</p>}
        <TextArea ref={plainRef} aria-label={editor.options?.ariaLabel} spellCheck={false} readOnly={editor.options?.readOnly} value={value}
            className="min-h-64 flex-1 resize-none rounded-none font-mono"
            onFocus={() => setMode('plain')}
            onChange={event => { setMode('plain'); onChange(event.target.value); }}/>
    </div>;
}
