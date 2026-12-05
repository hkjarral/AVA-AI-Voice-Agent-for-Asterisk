import { useState } from 'react';
import { FormSelect } from './FormComponents';
import { copyTextToClipboard } from '../../utils/clipboard';
import {
    isolatedIndexRepairTemplate,
    ownershipRecoveryStage,
    ownershipRecoveryTemplate,
    type RecoveryStage,
} from '../../utils/updateOwnershipRecovery';

export function UpdateOwnershipNotice({ targetRef }: { targetRef?: string }) {
    const [stage, setStage] = useState<RecoveryStage | null>(() =>
        ownershipRecoveryStage(targetRef)
    );
    const [copied, setCopied] = useState(false);
    const template = stage ? ownershipRecoveryTemplate(stage, targetRef) : '';
    const copy = async () => {
        if (!template) return;
        if (!(await copyTextToClipboard(template))) {
            window.prompt('Copy recovery command template:', template);
            return;
        }
        setCopied(true);
    };
    return (
        <section
            role="note"
            aria-label="Update file ownership recovery"
            className="space-y-2 text-sm"
        >
            <h3 className="font-medium">Update file permissions need attention</h3>
            <p>Some update files belong to a different Linux account than this installation.</p>
            <p>First check whether only <code className="rounded bg-muted px-1 font-mono text-foreground">.git/index</code> has the wrong owner. This guarded command inventories Git metadata, updater state and tracked paths before repairing that one file. It refuses broader damage, links and an unverified installation account.</p>
            <details>
                <summary className="cursor-pointer">Smallest repair: isolated index ownership</summary>
                <p>Confirm the installation account and canonical path, pause new calls and verify no update or Git operation is running before using this command. It does not run an update.</p>
                <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-3 font-mono text-xs">{isolatedIndexRepairTemplate}</pre>
            </details>
            <p>For broader ownership damage, use the reviewed recovery below.</p>
            <ol className="list-decimal space-y-1 pl-5">
                <li>Keep new calls paused and confirm that the previous update has stopped.</li>
                <li>
                    Follow the guide and run its recovery steps in an SSH terminal on the AVA
                    server.
                </li>
                <li>
                    Keep the recovery directory and check the result before trying another update.
                </li>
            </ol>
            <p>
                Use the corrected published release or RC tag for the release you were updating to, or the reviewed <code className="rounded bg-muted px-1 font-mono">release/7.7</code> maintenance branch for the first hop.
                Use 7.7.6 for the first hop, or 8.x for the major upgrade. If none is available,
                stop and get upgrade help; do not use the v7.7.5 script or substitute main.
            </p>
            <FormSelect
                label="Recovery target"
                value={stage ?? ''}
                options={[
                    { value: '', label: 'Choose the release you were updating to' },
                    { value: '7.7.6', label: '7.7.6 first hop' },
                    { value: '8', label: '8.x major upgrade' },
                ]}
                onChange={event => {
                    const value = event.target.value;
                    setStage(value === '7.7.6' || value === '8' ? value : null);
                    setCopied(false);
                }}
            />
            {template && (
                <>
                    <p>
                        For the first hop, verify <code className="rounded bg-muted px-1 font-mono">release/7.7</code>; for a published release replace the ref with its verified tag. Replace the path placeholder with your confirmed absolute
                        installation path. The template stops until you replace them.
                    </p>
                    <details>
                        <summary className="cursor-pointer">Recovery command template</summary>
                        <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">
                            {template}
                        </pre>
                    </details>
                    <button
                        type="button"
                        onClick={copy}
                        className="rounded-md border border-border px-3 py-2 hover:bg-accent"
                    >
                        {copied ? 'Template copied' : 'Copy recovery command template'}
                    </button>
                </>
            )}
            <a
                href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#update-file-ownership"
                target="_blank"
                rel="noreferrer"
                className="block text-primary underline"
            >
                Follow the update ownership recovery steps
            </a>
        </section>
    );
}
