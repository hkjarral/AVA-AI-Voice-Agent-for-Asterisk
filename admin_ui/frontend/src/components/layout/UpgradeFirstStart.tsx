import {useEffect, useState} from 'react';
import {Link} from 'react-router-dom';
import axios from 'axios';
import {Button} from '../ui/Button';

type Checklist = {required: boolean; title?: string; detail?: string; items?: {label: string; href: string}[]; help?: string};
export function UpgradeFirstStart() {
    const [check, setCheck] = useState<Checklist>();
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState('');
    useEffect(() => {let active = true; void Promise.resolve(axios.get('/api/system/upgrade-first-start')).then(response => {if (active) setCheck(response?.data);}).catch(() => {}); return () => {active = false;};}, []);
    if (!check?.required) return null;
    return <section role="note" aria-label="Upgrade checklist" className="mb-6 space-y-3 rounded-lg border border-warning/40 bg-warning/10 p-4">
        <h2 className="font-semibold">{check.title}</h2><p>{check.detail}</p>
        <ul className="flex flex-wrap gap-4">{check.items?.map(item => <li key={item.label}><Link className="underline" to={item.href}>{item.label}</Link></li>)}</ul>
        <a href={check.help} target="_blank" rel="noreferrer" className="block underline">Open the upgrade checklist and recovery steps</a>
        <Button loading={saving} onClick={() => {setSaving(true);setError('');void axios.post('/api/system/upgrade-first-start/acknowledge').then(response => setCheck(response.data)).catch(() => setError('Acknowledgement could not be saved. Try again.')).finally(() => setSaving(false));}}>Mark as checked</Button>
        {error && <p role="alert">{error}</p>}
    </section>;
}
