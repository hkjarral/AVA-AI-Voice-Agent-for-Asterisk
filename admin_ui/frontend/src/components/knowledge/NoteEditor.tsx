import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Button, Field, Select, TextArea, TextInput } from '../ui';
import { SettingsPage } from '../shell/SettingsPage';
import { SaveBar } from '../ui/SaveBar';
import { useSettingsForm } from '../../hooks/useSettingsForm';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { api, detail, markdownParts, match, noteUrl, withMetadata, type Note, type Copy } from './model';

type Draft = {
    note: Note;
    title: string;
    folder: string;
    source: string;
    effective: string;
    body: string;
    header: string;
    raw: boolean;
};
function draft(note: Note): Draft {
    return {
        note,
        title: note.title,
        folder: note.path.includes('/') ? note.path.split('/')[0] : 'General',
        source: note.source,
        effective: note.effective ?? '',
        ...markdownParts(note.text, note.warnings),
    };
}
function document(d: Draft) {
    const changes: Record<string, string> = {};
    if (d.source !== d.note.source) changes.source = d.source;
    if (d.effective !== (d.note.effective ?? '')) changes.effective = d.effective;
    return withMetadata(d.header, d.body, changes);
}
function filename(folder: string, title: string) {
    return (folder === 'General' ? '' : folder + '/') + title.trim() + '.md';
}
type Conflict = { current_text: string | null; current_sha256: string | null; recovered_copies?: Copy[] };

export function NoteEditor({
    path,
    folders,
    isAdmin,
    onChanged,
    onSelect,
}: {
    path: string | null;
    folders: string[];
    isAdmin: boolean;
    onChanged: () => void;
    onSelect: (path: string | null) => void;
}) {
    const { confirm } = useConfirmDialog();
    const [conflict, setConflict] = useState<Conflict | null>(null);
    const [rename, setRename] = useState(''),
        [otherError, setOtherError] = useState(''),
        [busy, setBusy] = useState(false);
    const [copy, setCopy] = useState<{ copy: Copy; text: string } | null>(null);
    const [acknowledged, setAcknowledged] = useState<string[]>([]);
    const saved = useRef<Draft | null>(null);
    const [nextPath, setNextPath] = useState<string | null | undefined>();
    const form = useSettingsForm<Draft>({
        load: async () =>
            draft(
                path
                    ? (await axios.get<Note>(noteUrl(path))).data
                    : {
                          path: '',
                          title: '',
                          source: '',
                          effective: null,
                          sha256: '',
                          text: '',
                          warnings: [],
                          recovered_copies: [],
                      }
            ),
        canSave: d => isAdmin && !busy && !conflict && !!d.title.trim(),
        active: isAdmin,
        save: async d => {
            const text = document(d);
            try {
                const result = path
                    ? await axios.put(noteUrl(path), { text }, match(d.note.sha256))
                    : await axios.post(api + '/notes', { path: filename(d.folder, d.title), text });
                saved.current = draft({
                    ...d.note,
                    sha256: result.data.sha256,
                    source: d.source,
                    effective: d.effective || null,
                    text,
                    title: d.title,
                    path: result.data.path || path || filename(d.folder, d.title),
                });
                onChanged();
                if (!path) setNextPath(saved.current.note.path);
                return { revision: result.data.revision };
            } catch (e) {
                const outside = (e as { response?: { data?: { detail?: Conflict & { code?: string } } } })
                    .response?.data?.detail;
                if (outside?.code === 'changed_on_disk') setConflict(outside);
                throw new Error(detail(e, 'Could not save the note. Check the current version and retry.'));
            }
        },
        acceptedValue: d => saved.current ?? d,
    });
    useEffect(() => {
        if (nextPath === undefined || form.saving || form.dirty) return;
        setNextPath(undefined);
        onSelect(nextPath);
    }, [nextPath, form.saving, form.dirty, onSelect]);
    const d = form.value;
    async function operate(fn: () => Promise<void>) {
        setBusy(true);
        setOtherError('');
        try {
            await fn();
        } catch (e) {
            setOtherError(detail(e, 'The action could not be completed. Review the current note and retry.'));
        } finally {
            setBusy(false);
        }
    }
    if (form.loading) return <p role="status">Loading note…</p>;
    if (!d)
        return (
            <div role="alert">
                Could not load this note. <Button onClick={form.reload}>Retry</Button>
            </div>
        );
    const edit = (change: Partial<Draft>) => form.setValue(old => ({ ...old, ...change }));
    const readOnly = !isAdmin || form.saving || busy;
    const copies = (conflict?.recovered_copies ?? d.note.recovered_copies ?? []).filter(
        c => !acknowledged.includes(c.id)
    );
    return (
        <section onClickCapture={async event => {
            const link = (event.target as HTMLElement).closest('a');
            if (link?.getAttribute('href') !== '/knowledge') return;
            event.preventDefault(); event.stopPropagation();
            if (form.saving || busy) return;
            if (form.dirty && !await confirm({title:'Discard unsaved changes?',description:'Leave this note and discard the current draft.',confirmText:'Discard'})) return;
            form.reset();
            setNextPath(null);
        }} aria-label="Note editor" className="min-w-0 space-y-4 rounded-xl border border-border p-4">
            <SettingsPage back={{to:'/knowledge',label:'Back to knowledge'}} eyebrow="Note" name={path ? d.note.title : 'New note'} description="Saved notes are searchable after the index rebuilds." tabs={[]} onSave={()=>void form.save()} actions={isAdmin ? (
                <SaveBar
                    dirty={form.dirty}
                    saving={form.saving}
                    disabled={!!conflict || busy || !d.title.trim()}
                    error={form.error}
                    lastResult={form.lastResult}
                    onSave={form.save}
                    onReset={() => {
                        form.reset();
                        setConflict(null);
                    }}
                />
            ) : <span/>}>
            {d.note.warnings.map((w, i) => (
                <p key={i} role="status" className="text-warning">
                    {w}
                </p>
            ))}
            {(
                <Field label="Folder" help="Choose the folder agents may search.">
                    <Select disabled={!!path || readOnly} value={d.folder} onChange={e => edit({ folder: e.target.value })}>
                        {folders.map(f => (
                            <option key={f}>{f}</option>
                        ))}
                    </Select>
                </Field>
            )}
            <Field label="Title" help="The note name shown in the vault.">
                <TextInput
                    readOnly={readOnly || !!path}
                    maxLength={77}
                    value={d.title}
                    onChange={e => edit({ title: e.target.value })}
                />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Source label" help="A short label identifying where this information came from.">
                    <TextInput
                        readOnly={readOnly || d.raw}
                        value={d.source}
                        onChange={e => edit({ source: e.target.value })}
                    />
                </Field>
                <Field label="Effective date" help="The date this information starts to apply. AVA can mention it when answering.">
                    <TextInput
                        type="date"
                        readOnly={readOnly || d.raw}
                        value={d.effective}
                        onChange={e => edit({ effective: e.target.value })}
                    />
                </Field>
            </div>
            <Field
                label="Markdown" help="Reference text agents can search during calls."
                hint={
                    d.raw
                        ? 'AVA could not fill in the note details automatically. Edit the lines between the dashes at the top of the note, then save.'
                        : undefined
                }
            >
                <TextArea
                    rows={12}
                    readOnly={readOnly}
                    value={d.body}
                    onChange={e => edit({ body: e.target.value })}
                />
            </Field>
            {conflict && (
                <div role="alert" className="space-y-2 rounded-lg border border-warning p-3">
                    <h3>Changed on disk</h3>
                    <p>Your draft is still in the editor. Compare it with the saved version below before choosing which changes to keep.</p>
                    <pre className="whitespace-pre-wrap break-words">
                        {conflict.current_text ?? 'This note was deleted.'}
                    </pre>
                    {conflict.current_sha256 && (
                        <Button
                            variant="secondary"
                            onClick={async () => {
                                if (
                                    await confirm({
                                        title: 'Keep your draft?',
                                        description:
                                            'The next save will replace the disk version shown here.',
                                        confirmText: 'Keep draft',
                                    })
                                ) {
                                    edit({ note: { ...d.note, sha256: conflict.current_sha256! } });
                                    setConflict(null);
                                }
                            }}
                        >
                            Keep draft against this version
                        </Button>
                    )}
                    <Button
                        variant="secondary"
                        onClick={async () => {
                            if (
                                await confirm({
                                    title: 'Discard your draft?',
                                    description: 'Reload the current note from disk.',
                                    confirmText: 'Reload',
                                })
                            ) {
                                setConflict(null);
                                void form.reload();
                            }
                        }}
                    >
                        Reload from disk
                    </Button>
                </div>
            )}
            {isAdmin && path && (
                <details>
                    <summary>Manage note</summary>
                    <div className="space-y-3 pt-3">
                        <Field label="New title" help="Rename this note without changing its contents.">
                            <TextInput
                                value={rename}
                                maxLength={77}
                                onChange={e => setRename(e.target.value)}
                            />
                        </Field>
                        <Button
                            variant="secondary"
                            disabled={busy || form.dirty || !rename.trim() || rename.trim() === d.title}
                            onClick={() =>
                                operate(async () => {
                                    const target = filename(d.folder, rename);
                                    await axios.patch(
                                        noteUrl(path),
                                        { new_path: target },
                                        match(d.note.sha256)
                                    );
                                    onChanged();
                                    onSelect(target);
                                })
                            }
                        >
                            Rename note
                        </Button>
                        <Button
                            variant="danger"
                            disabled={busy || form.dirty}
                            onClick={() =>
                                operate(async () => {
                                    if (
                                        await confirm({
                                            title: 'Delete this note?',
                                            description: d.title,
                                            confirmText: 'Delete note',
                                            variant: 'destructive',
                                        })
                                    ) {
                                        await axios.delete(noteUrl(path), match(d.note.sha256));
                                        onChanged();
                                        onSelect(null);
                                    }
                                })
                            }
                        >
                            Delete note
                        </Button>
                    </div>
                </details>
            )}
            {isAdmin && path && copies.length > 0 && (
                <section className="space-y-2">
                    <h3>Recovered edits</h3>
                    {copies.map(c => (
                        <Button
                            key={c.id}
                            variant="secondary"
                            disabled={busy || !c.readable}
                            onClick={() =>
                                operate(async () => {
                                    setCopy(
                                        (await axios.get(api + '/recovered/' + c.id, { params: { path } }))
                                            .data
                                    );
                                })
                            }
                        >
                            Inspect recovered copy ({c.size} bytes)
                        </Button>
                    ))}
                    {copy && (
                        <>
                            <pre className="whitespace-pre-wrap break-words">{copy.text}</pre>
                            <Button
                                disabled={busy || !copy.copy.sha256}
                                variant="secondary"
                                onClick={() =>
                                    operate(async () => {
                                        if (
                                            await confirm({
                                                title: 'Acknowledge this recovered copy?',
                                                description:
                                                    'Choose Acknowledge to remove this backup copy after saving anything you need from it. Your current note stays in place.',
                                                confirmText: 'Acknowledge',
                                            })
                                        ) {
                                            await axios.delete(api + '/recovered/' + copy.copy.id, {
                                                params: { path },
                                                ...match(copy.copy.sha256!),
                                            });
                                            setCopy(null);
                                            setAcknowledged(ids => [...ids, copy.copy.id]);
                                        }
                                    })
                                }
                            >
                                Acknowledge inspected copy
                            </Button>
                        </>
                    )}
                </section>
            )}
            {otherError && <p role="alert">{otherError}</p>}
            </SettingsPage>
        </section>
    );
}
