import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { TabStrip } from '../components/shell/TabStrip';
import { formatDateHuman } from '../utils/formatDate';
import { Button, Field, Figure, PageHeader, SummaryCard, TextInput } from '../components/ui';
import { NoteEditor } from '../components/knowledge/NoteEditor';
import { QuestionInspector } from '../components/knowledge/QuestionInspector';
import { UploadPreview } from '../components/knowledge/UploadPreview';
import { api, detail, type Tree } from '../components/knowledge/model';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { hasActiveSave, hasPendingSettings } from '../hooks/settingsNavigation';
import { notify } from '../components/ui/notify';

export default function KnowledgePage({ isAdmin }: { isAdmin: boolean }) {
    const navigate = useNavigate();
    const location = useLocation();
    const [params] = useSearchParams();
    const tab = ['notes','import','test','recovery'].includes(params.get('tab') || '') ? params.get('tab')! : 'notes';
    const routePath = location.pathname.startsWith('/knowledge/note/') ? decodeURIComponent(location.pathname.slice('/knowledge/note/'.length)) : undefined;
    const [summary, setSummary] = useState<{notes:number|null;folders:number|null;imported_docs:number|null;index:{status:string;rebuilt_at:string|null;chunks:number}|null;last_test:{measured_at:string;provider:string|null;answerable:number;found:number;found_pct:number;unanswerable:number;unsupported:number;target_pct:number}|null;used_by:{agents:number;folders_in_scope:number|null}|null}|null>(null);
    const lastTest = summary?.last_test;
    const testScore = lastTest ? `${lastTest.found_pct}% (target ${lastTest.target_pct}%)` : 'not measured yet';
    const count = (value: number | null | undefined, word: string) => value == null ? `— ${word}s` : `${value.toLocaleString('en-US')} ${word}${value === 1 ? '' : 's'}`;
    const since = (value: string | null | undefined) => {
        if (!value) return 'not yet';
        const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(value)) / 60000));
        if (!Number.isFinite(minutes)) return 'unavailable';
        return minutes < 1 ? 'just now' : minutes < 60 ? `${minutes} min ago` : minutes < 1440 ? `${Math.floor(minutes / 60)} h ago` : `${Math.floor(minutes / 1440)} d ago`;
    };
    const { confirm } = useConfirmDialog();
    const [tree, setTree] = useState<Tree | null>(null),
        [error, setError] = useState(''),
        [epoch, reload] = useState(0);
    const path = routePath === 'new' ? null : routePath;
    const [folder, setFolder] = useState('');
    const [candidate, setCandidate] = useState<{ note_count: number; proof: string } | null>(null);
    const [busy, setBusy] = useState('');
    const version = useRef(0);
    const refresh = () => reload(n => n + 1);
    useEffect(() => {
        const n = ++version.current;
        setError('');
        axios
            .get<Tree>(api + '/tree')
            .then(r => {
                if (n === version.current) setTree(r.data);
            })
            .catch(e => {
                if (n === version.current) {
                    setTree(null);
                    setError(detail(e, 'Could not load the knowledge vault.'));
                }
            });
        axios.get(api + '/summary').then(r => {if (n === version.current) setSummary(r.data);}).catch(() => {if (n === version.current) setSummary(null);});
        setCandidate(null);
        if (isAdmin)
            axios
                .get(api + '/vault-adoption')
                .then(r => {
                    if (n === version.current) setCandidate(r.data.candidate);
                })
                .catch(() => {});
        return () => {
            version.current++;
        };
    }, [epoch, isAdmin]);
    async function select(next: string | null | undefined) {
        if (hasActiveSave()) return;
        if (
            hasPendingSettings() &&
            !(await confirm({
                title: 'Discard unsaved changes?',
                description: 'Leave this note and discard the current draft.',
                confirmText: 'Discard',
            }))
        )
            return;
        navigate(next === undefined ? '/knowledge' : next === null ? '/knowledge/note/new' : '/knowledge/note/' + next.split('/').map(encodeURIComponent).join('/'));
    }
    async function mutate(label: string, fn: () => Promise<void>) {
        setBusy(label);
        try {
            await fn();
            refresh();
        } catch (e) {
            notify('error', detail(e, 'The action could not be completed. Reload and retry.'));
        } finally {
            setBusy('');
        }
    }
    function move(i: number, offset: number) {
        if (!tree) return;
        const folders = [...tree.folders];
        [folders[i], folders[i + offset]] = [folders[i + offset], folders[i]];
        void mutate('order', async () => {
            await axios.put(api + '/folder-order', { folders });
        });
    }
    return (
        <div className="space-y-5">
            {path === undefined && <><PageHeader
                title="Knowledge"
                readiness={{ready: summary?.index ? summary.index.status === 'ready' : undefined, label: `${count(summary?.notes, 'note')} · ${count(summary?.folders, 'folder')}`, facts: [`Index rebuilt ${since(summary?.index?.rebuilt_at)}`, `Last test ${testScore}`]}}
                actions={
                    isAdmin && tree && (<div className="flex gap-2">
                        <Button
                            variant="secondary"
                            disabled={!!busy}
                            onClick={() =>
                                mutate('rebuild', async () => {
                                    await axios.post(api + '/rebuild');
                                    notify('success', 'Index rebuilt.', { record: true });
                                })
                            }
                        >
                            Rebuild index
                        </Button><Button disabled={!!busy} onClick={()=>void select(null)}>+ New note</Button></div>
                    )
                }
            />
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <SummaryCard title="Notes" meta={summary?.folders == null ? undefined : count(summary.folders, 'folder')} footnote="Agents answer from these notes during calls">
                    <div className="mt-3 grid grid-cols-2 gap-4"><Figure value={summary?.notes ?? '—'} caption="Notes"/><Figure value={summary?.imported_docs ?? '—'} caption="Imported docs"/></div>
                </SummaryCard>
                <SummaryCard title="Index" meta={summary?.index?.status ?? 'Unavailable'} footnote="Rebuild after importing or editing many notes">
                    <div className="mt-3 grid grid-cols-2 gap-4"><Figure value={summary?.index?.chunks ?? '—'} caption="Chunks"/><Figure value={since(summary?.index?.rebuilt_at)} caption="Rebuilt" size="sm"/></div>
                </SummaryCard>
                <SummaryCard title="Test score" meta={lastTest ? <>Measured <time dateTime={lastTest.measured_at}>{formatDateHuman(lastTest.measured_at)}</time>{lastTest.provider ? ` · ${lastTest.provider}` : ''}</> : undefined} footnote={`Share of answerable test questions where AVA found the right passage${lastTest ? ` · target ${lastTest.target_pct}%` : ''}`}>
                    <div className="mt-3 grid grid-cols-3 gap-4"><Figure value={lastTest ? `${lastTest.found_pct}%` : '—'} caption={lastTest ? 'Found' : 'Not measured yet'}/><Figure value={lastTest?.answerable ?? '—'} caption="Answerable"/><Figure value={lastTest?.unsupported ?? '—'} caption="Unsupported facts"/></div>
                </SummaryCard>
                <SummaryCard title="Used by" footnote="Per-agent folder scope is set in Agents → Knowledge">
                    <div className="mt-3 grid grid-cols-2 gap-4"><Figure value={summary?.used_by?.agents ?? '—'} caption="Agents"/><Figure value={summary?.used_by?.folders_in_scope ?? '—'} caption="Folders in scope"/></div>
                </SummaryCard>
            </div>
            <TabStrip tabs={[{id:'notes',label:'Notes'},{id:'import',label:'Import a document'},{id:'test',label:'Test a question'},{id:'recovery',label:'Recovery (host administrator)'}]}/></>}
            {busy === 'rebuild' && <p role="status">Rebuilding the search index…</p>}
            {error && (
                <div role="alert" className="space-y-2">
                    <p>{error}</p>
                    <Button variant="secondary" onClick={refresh}>
                        Retry
                    </Button>
                </div>
            )}
            {path === undefined && tab === 'recovery' && candidate && isAdmin && (
                <section className="space-y-2 rounded-xl border border-warning p-4">
                    <h2 className="font-semibold">Review replacement vault</h2>
                    <p>
                        AVA found a different folder with {candidate.note_count} notes. Review its contents before choosing whether agents should search this folder.
                    </p>
                    <Button
                        disabled={!!busy}
                        onClick={() =>
                            mutate('adopt', async () => {
                                if (
                                    await confirm({
                                        title: 'Use this folder as the knowledge vault?',
                                        description:
                                            'Use the current folder with ' +
                                            candidate.note_count +
                                            ' notes for all future Knowledge searches? Review this folder before continuing.',
                                        confirmText: 'Adopt folder',
                                    })
                                ) {
                                    const { data } = await axios.post(api + '/vault-adoption', {
                                        proof: candidate.proof,
                                    });
                                    notify('success',
                                        data.external_revisions == null
                                            ? 'AVA is using this folder. Its notes are still being prepared for search. Try Test a question in a moment, or choose Rebuild index if notes stay missing.'
                                            : 'This folder is ready. Use Test a question to check a note.',
                                        { record: true }
                                    );
                                }
                            })
                        }
                    >
                        Use this folder as the knowledge vault
                    </Button>
                </section>
            )}
            {path === undefined && tab === 'recovery' && <section className="space-y-2 rounded-lg border bg-card p-4">
                <p>Restore the knowledge vault from a configuration backup.</p>
                <p>A host administrator restores the vault folder and permissions.</p>
                <p>Review a replacement folder before adopting it.</p>
                <p>Rebuild the index and test a question after restoring.</p>
                <p>Keep backups and restored notes private.</p>
                <a className="inline-flex rounded border px-3 py-2 text-sm hover:bg-accent" href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/knowledge-restore.md" target="_blank" rel="noreferrer">Open the restore guide</a>
            </section>}
      {!tree && !error && <p role="status">Loading knowledge vault…</p>}
            {tree && (
                <>
                    <div className="min-w-0 space-y-4">
                        {path === undefined && tab === 'notes' && <aside
                            className="space-y-4 rounded-xl border border-border p-4"
                            aria-label="Folders and notes"
                        >
                            <h2 className="text-lg font-semibold">Folders and notes</h2>
                            {!tree.notes.length && (
                                <p className="text-sm text-muted-foreground">The vault has no notes yet.</p>
                            )}
                            {tree.folders.map((f, i) => (
                                <section key={f} className="space-y-1">
                                    <div className="flex flex-wrap items-center gap-2">
                                        <h3 className="mr-auto break-words font-medium">{f}</h3>
                                        {isAdmin && (
                                            <>
                                                <Button
                                                    size="sm"
                                                    variant="ghost"
                                                    disabled={!!busy || i === 0}
                                                    aria-label={'Move ' + f + ' up'}
                                                    onClick={() => move(i, -1)}
                                                >
                                                    ↑
                                                </Button>
                                                <Button
                                                    size="sm"
                                                    variant="ghost"
                                                    disabled={!!busy || i === tree.folders.length - 1}
                                                    aria-label={'Move ' + f + ' down'}
                                                    onClick={() => move(i, 1)}
                                                >
                                                    ↓
                                                </Button>
                                            </>
                                        )}
                                    </div>
                                    {!tree.notes.some(n => n.folder === f) && (
                                        <p className="text-sm text-muted-foreground">No notes in this folder</p>
                                    )}
                                    <ul id={'folder-'+f}>
                                        {tree.notes
                                            .filter(n => n.folder === f)
                                            .map(n => (
                                                <li key={n.path}>
                                                    <Button
                                                        size="sm"
                                                        variant={n.path === path ? 'secondary' : 'ghost'}
                                                        onClick={() => select(n.path)}
                                                    >
                                                        {n.title}
                                                    </Button>
                                                </li>
                                            ))}
                                    </ul>
                                </section>
                            ))}
                            {isAdmin && (
                                <form
                                    className="space-y-2 border-t border-border pt-3"
                                    onSubmit={e => {
                                        e.preventDefault();
                                        if (folder.trim())
                                            void mutate('folder', async () => {
                                                await axios.post(api + '/folders', { name: folder.trim() });
                                                setFolder('');
                                            });
                                    }}
                                >
                                    <Field label="Folder name" help="Create a folder to organize notes and assign an agent’s search scope.">
                                        <TextInput
                                            value={folder}
                                            maxLength={80}
                                            onChange={e => setFolder(e.target.value)}
                                        />
                                    </Field>
                                    <Button
                                        type="submit"
                                        variant="secondary"
                                        disabled={!!busy || !folder.trim()}
                                    >
                                        Create folder
                                    </Button>
                                </form>
                            )}
                        </aside>}
                        <div className="min-w-0 space-y-4">
                            {path !== undefined ? (
                                <NoteEditor
                                    key={path ?? 'new'}
                                    path={path}
                                    isAdmin={isAdmin}
                                    folders={tree.folders}
                                    onChanged={refresh}
                                    onSelect={p => {navigate(p ? '/knowledge/note/' + p.split('/').map(encodeURIComponent).join('/') : '/knowledge');}}
                                />
                            ) : null}
                            {isAdmin && (<div hidden={path !== undefined || tab !== 'import'}>
                                <UploadPreview
                                    folders={tree.folders}
                                    onAccepted={p => {
                                        refresh();
                                        if (!hasPendingSettings()) void select(p);
                                    }}
                                />
                            </div>)}
                            <div hidden={path !== undefined || tab !== 'test'}><QuestionInspector folders={tree.folders} /></div>
                        </div>
                    </div>
                </>
            )}
        </div>
    );
}
