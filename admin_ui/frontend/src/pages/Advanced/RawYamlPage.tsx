import React, { useEffect, useState, useRef } from 'react';
import { YamlEditor } from '../../components/ui/YamlEditor';
import ReactMarkdown from 'react-markdown';
import backupGuide from '../../content/configuration-backup.md?raw';
import axios from 'axios';
import { toast } from 'sonner';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { loadConfigYaml } from '../../utils/configCache';
import { Modal } from '../../components/ui/Modal';
import { AlertCircle, Download, Upload } from 'lucide-react';

import {Button} from '../../components/ui/Button';
import {PageHeader} from '../../components/ui/PageHeader';
import {SaveBar} from '../../components/ui/SaveBar';
import {TextInput} from '../../components/ui/TextInput';
import {useSettingsForm} from '../../hooks/useSettingsForm';
import {settingsSaveResult} from '../../hooks/settingsSaveResult';

function yamlLocation(detail: unknown): string {
    const match = typeof detail === 'string' && detail.match(/\bat line (\d+), column (\d+)\b/i);
    return match ? ` at line ${match[1]}, column ${match[2]}` : '';
}

type OverrideRepair = {revision: string, content: string, partial: boolean};

type YamlDraft = {
    content: string;
    mode: 'ready' | 'blocked' | 'offer' | 'repair';
    message?: string;
    repair?: OverrideRepair;
    policyBase?: unknown;
};

async function readYaml(): Promise<YamlDraft> {
    const guidance = 'Repair the configuration file on the server, then reload.';
    try {
        const result = await loadConfigYaml(true);
        if (!result.yamlError) return {mode: 'ready', content: result.content, policyBase: result.config?.caller_verification};
        const {line, column} = result.yamlError;
        const location = Number.isInteger(line) && Number.isInteger(column) ? ` at line ${line}, column ${column}` : '';
        return {mode: 'blocked', content: '', message: `Invalid YAML${location}. ${guidance}`};
    } catch (err) {
        const response = (err as {response?: {status?: number; data?: {detail?: unknown}}})?.response;
        const detail = response?.data?.detail;
        if (response?.status === 400 && detail && typeof detail === 'object' && 'repair' in detail) {
            const offer = detail.repair as Partial<OverrideRepair> | null;
            if (offer && typeof offer.revision === 'string' && typeof offer.content === 'string' && typeof offer.partial === 'boolean') {
                return {mode: 'offer', content: '', repair: {revision:offer.revision,content:offer.content,partial:offer.partial},
                    message: `Invalid YAML${yamlLocation('message' in detail ? detail.message : null)} in ai-agent.local.yaml.`};
            }
        }
        const message = response?.status === 400
            ? `Invalid YAML${yamlLocation(detail)}. ${typeof detail === 'string' && detail.includes('shipped config/ai-agent.yaml')
                ? 'Repair config/ai-agent.yaml on the server, then reload.' : guidance}`
            : 'Failed to load configuration. Reload to try again.';
        return {mode:'blocked',content:'',message};
    }
}

const RawYamlPage = () => {
    const {confirm} = useConfirmDialog();
    const [importing,setImporting] = useState(false);
    const [conflict,setConflict] = useState(false);
    const accepted = useRef<YamlDraft | null>(null);
    const [pendingImport, setPendingImport] = useState<File | null>(null);
    const [exportOpen, setExportOpen] = useState(false);
    const canSubmit = (draft:YamlDraft) => !importing && !exportOpen && !pendingImport && !conflict &&
        (draft.mode==='ready' || draft.mode==='repair') && Boolean(draft.content.trim());
    const form = useSettingsForm<YamlDraft>({
        load: readYaml,
        canSave: canSubmit,
        beforeSave: async draft => draft.mode !== 'repair' || await confirm({
            title: 'Replace the damaged override?',
            description: 'This saves the displayed settings as ai-agent.local.yaml. Omitted overrides revert to the base configuration. A copy of the damaged file is kept on the server.',
            confirmText: 'Replace override', variant: 'destructive',
        }),
        save: async draft => {
            try {
                const body = draft.mode === 'repair' && draft.repair
                    ? {content:draft.content, repair_revision:draft.repair.revision} : {
                        content: draft.content,
                        ...(draft.policyBase !== undefined || draft.content.includes('caller_verification')
                            ? {caller_policy_base: draft.policyBase === undefined ? {} : draft.policyBase} : {}),
                    };
                const response = await axios.post('/api/config/yaml', body);
                // Read back the masked operator view before accepting the new baseline.
                accepted.current = await readYaml();
                return settingsSaveResult(response.data ?? {});
            } catch (error) {
                const response = (error as {response?:{status?:number;data?:{detail?:unknown}}}).response;
                const detail = response?.data?.detail;
                if (response?.status === 409 && (draft.mode === 'repair' ||
                    detail === 'Caller verification changed. Reload settings before saving.')) setConflict(true);
                const message = typeof detail === 'string' && detail ? detail : 'Failed to save configuration';
                toast.error(message);
                throw new Error(message);
            }
        },
        acceptedValue: submitted => accepted.current ?? submitted,
        invalidate: ['providers','pipelines','tools','agents','changes','home'],
    });
    const draft = form.value;
    const repair = draft?.repair;
    const repairing = draft?.mode === 'repair';
    const editable = draft?.mode === 'ready' || repairing;
    const saving = form.saving || importing;
    const [restored, setRestored] = useState(() => sessionStorage.getItem('ava.knowledge-restore-handoff') === 'yes');
    type VaultSize = {present:boolean; note_count:number; total_bytes:number; max_bytes:number; max_notes:number; over_limit:boolean};
    const [vaultSize,setVaultSize] = useState<VaultSize|null>(null);
    const [vaultUnavailable,setVaultUnavailable] = useState(false);
    const [includeKnowledge,setIncludeKnowledge] = useState(true);
    useEffect(()=>{
        if(!exportOpen)return;
        let active=true;
        setVaultSize(null); setVaultUnavailable(false); setIncludeKnowledge(true);
        axios.get<VaultSize>('/api/config/export/knowledge-summary')
            .then(response=>{if(active)setVaultSize(response.data);})
            .catch(()=>{if(active)setVaultUnavailable(true);});
        return ()=>{active=false;};
    },[exportOpen]);
    const knowledgeBlocked = includeKnowledge && (!vaultSize || vaultSize.over_limit);
    const dataSize = (bytes:number) => bytes < 1024 ? bytes+' bytes'
        : bytes < 1024*1024 ? Number((bytes/1024).toFixed(1))+' KiB' : Number((bytes/(1024*1024)).toFixed(1))+' MiB';
    const [exportIncludeSecrets, setExportIncludeSecrets] = useState(false);
    const [exportPassword, setExportPassword] = useState('');
    const [exportError, setExportError] = useState('');
    const [exporting, setExporting] = useState(false);
    const closeExport = () => {
        setExportOpen(false);
        setExportPassword('');
        setExportError('');
        setExportIncludeSecrets(false);
    };

    const downloadBackup = async (event: React.FormEvent) => {
        event.preventDefault();
        if (exporting || !exportPassword || knowledgeBlocked) return;
        setExporting(true);
        setExportError('');
        try {
            const response = await axios.post('/api/config/export', {password: exportPassword}, {
                params: {include_secrets: exportIncludeSecrets, ...(!includeKnowledge && {include_knowledge:false})}, responseType: 'blob',
            });
            const url = URL.createObjectURL(response.data);
            const link = document.createElement('a');
            link.href = url;
            link.download = `config-backup-${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}.zip`;
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 0);
            closeExport();
            const agentsStatus = response.headers?.['x-ava-agents-snapshot'];
            if (agentsStatus === 'included') {
                toast.success('Configuration exported with Agents snapshot.');
            } else if (agentsStatus === 'absent') {
                toast.warning('Configuration export downloaded. Agents are not included because no database was found. Check the configured Agents database path.');
            } else {
                toast.warning('Configuration export downloaded. Agents backup status is unavailable; verify the archive contents before relying on it.');
            }
        } catch (error) {
            const response = (error as {response?: {status: number, headers?: Record<string, string>}}).response;
            const status = response?.status;
            const agentsFailed = response?.headers?.['x-ava-agents-snapshot'] === 'failed';
            setExportError(status === 401 ? 'Incorrect current password. Try again.'
                : response?.headers?.['x-ava-backup-error'] === 'knowledge_unavailable' ? 'The knowledge vault is unavailable or changed. Review Knowledge and retry.'
                : status === 413 ? 'The knowledge vault exceeds the backup size or note limit.'
                : status === 409 ? 'Remove copied AVA credentials from exportable configuration before downloading.'
                : status === 429 ? 'Too many failed attempts. Try again after the lockout expires.'
                : agentsFailed ? 'Agents backup failed. No backup was downloaded. Check database access and integrity, then retry.'
                : 'The backup could not be downloaded. Try again.');
            setExportPassword('');
        } finally {
            setExporting(false);
        }
    };

    const fileInputRef = useRef<HTMLInputElement>(null);

    const handleImport = async (event: React.ChangeEvent<HTMLInputElement>) => {
        const file = event.target.files?.[0];
        if (!file) return;

        const confirmed = await confirm({
            title: 'Import Configuration?',
            description: 'This will overwrite the configuration files in the ZIP. If it includes operator accounts, it also replaces named accounts and scoped API tokens, ends named sessions and re-issues service credentials. The host recovery login stays available. This import does not restore agents. The backup may contain an agent database snapshot. Agent text migration uses the database installed on this host.',
            confirmText: 'Import',
            variant: 'destructive'
        });
        if (!confirmed) {
            if (fileInputRef.current) fileInputRef.current.value = '';
            return;
        }

        await restoreArchive(file);
    };

    const [importPassword, setImportPassword] = useState('');
    const [importError, setImportError] = useState('');
    const closeImport = () => {setPendingImport(null);setImportPassword('');setImportError('');};
    const restoreArchive = async (file: File, password?: string) => {
        const formData = new FormData();
        formData.append('file', file);
        if (password) formData.append('password',password);
        setImporting(true);
        try {
            const {data} = await axios.post('/api/config/import', formData, {headers: {'Content-Type': 'multipart/form-data'}});
            closeImport();
            if(data?.knowledge_recovery === '/knowledge#restore'){
                sessionStorage.setItem('ava.knowledge-restore-handoff','yes');
                setRestored(true);
            }
            toast.success('Configuration imported successfully. The page will reload.');
            window.location.reload();
        } catch (error) {
            const res = (error as {response?:{status:number;headers?:Record<string,string>}}).response;
            if (res?.status===401 && res.headers?.['x-ava-reauthentication']==='required') {
                setPendingImport(file);setImportPassword('');setImportError(password?'Incorrect current password. Try again.':'');
            } else if (password && res?.status===429) {
                setImportPassword('');setImportError('Too many failed attempts. Try again after the lockout expires.');
            } else {
                closeImport();toast.error('Failed to import configuration. Check the backup ZIP and try again.');
            }
        } finally {
            setImporting(false);
            if (fileInputRef.current) fileInputRef.current.value='';
        }
    };

    return (
        <div className="h-[calc(100vh-140px)] flex flex-col space-y-4">
            {restored && <div role="status" className="rounded-lg border border-border p-3 text-sm">
                <p>Your existing knowledge vault was preserved. <a className="text-brand-text underline" href="/knowledge#restore">Knowledge recovery steps</a></p>
                <Button variant="ghost" size="sm" onClick={()=>{sessionStorage.removeItem('ava.knowledge-restore-handoff');setRestored(false);}}>Dismiss</Button>
            </div>}
            <PageHeader eyebrow="Developer" title="Raw Configuration"
                description={<>Directly edit the AI agent configuration. Changes are saved to <code>ai-agent.local.yaml</code> (your operator overrides).
                    Keep a stored URL intact or replace the entire URL. Prompts, greetings and descriptions are visible in full.</>}
                actions={<div className="flex flex-wrap items-center gap-2">
                    <TextInput type="file" ref={fileInputRef} onChange={handleImport} accept=".zip" className="hidden"/>
                    <Button variant="secondary" disabled={saving} onClick={()=>fileInputRef.current?.click()}><Upload size={16}/> Import</Button>
                    <Button variant="secondary" disabled={saving} onClick={()=>setExportOpen(true)}><Download size={16}/> Export</Button>
                    <SaveBar dirty={form.dirty} disabled={!draft || !canSubmit(draft)} saving={saving} error={form.error}
                        lastResult={form.lastResult} onSave={()=>{void form.save();}} onReset={form.reset}/>
                </div>}/>
            <details className="shrink-0 text-sm">
                <summary className="cursor-pointer font-medium">Back up or restore configuration</summary>
                <div className="mt-3 max-h-72 space-y-3 overflow-auto [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6">
                    <ReactMarkdown>{backupGuide}</ReactMarkdown>
                </div>
            </details>
            <Modal isOpen={!!pendingImport} onClose={closeImport} title="Restore operator accounts" size="sm" busy={saving}>
                <form className="space-y-3" onSubmit={event=>{event.preventDefault();if (pendingImport && importPassword && !saving) void restoreArchive(pendingImport,importPassword);}}>
                    <label className="block text-sm font-medium">Current password
                        <TextInput type="password" autoComplete="current-password" required value={importPassword} onChange={e=>setImportPassword(e.target.value)} className="mt-1 w-full rounded border bg-background p-2"/>
                    </label>
                    {importError && <p role="alert">{importError}</p>}
                    <button type="submit" disabled={!importPassword || saving} className="rounded bg-primary px-4 py-2 text-primary-foreground">Restore accounts</button>
                </form>
            </Modal>
            <Modal isOpen={exportOpen} onClose={closeExport} title="Export configuration" size="sm" busy={exporting}>
                <form onSubmit={downloadBackup} className="space-y-4">
                    <label className="block text-sm font-medium">Current password
                        <TextInput type="password" autoComplete="current-password" required
                            value={exportPassword} onChange={e => setExportPassword(e.target.value)}
                            className="mt-1 w-full rounded-md border border-input bg-background px-3 py-2" />
                    </label>
                    <label className="flex items-center gap-2 text-sm">
                        <TextInput type="checkbox" checked={exportIncludeSecrets}
                            onChange={e => setExportIncludeSecrets(e.target.checked)} />
                        Include credentials from .env and operator account and scoped API token hashes
                    </label>
                    {vaultSize?.present && <p role="status">{vaultSize.note_count} Markdown files · {dataSize(vaultSize.total_bytes)} before compression, including folder order.</p>}
                    {vaultSize?.over_limit && <p>Knowledge backups support up to {vaultSize.max_notes} notes and {dataSize(vaultSize.max_bytes)}. Clear the knowledge option to download the rest of the configuration.</p>}
                    {vaultUnavailable && <p role="alert">Knowledge size is unavailable. Retry the preview or clear the knowledge option to continue.</p>}
                    {!vaultSize && !vaultUnavailable && <p role="status">Checking knowledge backup size…</p>}
                    {(vaultSize?.present || vaultUnavailable) && <label className="flex items-center gap-2 text-sm">
                        <TextInput type="checkbox" checked={includeKnowledge} onChange={e=>setIncludeKnowledge(e.target.checked)}/>
                        Include knowledge notes and folder order
                    </label>}
                    <p className="text-xs text-muted-foreground">The ZIP includes confidential business notes and folder order when a knowledge vault is present. It can also contain credentials stored in configuration files. Keep it private.</p>
                    {exportError && <p role="alert" className="text-sm text-destructive">{exportError}</p>}
                    <button disabled={exporting || !exportPassword || knowledgeBlocked} className="rounded-md bg-primary px-4 py-2 text-primary-foreground disabled:opacity-50">
                        {exporting ? 'Preparing backup…' : 'Download backup'}
                    </button>
                </form>
            </Modal>

            {draft?.message && (
                <div role="alert" className="p-4 bg-destructive/10 text-destructive rounded-md border border-destructive/20 flex items-center gap-2">
                    <AlertCircle className="w-4 h-4" />
                    {draft.message}
                </div>
            )}

            {form.loading && <p className="p-8 text-center text-muted-foreground">Loading configuration...</p>}
            {draft?.mode==='offer' && repair && <Button variant="secondary" className="self-start"
                onClick={()=>form.setValue({...draft, mode:'repair',content:repair.content,message:undefined})}>Repair override</Button>}
            {repairing && <p className="text-sm text-muted-foreground">
                {repair?.partial
                    ? 'The editor recovered independent settings and omitted the malformed entry. Complete the override before saving.'
                    : 'The damaged file could not be safely displayed. Enter a complete local override, or enter {} to use the base configuration.'}
            </p>}
            {!form.loading && (!editable || conflict) && (
                <button className="self-start rounded-md border border-input px-4 py-2 text-sm" onClick={async () => {
                    if (form.dirty && !await confirm({title: repairing ? 'Discard this repair draft?' : 'Discard this draft?', description: 'Reload reads the current configuration from disk.', confirmText: 'Reload', variant: 'destructive'})) return;
                    setConflict(false);
                    await form.reload();
                }}>
                    Reload configuration
                </button>
            )}

            {editable && draft && <div className="flex-1 border border-border rounded-lg overflow-hidden shadow-sm">
                <YamlEditor value={draft.content} readOnly={saving}
                    onChange={content => form.setValue({...draft,content})}/>
            </div>}
        </div>
    );
};

export default RawYamlPage;
