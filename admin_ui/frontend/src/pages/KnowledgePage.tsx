import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import ReactMarkdown from 'react-markdown';
import recoveryGuide from '../content/knowledge-restore.md?raw';
import { Button, Field, PageHeader, TextInput } from '../components/ui';
import { NoteEditor } from '../components/knowledge/NoteEditor';
import { QuestionInspector } from '../components/knowledge/QuestionInspector';
import { UploadPreview } from '../components/knowledge/UploadPreview';
import { api, detail, type Tree } from '../components/knowledge/model';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { hasActiveSave, hasPendingSettings } from '../hooks/settingsNavigation';

export default function KnowledgePage({ isAdmin }: { isAdmin: boolean }) {
    const { confirm } = useConfirmDialog();
    const [tree, setTree] = useState<Tree | null>(null),
        [error, setError] = useState(''),
        [epoch, reload] = useState(0);
    const [path, setPath] = useState<string | null | undefined>(),
        [folder, setFolder] = useState('');
    const [candidate, setCandidate] = useState<{ note_count: number; proof: string } | null>(null);
    const [busy, setBusy] = useState(''),
        [notice, setNotice] = useState('');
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
        setPath(next);
    }
    async function mutate(label: string, fn: () => Promise<void>) {
        setBusy(label);
        setNotice('');
        try {
            await fn();
            refresh();
        } catch (e) {
            setNotice(detail(e, 'The action could not be completed. Reload and retry.'));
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
        <div className="mx-auto max-w-7xl space-y-5">
            <PageHeader
                eyebrow="Core configuration"
                title="Knowledge"
                description="Manage the reference notes your agents can use during calls."
                actions={
                    isAdmin &&
                    tree && (
                        <Button
                            variant="secondary"
                            disabled={!!busy}
                            onClick={() =>
                                mutate('rebuild', async () => {
                                    await axios.post(api + '/rebuild');
                                    setNotice('Index rebuilt.');
                                })
                            }
                        >
                            Rebuild index
                        </Button>
                    )
                }
            />
            {busy === 'rebuild' && <p role="status">Rebuilding the search index…</p>}
            {notice && <p role="status">{notice}</p>}
            {error && (
                <div role="alert" className="space-y-2">
                    <p>{error}</p>
                    <Button variant="secondary" onClick={refresh}>
                        Retry
                    </Button>
                </div>
            )}
            {candidate && isAdmin && (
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
                                    setNotice(
                                        data.external_revisions == null
                                            ? 'AVA is using this folder. Its notes are still being prepared for search. Try Test a question in a moment, or choose Rebuild index if notes stay missing.'
                                            : 'This folder is ready. Use Test a question to check a note.'
                                    );
                                }
                            })
                        }
                    >
                        Use this folder as the knowledge vault
                    </Button>
                </section>
            )}
            <details id="restore" open={window.location.hash === '#restore' || undefined} className="min-w-0 rounded-xl border border-border p-4">
        <summary className="cursor-pointer font-medium">Recovery steps</summary>
        <div className="prose mt-3 max-w-none text-foreground dark:prose-invert [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6 [&_pre]:max-w-full [&_pre]:overflow-x-auto">
          <ReactMarkdown>{recoveryGuide}</ReactMarkdown>
        </div>
      </details>
      {!tree && !error && <p role="status">Loading knowledge vault…</p>}
            {tree && (
                <>
                    <div className="grid min-w-0 items-start gap-4 lg:grid-cols-[minmax(15rem,1fr)_minmax(0,2fr)]">
                        <aside
                            className="space-y-4 rounded-xl border border-border p-4"
                            aria-label="Folders and notes"
                        >
                            <h2 className="text-lg font-semibold">Folders and notes</h2>
                            {isAdmin && (
                                <Button disabled={!!busy} onClick={() => select(null)}>
                                    New note
                                </Button>
                            )}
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
                                    <ul>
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
                                    <Field label="Folder name">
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
                        </aside>
                        <div className="min-w-0 space-y-4">
                            {path !== undefined ? (
                                <NoteEditor
                                    key={path ?? 'new'}
                                    path={path}
                                    isAdmin={isAdmin}
                                    folders={tree.folders}
                                    onChanged={refresh}
                                    onSelect={p => setPath(p ?? undefined)}
                                />
                            ) : (
                                tree.notes.length > 0 && (
                                    <p className="text-sm text-muted-foreground">
                                        Select a note to read its source and Markdown.
                                    </p>
                                )
                            )}
                            {isAdmin && (
                                <UploadPreview
                                    folders={tree.folders}
                                    onAccepted={p => {
                                        refresh();
                                        if (!hasPendingSettings()) setPath(p);
                                    }}
                                />
                            )}
                            <QuestionInspector folders={tree.folders} />
                        </div>
                    </div>
                </>
            )}
        </div>
    );
}
