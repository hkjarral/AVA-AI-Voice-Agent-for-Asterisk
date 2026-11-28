import { FormSelect } from '../ui/FormComponents';
import ReactMarkdown from 'react-markdown';
import manual from '../../content/tool-integration-setup.md?raw';

const [intro, ...entries] = manual.trim().split(/^## /m);
const checked = intro.split('\n').find(line => line.startsWith('Checked on'));
const sections = new Map(entries.map(entry => {
    const end = entry.indexOf('\n');
    return [entry.slice(0,end), entry.slice(end).trim()];
}));

export function ExternalToolSetupGuide({title,summary}: {title:string;summary?:string}) {
    const body = sections.get(title);
    if (!body) return null;
    return <details className="text-sm">
        <summary className="cursor-pointer font-medium">{summary??title}</summary>
        <div className="mt-2 space-y-3 [&_ol]:list-decimal [&_ol]:space-y-2 [&_ol]:pl-6">
            <p>{checked}</p>
            <ReactMarkdown>{body}</ReactMarkdown>
        </div>
    </details>;
}

const transports = [
    {value:'auto', label:'Auto (SMTP → Resend)'},
    {value:'smtp', label:'SMTP (local mail server)'},
    {value:'resend', label:'Resend (API)'},
];

export function EmailProviderSettings({provider, showGuide, onChange}: {provider?:string; showGuide:boolean; onChange:(next:string)=>void}) {
    const selected = provider || 'resend';
    const reference = selected.match(/^\$\{([A-Z_][A-Z0-9_]*)(?::-(?:smtp|resend|auto))?\}$/);
    const options = transports.some(item => item.value === selected) ? transports :
        [{value:selected, label:reference ? `From Environment (${reference[1]})` : 'Existing provider setting'}, ...transports];
    return <>
        <FormSelect label="Email Provider" options={options} value={selected} onChange={e => onChange(e.target.value)}
            tooltip="Auto selects SMTP when SMTP_HOST is set. Otherwise it uses the configured Resend key."/>
        {showGuide && <div className="space-y-2 md:col-span-2">
            {reference && <p className="text-sm">The mail transport is selected by the engine environment. Check <code>{reference[1]}</code> before choosing its setup guide.</p>}
            {selected === 'auto' && <p className="text-sm">Auto selects SMTP when SMTP_HOST is set. Otherwise it uses the configured Resend key.</p>}
            {selected !== 'resend' && <ExternalToolSetupGuide title="Set up SMTP email"/>}
            {selected !== 'smtp' && <ExternalToolSetupGuide title="Set up Resend email"/>}
        </div>}
    </>;
}
