import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { useEffect, useState } from 'react';
import axios from 'axios';
import { Button, Field, Select, TextInput, TextArea } from '../ui';
import { api, detail } from './model';
type Preview = {
    id: string;
    filename: string;
    status: string;
    kind: string;
    markdown: string;
    warnings: string[];
    refusal: string | null;
};
export function UploadPreview({
    folders,
    onAccepted,
}: {
    folders: string[];
    onAccepted: (path: string) => void;
}) {
    const { confirm } = useConfirmDialog();
    const [file, setFile] = useState<File | null>(null);
    const [check, setCheck] = useState<{ status: string; message: string } | null>(null);
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        let current = true;
        const unknown = { status: 'unknown', message: 'AVA could not check this server for file import. Choose New note to type or paste text, or check again.' };
        axios.get(api + '/import-check')
            .then(({ data }) => {
                if (current) setCheck(data && typeof data.message === 'string' ? data : unknown);
            })
            .catch(() => { if (current) setCheck(unknown); });
        return () => { current = false; };
    }, [attempt]);
    const [item, setItem] = useState<Preview | null>(null);
    const [text, setText] = useState(''),
        [title, setTitle] = useState(''),
        [source, setSource] = useState(''),
        [effective, setDate] = useState(''),
        [folder, setFolder] = useState('General');
    const [busy, setBusy] = useState(false),
        [error, setError] = useState('');
    async function upload(file: File) {
        setBusy(true);
        setError('');
        try {
            const { data } = await axios.post<Preview>(api + '/uploads', file, {
                params: { filename: file.name },
                headers: { 'Content-Type': 'application/octet-stream' },
            });
            setItem(data);
            setText(data.markdown);
            setTitle(file.name.replace(/\.[^.]+$/, ''));
            setSource('');
            setDate('');
            setFolder('General');
        } catch (e) {
            setError(detail(e, 'Upload failed. Check the file format and try again.'));
        } finally {
            setBusy(false);
        }
    }
    async function finish(accept: boolean) {
        if (!item) return;
        if (!accept && !await confirm({title:'Discard this converted text?',description:'Nothing has been saved.',confirmText:'Discard'})) return;
        setBusy(true);
        setError('');
        try {
            if (accept) {
                const { data } = await axios.post(api + '/uploads/' + item.id + '/accept', {
                    title: title.trim(),
                    folder,
                    source: source.trim() || null,
                    effective: effective || null,
                    text,
                });
                setItem(null);
                onAccepted(data.path);
            } else {
                await axios.delete(api + '/uploads/' + item.id);
                setItem(null);
            }
        } catch (e) {
            setError(detail(e, 'Could not finish this upload. Your preview is still here.'));
        } finally {
            setBusy(false);
        }
    }
    return (
        <section aria-label="Upload preview" className="space-y-3 rounded-xl border border-border p-4">
            <h2 className="text-lg font-semibold">Import a document</h2>
            <p className="text-sm text-muted-foreground">UTF-8 text, Markdown, CSV, DOCX, XLSX and selectable-text PDF · up to 20 MiB.</p>
            <p role="status">{check?.message ?? 'Checking document converter…'}</p>
            <Button variant="secondary" disabled={busy} onClick={()=>{setCheck(null);setAttempt(n=>n+1);}}>Check again</Button>
            <a className="ml-3 text-sm text-primary underline" href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/knowledge-upload.md" target="_blank" rel="noreferrer">Import guide</a>
            {!item && <div className="flex flex-wrap items-end gap-3"><Field label="Upload a file" help="Choose a supported file, then upload it to review the converted text."><TextInput type="file" disabled={busy} onChange={e=>setFile(e.target.files?.[0] ?? null)}/></Field><Button disabled={busy || !file || check?.status !== 'ready'} onClick={()=>{if(file) void upload(file);}}>Upload</Button></div>}
            {busy && <p role="status">Processing document…</p>}
            {item && (
                <>
                    <h3 className="font-semibold break-words">{item.filename}</h3>
                    {item.warnings.map((w, i) => (
                        <p key={i} className="text-warning">
                            {w}
                        </p>
                    ))}
                    {item.status === 'refused' ? (
                        <p role="alert">
                            {item.refusal || 'AVA could not read this file. Choose New note and paste the text, or try a document with selectable text.'}
                        </p>
                    ) : (
                        <>
                            <Field label="Title" help="The note name shown in the vault.">
                                <TextInput
                                    value={title}
                                    maxLength={77}
                                    onChange={e => setTitle(e.target.value)}
                                />
                            </Field>
                            <Field label="Folder" help="Choose the folder agents may search.">
                                <Select value={folder} onChange={e => setFolder(e.target.value)}>
                                    {folders.map(f => (
                                        <option key={f}>{f}</option>
                                    ))}
                                </Select>
                            </Field>
                            <Field label="Source label" help="A short label identifying where this information came from.">
                                <TextInput
                                    value={source}
                                    maxLength={256}
                                    onChange={e => setSource(e.target.value)}
                                />
                            </Field>
                            <Field label="Effective date" help="The date this information starts to apply. AVA can mention it when answering.">
                                <TextInput
                                    type="date"
                                    value={effective}
                                    onChange={e => setDate(e.target.value)}
                                />
                            </Field>
                            <Field
                                label="Note text" help="Review and edit the converted document before saving it."
                                hint="Page, sheet and row labels in the conversion identify the source of each passage."
                            >
                                <TextArea value={text} rows={12} onChange={e => setText(e.target.value)} />
                            </Field>
                            <Button
                                disabled={busy || !title.trim() || !text.trim()}
                                onClick={() => finish(true)}
                            >
                                Accept note
                            </Button>
                        </>
                    )}
                    <Button variant="secondary" disabled={busy} onClick={() => finish(false)}>
                        Discard
                    </Button>
                </>
            )}
            {error && <p role="alert">{error}</p>}
        </section>
    );
}
