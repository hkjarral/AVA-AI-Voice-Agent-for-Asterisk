import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import axios from 'axios';
import { Brain, Download, ExternalLink, Loader2, Mic, Play, Trash2, Volume2, Wrench } from 'lucide-react';
import HelpTooltip from '../ui/HelpTooltip';
import { Field } from '../ui/Field';
import { Pill } from '../ui/Pill';
import { Select } from '../ui/Select';
import { TextInput } from '../ui/TextInput';
import { Toggle } from '../ui/Toggle';
import { formatBytes, relativeTime } from '../../pages/System/systemFormat';

export type ModelType = 'stt' | 'tts' | 'llm';

export interface ModelInfo {
    id: string;
    name: string;
    description?: string;
    language?: string;
    region?: string;
    backend?: string;
    size_mb: number;
    size_display: string;
    model_path?: string;
    download_url?: string;
    config_url?: string;
    voice_files?: Record<string, string>;
    vocoder_url?: string;
    installed?: boolean;
    quality?: string;
    gender?: string;
    auto_download?: boolean;
    note?: string;
    recommended?: boolean;
    system_recommended?: boolean;
    recommended_ram_gb?: number;
    tool_calling?: 'recommended' | 'experimental' | 'none' | string;
    tool_calling_note?: string;
    chat_format?: string;
    source?: 'user';
    expected_sha256?: string;
}

export interface InstalledModel { name: string; path: string; size_mb: number; type: ModelType }

export interface FitRow {
    id: string; type: ModelType; name: string; backend: string | null; size_bytes: number;
    language: string | null; languages: string[]; gender: string | null; speaker: string | null; description: string | null;
    quality: string | null; quality_label: 'Faster' | 'Natural' | 'Clearer' | null; recommended: boolean;
    download_url: string | null; source_page_url: string | null; installed: boolean; active: boolean;
    fit: { status: 'fits' | 'needs_ram' | 'needs_gpu' | 'needs_disk' | 'unknown'; label: string; needed_ram_bytes?: number | null };
}

export interface CatalogFit { free_disk_bytes: number | null; container_memory_available_bytes: number | null; gpu_available: boolean | null; models: FitRow[] }

export interface DownloadState {
    model_id: string; state: 'queued' | 'downloading' | 'done' | 'failed'; percent: number; bytes_done: number; bytes_total: number;
    error: { reason: 'http_status' | 'disk_space' | 'network' | 'other'; http_status: number | null; message: string } | null;
    attempts: number; started_at: string | null; finished_at: string | null;
}

export const LIBRARY_TYPES: { id: ModelType; label: string; icon: typeof Mic }[] = [
    { id: 'stt', label: 'STT', icon: Mic }, { id: 'tts', label: 'TTS', icon: Volume2 }, { id: 'llm', label: 'LLM', icon: Brain },
];

export const libraryType = (value: string | null): ModelType => (value === 'tts' || value === 'llm' ? value : 'stt');

const key = (value?: string | null) => {
    const parts = (value || '').trim().split('/').filter(Boolean);
    return (parts[parts.length - 1] || '').trim();
};

const failureReason = (download: DownloadState) => {
    const error = download.error;
    if (!error) return 'The download stopped.';
    if (error.reason === 'http_status') return `The source answered HTTP ${error.http_status ?? 'error'}.`;
    if (error.reason === 'disk_space') return 'Not enough disk space on this server.';
    if (error.reason === 'network') return 'The server could not reach the download source.';
    return error.message || 'The download stopped.';
};

const fitTone = (status?: FitRow['fit']['status']) => status === 'fits' ? 'success' : status && status !== 'unknown' ? 'danger' : 'neutral';

interface Row {
    id: string; name: string; type: ModelType; catalog?: ModelInfo; fit?: FitRow; installedModel?: InstalledModel;
    installed: boolean; active: boolean; recommended: boolean; languages: string[]; sizeBytes: number;
}

interface Props {
    catalog: Record<ModelType, ModelInfo[]>;
    installed: InstalledModel[];
    fit: CatalogFit | null;
    downloads: DownloadState[];
    activePaths: string[];
    languageNames: Record<string, string>;
    regionNames: Record<string, string>;
    loading: boolean;
    downloadingModel: string | null;
    downloadPercent: number | null;
    deletingModel: string | null;
    onDownload: (model: ModelInfo, type: ModelType) => void;
    onDelete: (model: InstalledModel) => void;
    onEnableBackend: (model: ModelInfo, type: ModelType) => void;
    needsBackend: (model: ModelInfo, type: ModelType) => boolean;
}

export function ModelLibrary(props: Props) {
    const { catalog, installed, fit, downloads, activePaths, languageNames, regionNames, loading, downloadingModel, downloadPercent, deletingModel } = props;
    const [params, setParams] = useSearchParams();
    const type = libraryType(params.get('type'));
    const [installedOnly, setInstalledOnly] = useState(false);
    const [language, setLanguage] = useState('all');
    const [region, setRegion] = useState('all');
    const [search, setSearch] = useState('');
    const [pinned, setPinned] = useState<string | null>(null);
    // Hover (after a short delay) or keyboard focus previews the details card; click pins it.
    const [preview, setPreview] = useState<string | null>(null);
    const hoverTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    const startPreview = (id: string) => { clearTimeout(hoverTimer.current); hoverTimer.current = setTimeout(() => setPreview(id), 300); };
    const endPreview = () => { clearTimeout(hoverTimer.current); setPreview(null); };
    useEffect(() => () => clearTimeout(hoverTimer.current), []);
    const [whyOpen, setWhyOpen] = useState<string | null>(null);
    const [sample, setSample] = useState<{ id: string; state: 'playing' | 'error'; message?: string } | null>(null);

    const selectType = (next: ModelType) => { const p = new URLSearchParams(params); p.set('tab', 'library'); p.set('type', next); setParams(p); };

    const installedOfType = installed.filter(m => m.type === type);
    const findInstalled = (path?: string) => { const k = key(path); return k ? installedOfType.find(m => key(m.path) === k) : undefined; };
    const fitById = new Map((fit?.models ?? []).filter(m => m.type === type).map(m => [m.id, m]));
    const active = new Set(activePaths.map(key));

    const catalogRows: Row[] = (catalog[type] ?? []).map(model => {
        const fitRow = fitById.get(model.id);
        const installedModel = findInstalled(model.model_path);
        const isInstalled = fitRow?.installed ?? (!model.auto_download && !!installedModel);
        return {
            id: model.id, name: model.name, type, catalog: model, fit: fitRow, installedModel,
            installed: isInstalled, active: fitRow?.active ?? (!!model.model_path && active.has(key(model.model_path))),
            recommended: Boolean(fitRow?.recommended ?? (model.recommended || model.system_recommended)),
            languages: fitRow?.languages?.length ? fitRow.languages : model.language && model.language !== 'multi' ? [model.language] : [],
            sizeBytes: fitRow?.size_bytes ?? model.size_mb * 1024 * 1024,
        };
    });
    const known = new Set(catalogRows.map(row => key(row.installedModel?.path)).filter(Boolean));
    const orphanRows: Row[] = installedOfType.filter(m => !known.has(key(m.path))).map(m => ({
        id: `installed:${m.path}`, name: m.name, type, installedModel: m, installed: true, active: active.has(key(m.path)),
        recommended: false, languages: [], sizeBytes: m.size_mb * 1024 * 1024,
    }));
    const allRows = [...catalogRows, ...orphanRows].sort((a, b) => Number(b.recommended) - Number(a.recommended) || Number(b.installed) - Number(a.installed));
    const languages = [...new Set(allRows.flatMap(row => row.languages))].sort();
    const regions = [...new Set(allRows.map(row => row.catalog?.region).filter((r): r is string => !!r))];
    const needle = search.trim().toLowerCase();
    const rows = allRows.filter(row => (!installedOnly || row.installed)
        && (language === 'all' || row.languages.includes(language) || (row.catalog?.language === 'multi'))
        && (region === 'all' || row.catalog?.region === region)
        && (!needle || `${row.name} ${row.catalog?.backend ?? ''} ${row.languages.join(' ')}`.toLowerCase().includes(needle)));

    const downloadFor = (id: string) => downloads.filter(d => d.model_id === id).slice(-1)[0];

    async function playSample(row: Row) {
        setSample({ id: row.id, state: 'playing' });
        try {
            const res = await axios.post('/api/local-ai/tts-sample', { model_id: row.id }, { responseType: 'blob', timeout: 20000 });
            const audio = new Audio(URL.createObjectURL(res.data as Blob));
            audio.onended = () => setSample(null);
            await audio.play();
        } catch (err) {
            const status = axios.isAxiosError(err) ? err.response?.status : undefined;
            setSample({ id: row.id, state: 'error', message: status === 409 ? 'Set this voice active on the Runtime tab to preview it.' : 'The sample could not be played.' });
        }
    }

    function actionFor(row: Row) {
        const model = row.catalog;
        const download = downloadFor(row.id);
        const busy = downloadingModel === row.id || download?.state === 'downloading' || download?.state === 'queued';
        if (row.installed) {
            const target = row.installedModel;
            if (!target) return null;
            const deleting = deletingModel === target.name;
            return <button type="button" onClick={() => props.onDelete(target)} disabled={row.active || deleting}
                aria-label={deleting ? `Deleting model ${target.name}` : `Delete model ${target.name}`}
                title={row.active ? 'In use now. Choose another model on the Runtime tab first.' : `Delete model ${target.name}`}
                className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium text-danger hover:bg-danger-muted disabled:cursor-not-allowed disabled:opacity-50">
                {deleting ? <Loader2 className="h-3.5 w-3.5 animate-spin"/> : <Trash2 className="h-3.5 w-3.5"/>}Delete
            </button>;
        }
        if (!model) return null;
        if (props.needsBackend(model, type)) {
            return <button type="button" onClick={() => props.onEnableBackend(model, type)} title={model.note || 'Requires a container rebuild (a few minutes)'}
                className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium hover:bg-accent"><Wrench className="h-3.5 w-3.5"/>Enable Backend</button>;
        }
        if (!model.download_url) return null;
        if (busy) {
            const pct = downloadingModel === row.id && downloadPercent !== null ? downloadPercent : download?.state === 'downloading' ? download.percent : null;
            return <button type="button" disabled aria-label={`Downloading ${row.name}${pct !== null ? ` ${pct}%` : ''}`}
                className="relative inline-flex min-w-[6.5rem] items-center justify-center overflow-hidden rounded-md border border-brand-text px-2.5 py-1.5 text-xs font-medium">
                <span aria-hidden="true" className="absolute inset-y-0 left-0 bg-brand-muted" style={{ width: `${pct ?? 0}%` }}/>
                <span className="relative">{pct !== null ? `${pct}%` : 'Queued'}</span>
            </button>;
        }
        if (download?.state === 'failed') {
            return <span className="inline-flex items-center gap-1">
                <button type="button" onClick={() => setWhyOpen(whyOpen === row.id ? null : row.id)} aria-expanded={whyOpen === row.id}
                    className="inline-flex items-center gap-1.5 rounded-md bg-destructive px-2.5 py-1.5 text-xs font-medium text-destructive-foreground hover:bg-destructive/90">Failed · why?</button>
                <HelpTooltip content="The download stopped. Click to see why and try again." ariaLabel="Failed download help"/>
            </span>;
        }
        return <button type="button" onClick={() => props.onDownload(model, type)} disabled={!!downloadingModel} aria-label={`Download ${row.name}`}
            className="inline-flex items-center gap-1.5 rounded-md bg-primary px-2.5 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50">
            <Download className="h-3.5 w-3.5"/>Download
        </button>;
    }

    return <section className="space-y-4" aria-label="Model library">
        <div role="tablist" aria-label="Model types" className="flex gap-2">
            {LIBRARY_TYPES.map(({ id, label, icon: Icon }) => <button key={id} type="button" role="tab" aria-selected={type === id} onClick={() => selectType(id)}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-sm ${type === id ? 'bg-primary text-primary-foreground' : 'bg-card text-muted-foreground hover:bg-accent'}`}>
                <Icon className="h-3.5 w-3.5"/>{label} ({(catalog[id] ?? []).length})
            </button>)}
        </div>

        <div className="flex flex-wrap items-end gap-4">
            <Field label="Language" help="Show only models for this language." className="space-y-1">
                <Select value={language} onChange={e => setLanguage(e.target.value)} className="py-1.5">
                    <option value="all">All languages</option>
                    {languages.map(code => <option key={code} value={code}>{languageNames[code] || code}</option>)}
                </Select>
            </Field>
            {type !== 'llm' && regions.length > 0 && <Field label="Region" help="Show only models from this region." className="space-y-1">
                <Select value={region} onChange={e => setRegion(e.target.value)} className="py-1.5">
                    <option value="all">All Regions</option>
                    {regions.map(r => <option key={r} value={r}>{regionNames[r] || r}</option>)}
                </Select>
            </Field>}
            <Field label="Search" help="Filter by model name, backend or language." className="space-y-1">
                <TextInput type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Model name" className="py-1.5"/>
            </Field>
            <Field label="Installed only" help="Hide models that are not on this server." className="space-y-1">
                <Toggle checked={installedOnly} onChange={e => setInstalledOnly(e.target.checked)}/>
            </Field>
        </div>

        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1">Recommended<HelpTooltip content="A good default for servers like this one." ariaLabel="Recommended help"/></span>
            <span className="inline-flex items-center gap-1">Quality<HelpTooltip content="Faster favours speed; Natural and Clearer favour sound or accuracy." ariaLabel="Quality help"/></span>
            <span className="inline-flex items-center gap-1">Fit<HelpTooltip content="Whether this model fits this server's free disk, memory and GPU." ariaLabel="Fit help"/></span>
            {type === 'tts' && <span className="inline-flex items-center gap-1">Play<HelpTooltip content="Speaks a short sample with this voice through the local server. Only the active voice can play." ariaLabel="Play help"/></span>}
        </div>

        {loading ? <div className="flex justify-center py-12"><Loader2 className="h-8 w-8 animate-spin text-muted-foreground"/></div>
            : rows.length === 0 ? <p className="py-10 text-center text-sm text-muted-foreground">{installedOnly ? 'No installed models match.' : 'No models match.'}</p>
            : <ul className="divide-y rounded-lg border bg-card">
                {rows.map(row => {
                    const model = row.catalog;
                    const download = downloadFor(row.id);
                    const pinnedOpen = pinned === row.id;
                    const open = pinnedOpen || preview === row.id;
                    const voice = [row.fit?.speaker, row.fit?.gender ?? model?.gender].filter(Boolean).join(' · ');
                    return <li key={row.id} className="cursor-pointer px-4 py-3 hover:bg-accent/40" onClick={() => setPinned(pinnedOpen ? null : row.id)}
                            onMouseEnter={() => startPreview(row.id)} onMouseLeave={endPreview}>
                            <div className="flex flex-wrap items-center justify-between gap-3">
                                <div className="min-w-0">
                                    <div className="flex flex-wrap items-center gap-2">
                                        <button type="button" aria-expanded={pinnedOpen} onClick={e => { e.stopPropagation(); setPinned(pinnedOpen ? null : row.id); }}
                                            onFocus={() => setPreview(row.id)} onBlur={endPreview} className="text-left font-medium hover:underline">{row.name}</button>
                                        {row.recommended && <Pill tone="brand">Recommended</Pill>}
                                        {row.fit?.quality_label && <Pill>{row.fit.quality_label}</Pill>}
                                        {model?.source === 'user' && <Pill tone="info">Community</Pill>}
                                        {row.active ? <Pill tone="success">Active</Pill> : row.installed && <Pill tone="success">Installed</Pill>}
                                        {model?.tool_calling === 'recommended' && <Pill tone="info">Tools: recommended</Pill>}
                                    </div>
                                    <p className="text-xs text-muted-foreground">
                                        {[type.toUpperCase(), formatBytes(row.sizeBytes), row.languages.map(l => languageNames[l] || l).join(', ') || (model?.language === 'multi' ? 'Many languages' : ''), voice, model?.backend ?? row.fit?.backend]
                                            .filter(Boolean).join(' · ')}
                                    </p>
                                </div>
                                <div className="flex items-center gap-2" onClick={e => e.stopPropagation()}>
                                    {row.fit && <Pill tone={fitTone(row.fit.fit.status)}>{row.fit.fit.label}</Pill>}
                                    {type === 'tts' && row.installed && (row.active
                                        ? <button type="button" onClick={() => void playSample(row)} disabled={sample?.id === row.id && sample.state === 'playing'} aria-label={`Play sample of ${row.name}`}
                                            className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1.5 text-xs font-medium hover:bg-accent disabled:opacity-50"><Play className="h-3.5 w-3.5"/>Play</button>
                                        : <span className="inline-flex items-center gap-1">
                                            <button type="button" disabled aria-label={`Play sample of ${row.name}`} className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1.5 text-xs font-medium opacity-50"><Play className="h-3.5 w-3.5"/>Play</button>
                                            <HelpTooltip content="Set active to preview. The local server can only speak with its loaded voice." ariaLabel={`Why Play is off for ${row.name}`}/>
                                        </span>)}
                                    {actionFor(row)}
                                </div>
                            </div>
                            {sample?.id === row.id && sample.state === 'error' && <p role="alert" className="mt-2 text-xs text-danger">{sample.message}</p>}
                            {whyOpen === row.id && download?.state === 'failed' && <div role="alert" className="mt-3 space-y-2 rounded-md border border-danger bg-danger-muted p-3 text-xs" onClick={e => e.stopPropagation()}>
                                <p className="font-medium text-danger">{failureReason(download)}</p>
                                <p className="text-muted-foreground">{`Attempts: ${download.attempts} · ${download.finished_at ? `stopped ${relativeTime(download.finished_at)}` : 'time unknown'}`}</p>
                                {model && <button type="button" onClick={() => { setWhyOpen(null); props.onDownload(model, type); }} disabled={!!downloadingModel}
                                    className="rounded-md border px-2.5 py-1 font-medium hover:bg-accent disabled:opacity-50">Retry</button>}
                            </div>}
                            {open && <dl className="mt-3 grid grid-cols-[7rem_1fr] gap-x-4 gap-y-1 rounded-md border bg-surface-2 p-3 text-xs" aria-label={`${row.name} details`} onClick={e => e.stopPropagation()}>
                                {type === 'tts'
                                    ? <><dt className="text-muted-foreground">Voice</dt><dd>{voice || '—'}</dd></>
                                    : <><dt className="text-muted-foreground">Languages</dt><dd>{row.languages.map(l => languageNames[l] || l).join(', ') || (model?.language === 'multi' ? 'Many languages' : '—')}</dd></>}
                                <dt className="text-muted-foreground">Quality</dt><dd>{row.fit?.quality_label ?? model?.quality ?? '—'}</dd>
                                <dt className="text-muted-foreground">Fit</dt><dd>{row.fit?.fit.label ?? 'Not checked'}</dd>
                                <dt className="text-muted-foreground">Size</dt><dd>{formatBytes(row.sizeBytes)}</dd>
                                <dt className="text-muted-foreground">Backend</dt><dd>{model?.backend ?? row.fit?.backend ?? '—'}</dd>
                                {(row.fit?.description ?? model?.description) && <><dt className="text-muted-foreground">About</dt><dd>{row.fit?.description ?? model?.description}</dd></>}
                                {model?.note && <><dt className="text-muted-foreground">Note</dt><dd>{model.note}</dd></>}
                                {model?.tool_calling_note && <><dt className="text-muted-foreground">Tools</dt><dd>{model.tool_calling_note}</dd></>}
                                <dt className="text-muted-foreground">Source</dt>
                                <dd className="flex items-center gap-1">{row.fit?.source_page_url
                                    ? <><a href={row.fit.source_page_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-brand-text hover:underline">Source page<ExternalLink className="h-3 w-3"/></a>
                                        <HelpTooltip content="The model's own page. Check its licence there." ariaLabel="Source page help"/></>
                                    : '—'}</dd>
                                <dt className="text-muted-foreground">Licence</dt><dd>As stated on the source page</dd>
                            </dl>}
                        </li>;
                })}
            </ul>}
    </section>;
}
