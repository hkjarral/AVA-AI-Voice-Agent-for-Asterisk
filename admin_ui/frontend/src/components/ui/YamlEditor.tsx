import { LocalEditor } from './LocalEditor';

interface Props {
    loadHighlight?: () => Promise<unknown>;
    value: string;
    readOnly: boolean;
    onChange: (value: string) => void;
}

export function YamlEditor({ value, readOnly, onChange, loadHighlight }: Props) {
    return <LocalEditor defaultLanguage="yaml" loadHighlight={loadHighlight}
        theme={document.documentElement.classList.contains('dark') ? 'vs-dark' : 'vs'}
        value={value} onChange={onChange}
        options={{ ariaLabel: 'YAML editor', readOnly, minimap: {enabled: false}, fontSize: 14, scrollBeyondLastLine: false, wordWrap: 'on' }}/>;
}
