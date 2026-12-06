// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import SetupPanel, { TestExtensionSetup } from './SetupPanel';
import AsteriskPage from '../../pages/System/AsteriskPage';
import { canVisitPage } from '../../auth/pageAccess';

vi.mock('axios');
const target = { target: 'dialplan', path: '/etc/asterisk/extensions_custom.conf' };
const detection = {
    mode: 'automatic',
    reason: 'ready',
    already_connected: true,
    missing: ['dialplan'],
    guidance: 'Existing access will be preserved.',
};
const setup = {
    detection,
    open_run: null,
    guided_files: [],
    undo_targets: [target],
    undo_proof: 'f'.repeat(64),
};
const report = {
    checks: [
        {
            id: 'firewall',
            title: 'Host firewall',
            status: 'unknown',
            detail: 'Host policy unavailable.',
            fix: '',
            source: 'Asterisk host',
        },
    ],
    ports: [{ id: 'rtp', protocol: 'UDP', port: 18080, end_port: 18089, purpose: 'RTP media' }],
};
const change = {
    ...target,
    changed: true,
    needs_decision: true,
    masked_preview: '[ava-desk]\nexten => s,1,Answer()',
    masked_diff: '+[ava-desk]',
    warnings: ['Operator edit found.'],
};
const preview = { plan_id: 'b'.repeat(32), plan: { targets: [change], status: 'needs_decision' } };
const steps = [{ name: 'capture', outcome: 'pass', detail: 'Captured files.' }];
const run = {
    run_id: 'a'.repeat(32),
    steps,
    outcome: 'applied',
    message: 'Managed files applied.',
};
let current: object, result: object;
const get = vi.mocked(axios.get),
    post = vi.mocked(axios.post);
beforeEach(() => {
    vi.clearAllMocks();
    current = setup;
    result = run;
    get.mockImplementation(async url => {
        if (url === '/api/pbx/detect') return { data: current };
        if (url === '/api/system/connection-check') return { data: report };
        if (url === '/api/agents')
            return {
                data: [{ slug: 'desk', display_name: 'Front desk', is_active: 1, is_default: 1 }],
            };
        if (url === '/api/pbx/audio-confirmation') return { data: { confirmation: null } };
        if (url === '/api/pbx/selftest/' + run.run_id)
            return {
                data: {
                    test_run_id: run.run_id,
                    finished: true,
                    route_reached: { status: 'pass', detail: 'Route observed.' },
                    test_audio_exchanged: { status: 'unknown', detail: 'No media observation.' },
                    cleanup: { status: 'pass', detail: 'Released.' },
                },
            };
        throw Error('Unexpected read ' + url);
    });
    post.mockImplementation(async url => {
        if (url === '/api/pbx/plan') return { data: preview };
        if (url === '/api/pbx/selftest') return { data: { test_run_id: run.run_id } };
        if (url === '/api/pbx/confirm-audio')
            return {
                data: {
                    confirmation: {
                        confirmed_by: 'operator',
                        confirmed_at: '2026-11-01T11:00:00Z',
                    },
                },
            };
        return { data: result };
    });
});
const button = (name: string) => screen.getByRole('button', { name });
it('reviews exact paths and masked content, gates both consents and sends only the approved plan', async () => {
    render(<SetupPanel location="wizard" canManage />);
    expect(await screen.findByText('Already connected')).toBeVisible();
    fireEvent.click(button('Preview changes'));
    expect(await screen.findByText(change.masked_preview, { normalizer: v => v })).toBeVisible();
    expect(screen.getByText(change.path)).toBeVisible();
    expect(button('Apply changes')).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'I approve these changes' }));
    expect(button('Apply changes')).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Replace the edited AVA block' }));
    fireEvent.click(button('Apply changes'));
    expect(await screen.findByText('Setup applied')).toBeVisible();
    expect(screen.getByText('Captured files.')).toBeVisible();
    expect(post.mock.calls).toEqual([
        ['/api/pbx/plan', {}],
        ['/api/pbx/apply', { plan_id: preview.plan_id, consent: true, replace_edit: true }],
    ]);
    expect(screen.queryByRole('button', { name: 'Review undo' })).toBeNull();
});
it('shows rollback failure, the actual recovery instructions and no successful state', async () => {
    current = {
        ...setup,
        detection: null,
        open_run: { run_id: run.run_id, state: 'interrupted', step: 'restore', steps },
    };
    result = {
        ...run,
        outcome: 'rollback_failed',
        message: 'Could not restore the block.',
        recovery: {
            instructions: 'Preserve the intervening edit.',
            files: [
                {
                    ...target,
                    state: 'unverified',
                    preimage: '/private/preimage',
                    preimage_sha256: 'abc',
                    commands: ['inspect recorded copy'],
                },
            ],
        },
    };
    render(<SetupPanel location="asterisk" canManage />);
    expect(await screen.findByText('Interrupted setup')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Preview changes' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Run agent test' })).toBeNull();
    fireEvent.click(button('Finish cleaning up'));
    expect(await screen.findByText('Rollback failed')).toBeVisible();
    expect(screen.getByText('Preserve the intervening edit.')).toBeVisible();
    expect(screen.getByText('inspect recorded copy')).toBeVisible();
    expect(screen.queryByText('Setup applied')).toBeNull();
    expect(post.mock.calls).toEqual([['/api/pbx/resolve', { run_id: run.run_id }]]);
});
it('lists the recorded undo targets and requires a distinct confirmation', async () => {
    render(<SetupPanel location="asterisk" canManage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Review undo' }));
    expect(screen.getByText(target.path)).toBeVisible();
    expect(button('Undo recorded changes')).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'I approve removing these changes' }));
    fireEvent.click(button('Undo recorded changes'));
    await waitFor(() =>
        expect(post.mock.calls).toEqual([
            ['/api/pbx/undo', { consent: true, expected_ownership: setup.undo_proof }],
        ])
    );
});
it('displays server-supplied guided text and verifies without an apply request', async () => {
    current = {
        ...setup,
        detection: { ...detection, mode: 'guided_remote' },
        guided_files: [
            {
                path: '/etc/asterisk/extensions.conf',
                text: '#include extensions_custom.conf',
                instruction: 'Add only if absent.',
            },
        ],
    };
    render(<SetupPanel location="wizard" canManage />);
    expect(await screen.findByText('#include extensions_custom.conf')).toBeVisible();
    expect(screen.getByText('Add only if absent.')).toBeVisible();
    const guide = screen.getByRole('region', {name: 'Guided PBX instructions'});
    expect(guide.querySelectorAll('ol').length).toBeGreaterThanOrEqual(3);
    expect(guide).toHaveTextContent('Asterisk REST Interface Users');
    expect(guide).toHaveTextContent('ARI Username');
    expect(guide).toHaveTextContent('Apply Config');
    expect(guide).toHaveTextContent('dialplan reload');
    fireEvent.click(button('Verify'));
    await waitFor(() =>
        expect(
            get.mock.calls.filter(([url]) => url === '/api/system/connection-check')
        ).toHaveLength(2)
    );
    expect(screen.getByText('Not checked from here')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Apply changes' })).toBeNull();
    expect(post).not.toHaveBeenCalled();
});
it('permits a configuration viewer on Asterisk and only fetches viewer status', async () => {
    expect(canVisitPage('/asterisk', { isAdmin: false, capabilities: ['config.read'] })).toBe(true);
    expect(canVisitPage('/asterisk', { isAdmin: false, capabilities: [] })).toBe(false);
    render(<AsteriskPage isAdmin={false} />);
    expect(await screen.findByText('Host firewall')).toBeVisible();
    expect(screen.getByText('18080–18089')).toBeVisible();
    expect(get.mock.calls.map(([url]) => url).sort()).toEqual(['/api/call-ava', '/api/pbx/catalog/settings', '/api/system/connection-check']);
    expect(screen.queryByRole('button', { name: 'Preview changes' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Review undo' })).toBeNull();
    expect(post).not.toHaveBeenCalled();
});
it('keeps the machine and human results independent and records confirmation only after a real call', async () => {
    render(<SetupPanel location="asterisk" canManage />);
    await screen.findByRole('option', { name: 'Front desk' });
    await waitFor(() =>
        expect(get).toHaveBeenCalledWith('/api/pbx/audio-confirmation', {
            params: { agent: 'desk' },
        })
    );
    fireEvent.click(button('Run agent test'));
    expect(await screen.findByText('Route observed.')).toBeVisible();
    expect(screen.getByText('No media observation.')).toBeVisible();
    expect(screen.getByText('A person confirmed two-way audio')).toBeVisible();
    expect(screen.getByText(/outside trunk/)).toBeVisible();
    expect(button('Save audio confirmation')).toBeDisabled();
    fireEvent.click(
        screen.getByRole('checkbox', { name: 'I heard audio in both directions on a real call' })
    );
    fireEvent.click(button('Save audio confirmation'));
    expect(await screen.findByText(/operator.*2026-11-01/)).toBeVisible();
    expect(post.mock.calls).toEqual([
        ['/api/pbx/selftest', { agent: 'desk' }],
        ['/api/pbx/confirm-audio', { agent: 'desk', consent: true }],
    ]);
});

it('shows the actual journal observations while Apply is pending, then shows the rolled-back result', async () => {
    let finish!: (value: unknown) => void;
    post.mockImplementation(async url => {
        if (url === '/api/pbx/plan')
            return {
                data: {
                    ...preview,
                    plan: { status: 'ready', targets: [{ ...change, needs_decision: false }] },
                },
            };
        current = {
            ...setup,
            detection: null,
            open_run: { run_id: run.run_id, state: 'running', step: 'capture', steps },
        };
        return new Promise(resolve => {
            finish = resolve;
        });
    });
    render(<SetupPanel location="asterisk" canManage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Preview changes' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: 'I approve these changes' }));
    fireEvent.click(button('Apply changes'));
    expect(await screen.findByText('Captured files.', {}, { timeout: 2900 })).toBeVisible();
    expect(screen.queryByText('Setup applied')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Finish cleaning up' })).toBeNull();
    current = setup;
    finish({ data: { ...run, outcome: 'rolled_back', message: 'Restored the original files.' } });
    expect(await screen.findByText('Changes rolled back')).toBeVisible();
    expect(post.mock.calls.filter(([url]) => url === '/api/pbx/apply')).toEqual([
        ['/api/pbx/apply', { plan_id: preview.plan_id, consent: true, replace_edit: false }],
    ]);
});
it('retains the saved login, requires a fresh nonempty undo proof, and never creates a plan for the viewer', async () => {
    current = {
        ...setup,
        undo_proof: null,
        detection: { ...detection, mode: 'guided_same_host' },
        guided_credentials: 'Keep the existing working login.',
    };
    render(<SetupPanel location="asterisk" canManage />);
    expect(await screen.findByText('Keep the existing working login.')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Review undo' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Preview changes' })).toBeNull();
    expect(post).not.toHaveBeenCalled();
});
it('discards old agent results and unsubmitted human confirmation when the operator selects a different agent', async () => {
    const previous = get.getMockImplementation()!;
    get.mockImplementation(async (url, options) =>
        url === '/api/agents'
            ? {
                  data: [
                      { slug: 'desk', display_name: 'Front desk', is_active: 1, is_default: 1 },
                      { slug: 'night', display_name: 'Night shift', is_active: 1, is_default: 0 },
                  ],
              }
            : previous(url, options)
    );
    render(<SetupPanel location="asterisk" canManage />);
    await screen.findByRole('option', { name: 'Front desk' });
    fireEvent.click(button('Run agent test'));
    await screen.findByText('Route observed.');
    fireEvent.click(
        screen.getByRole('checkbox', { name: 'I heard audio in both directions on a real call' })
    );
    fireEvent.change(screen.getByLabelText('Agent to test'), { target: { value: 'night' } });
    await waitFor(() =>
        expect(get).toHaveBeenCalledWith('/api/pbx/audio-confirmation', {
            params: { agent: 'night' },
        })
    );
    expect(screen.queryByText('Route observed.')).toBeNull();
    expect(button('Save audio confirmation')).toBeDisabled();
    expect(post.mock.calls).toEqual([['/api/pbx/selftest', { agent: 'desk' }]]);
});

it('reads a failed rollback recovery record after reload without requesting another write', async () => {
    current = {
        open_run: {
            run_id: run.run_id,
            state: 'rollback_failed',
            step: 'restore',
            steps,
            recovery: {
                instructions: 'Check the preserved copy before restoring.',
                preimage_directory: '/private/copy',
                files: [],
            },
        },
    };
    render(<SetupPanel location="asterisk" canManage />);
    expect(await screen.findByText('Check the preserved copy before restoring.')).toBeVisible();
    expect(screen.queryByText('Setup applied')).toBeNull();
    expect(post).not.toHaveBeenCalled();
});

it.each([true, false])(
    'checks ownership of a running journal before cleanup (active = %s)',
    async active => {
        current = {
            open_run: {
                run_id: run.run_id,
                state: 'running',
                step: 'capture',
                operation_active: active,
                steps,
            },
        };
        render(<SetupPanel location="asterisk" canManage />);
        expect(
            await screen.findByText(
                active ? 'Another setup operation is busy' : 'Interrupted setup'
            )
        ).toBeVisible();
        expect(Boolean(screen.queryByRole('button', { name: 'Finish cleaning up' }))).toBe(!active);
        expect(post).not.toHaveBeenCalled();
    }
);

it('shows the damaged-journal recovery directory and read-only inspection steps without offering automatic repair', async () => {
    current = {
        journal_damaged: true,
        manual_recovery: {
            instructions: 'Compare with the last verified backup.',
            preimage_directory: '/private/fixture',
            files: [],
            commands: ['inspect backup manifest'],
        },
    };
    render(<SetupPanel location="asterisk" canManage />);
    expect(await screen.findByText('Setup journal damaged')).toBeVisible();
    expect(screen.getByText('Compare with the last verified backup.')).toBeVisible();
    expect(screen.getByText('inspect backup manifest')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Finish cleaning up' })).toBeNull();
    expect(post).not.toHaveBeenCalled();
});

it('previews an operator-selected number and target before allowing approval', async () => {
    render(<SetupPanel location="asterisk" canManage />);
    fireEvent.change(await screen.findByLabelText('Optional test extension'), {
        target: { value: 'set' },
    });
    const count = post.mock.calls.length;
    fireEvent.change(screen.getByLabelText('Extension number'), { target: { value: '0091' } });
    fireEvent.change(await screen.findByLabelText('Target agent'), { target: { value: 'desk' } });
    expect(post).toHaveBeenCalledTimes(count);
    fireEvent.click(button('Preview changes'));
    await waitFor(() =>
        expect(post).toHaveBeenCalledWith('/api/pbx/plan', {
            test_extension: { number: '0091', agent: 'desk' },
        })
    );
    expect(button('Apply changes')).toBeDisabled();
});

it('scopes the shared extension removal preview to its fixed target', async () => {
    current = { ...setup, test_extensions: [{ number: '0091', agent: 'desk' }] };
    render(<TestExtensionSetup targetAgent="ava-system-phone" canManage />);
    const action = await screen.findByLabelText('Optional test extension');
    expect(screen.queryByText('Installed extension 0091 routes to desk.')).toBeNull();
    expect(button('Preview changes')).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Review undo' })).toBeNull();
    fireEvent.change(action, { target: { value: 'remove' } });
    fireEvent.click(button('Preview changes'));
    await waitFor(() =>
        expect(post).toHaveBeenCalledWith('/api/pbx/plan', {
            test_extension: null,
            extension_target: 'ava-system-phone',
        })
    );
    expect(button('Apply changes')).toBeDisabled();
});

it('sends a built-in slot selector separately from an ordinary Agent slug',async()=>{
    render(<TestExtensionSetup targetAgent="ava-system-phone" systemPhone canManage/>);
    fireEvent.change(await screen.findByLabelText('Optional test extension'), {target:{value:'set'}});
    fireEvent.change(screen.getByLabelText('Extension number'), {target:{value:'0092'}});
    fireEvent.click(button('Preview changes'));
    await waitFor(()=>expect(post).toHaveBeenCalledWith('/api/pbx/plan',{
        test_extension:{agent:'ava-system-phone', number:'0092'}, extension_target:'system:call_ava'
    }));
    expect(button('Apply changes')).toBeDisabled();
});

it('presents a copyable internal-only manual phone route on guided installations',async()=>{
    const phone='[ava-system-phone]\nexten => s,1,Stasis(fixture,ava-system-phone)\n same => n,Hangup()';
    current={...setup,detection:{...detection,mode:'guided_remote'},guided_phone_context:phone};
    render(<TestExtensionSetup targetAgent="ava-system-phone" systemPhone canManage/>);
    const input=await screen.findByLabelText('Unused internal extension');
    fireEvent.change(input,{target:{value:'0092'}});
    const block=screen.getByText(/Stasis\(fixture,ava-system-phone\)/);
    const writeText=vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator,'clipboard',{value:{writeText},configurable:true});
    expect(block.textContent).toContain('exten => 0092,1,Goto(ava-system-phone,s,1)');
    fireEvent.click(button('Copy dialplan'));
    await waitFor(()=>expect(writeText).toHaveBeenCalledWith(block.textContent));
    Reflect.deleteProperty(navigator, 'clipboard');
    expect(post).not.toHaveBeenCalled();
});

it('shows the verified socket owner and clears it after a new detection', async () => {
    current = {...setup, detection: {...detection, version: '20.0.0', socket_uid: 991, socket_gid: 992, socket_mode: 0o660}};
    render(<SetupPanel location="asterisk" canManage />);
    expect(await screen.findByText(/user ID 991 and group ID 992/)).toHaveTextContent('0660');
    current = {...setup, detection: {...detection, reason: 'helper_package_missing'}};
    fireEvent.click(screen.getByRole('button', {name: /Run detection again/i}));
    expect(await screen.findByText(/image includes the PBX helper/)).toBeVisible();
    expect(screen.queryByText(/user ID 991/)).toBeNull();
});
