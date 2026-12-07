// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AskAvaDrawer, { openAskAva } from './AskAvaDrawer';
vi.mock('axios');
const ref = { id: 'p_desk', version: 2, content_hash: 'c'.repeat(64), summary: 'Shorten greeting' };
const detail = {
    ...ref,
    target: 'agent:desk',
    kind: 'agent_update',
    state: 'pending',
    changes: [{ path: 'greeting', before: 'Old greeting', after: 'New greeting' }],
    reasons: { greeting: 'Keep the introduction short.' },
    apply_plan: { action: 'next_call', message: 'Applies on the next call.' },
};
beforeEach(() => {
    vi.resetAllMocks();
});
async function show(canApprove = true, proposal: Record<string, unknown> = detail) {
    vi.mocked(axios.get).mockImplementation(async path => ({
        data: path.endsWith('/status') ? { enabled: true } : proposal,
    }));
    vi.mocked(axios.post).mockResolvedValueOnce({
        data: { text: 'A draft is ready.', evidence: [], not_observed: [], model: null, proposals: [ref] },
    });
    render(
        <MemoryRouter>
            <AskAvaDrawer canApprove={canApprove} />
        </MemoryRouter>
    );
    act(() => openAskAva({ question: 'Shorten the greeting', submit: true }));
    await screen.findByText('A draft is ready.');
}
it('reviews the exact server-bound diff and apply advice; approval and Undo use the returned revision', async () => {
    await show();
    expect(await screen.findByText('Old greeting')).toBeVisible();
    expect(screen.getByText('New greeting')).toBeVisible();
    expect(screen.getByText('Agents → desk → Conversation')).toBeVisible();
    expect(screen.getByText('Applies on the next call.')).toBeVisible();
    vi.mocked(axios.post)
        .mockResolvedValueOnce({ data: { applied_revs: [37] } })
        .mockResolvedValueOnce({ data: { revision: 38 } });
    fireEvent.click(screen.getByRole('button', { name: 'Approve & apply' }));
    expect(await screen.findByRole('link', { name: /revision 37/i })).toHaveAttribute(
        'href',
        '/changes?rev=37'
    );
    expect(axios.post).toHaveBeenCalledWith('/api/assistant/proposals/p_desk/approve', {
        version: 2,
        content_hash: ref.content_hash,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/changes/37/undo'));
});
it('dismisses explicitly, using the reviewed version', async () => {
    await show();
    vi.mocked(axios.post).mockResolvedValueOnce({ data: { state: 'rejected' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }));
    expect(await screen.findByText('Dismissed')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/assistant/proposals/p_desk/reject', {
        version: 2,
        content_hash: ref.content_hash,
    });
});
it.each(['expired', 'superseded'])('retains a %s reason without approval', async state => {
    await show(true, { ...detail, state });
    expect(await screen.findByText(new RegExp(state, 'i'))).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Approve & apply' })).toBeNull();
});
it('does not retrieve or display proposals for a viewer', async () => {
    await show(false);
    expect(vi.mocked(axios.get).mock.calls.map(c => c[0])).not.toContain('/api/assistant/proposals/p_desk');
    expect(screen.queryByText('New greeting')).toBeNull();
});
it('refuses an unbound version or secret-bearing diff without rendering the untrusted values', async () => {
    await show(true, {
        ...detail,
        content_hash: 'd'.repeat(64),
        changes: [{ path: 'api_key', before: 'hidden-fixture-before', after: 'hidden-fixture-after' }],
    });
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(screen.queryByText('hidden-fixture-after')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Approve & apply' })).toBeNull();
});

it('shows a classified settings apply step both before approval and from the committed receipt', async () => {
    await show(true, {
        ...detail,
        kind: 'setting_change',
        target: 'yaml',
        changes: [{ path: 'vad.enabled', before: false, after: true }],
        reasons: { 'vad.enabled': 'Use the configured detector.' },
        apply_plan: { steps: [{ service: 'ai_engine', method: 'hot_reload' }] },
    });
    expect(await screen.findByText('Reload the AI engine')).toBeVisible();
    vi.mocked(axios.post).mockResolvedValueOnce({
        data: {
            applied_revs: [39],
            save_receipt: {
                revisions: [
                    { rev: 39, apply_plan: { steps: [{ service: 'ai_engine', method: 'restart' }] } },
                ],
            },
        },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Approve & apply' }));
    expect(await screen.findByText('Restart the AI engine')).toBeVisible();
});
it('refuses a secret field even when the summary and response have matching versions and hashes', async () => {
    await show(true, {
        ...detail,
        changes: [{ path: 'api_key', before: 'fixture-one', after: 'fixture-two' }],
    });
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(screen.queryByText('fixture-two')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Approve & apply' })).toBeNull();
});

it.each([true, false])('describes the reviewed activation and default outcome (%s)', async becomesDefault => {
    await show(true, {
        ...detail, kind: 'agent_create',
        changes: [
            { path: 'is_active', before: {missing:true}, after: true },
            { path: 'is_default', before: {missing:true}, after: becomesDefault },
        ],
        reasons: { is_active: 'Ordinary creation.', is_default: 'Current routing state.' },
    });
    expect(await screen.findByText('This agent will be active.')).toBeVisible();
    expect(screen.getByText(becomesDefault ? 'This agent will become the default.' : 'The existing default agent will stay in place.')).toBeVisible();
});

it('shows ordinary objects containing a missing key as reviewed data', async () => {
    await show(true, {
        ...detail,
        changes: [{path: 'greeting', before: {missing: false}, after: {missing: true, label: 'keep'}}],
    });
    expect(await screen.findByText(/"missing": false/)).toBeVisible();
    expect(screen.getByText(/"label": "keep"/)).toBeVisible();
});

const originReasons = ['created on another installation or before its key changed', 'created before this version'];
it.each(originReasons)('explains restored drafts that were %s', async reason => {
    await show(true, { ...detail, state: 'superseded', fail_reason: reason });
    expect(await screen.findByText('This draft was ' + reason + '.')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Approve & apply' })).toBeNull();
});
it('shows the origin if the journal changes after the card loads', async () => {
    await show();
    vi.mocked(axios.post).mockRejectedValueOnce({response:{status:409,data:{detail:{
        state:'superseded',reason:originReasons[0],
    }}}});
    fireEvent.click(await screen.findByRole('button', {name:'Approve & apply'}));
    expect(await screen.findByText('This draft was ' + originReasons[0] + '.')).toBeVisible();
});
