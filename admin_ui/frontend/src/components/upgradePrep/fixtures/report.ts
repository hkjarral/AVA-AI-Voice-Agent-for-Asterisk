import type { PreparationReport } from '../types';
export const report: PreparationReport = {
    schema_version: 2,
    checked_at: '2026-12-03T12:00:00Z',
    generation: 'a'.repeat(64),
    target: {
        state: 'resolved',
        ref: 'v8.0.0',
        commit: 'b'.repeat(40),
        reason: 'target_readiness_available',
    },
    items: [
        ['server', 'server_available'],
        ['ownership', 'ownership_matches'],
        ['accounts', 'accounts_readable'],
        ['config_agents', 'config_agents_compatible'],
        ['active_calls', 'calls_idle'],
        ['backup', 'backup_unavailable'],
        ['target', 'target_readiness_available'],
    ].map(([id, reason]) => ({
        id,
        reason,
        state: id === 'backup' ? 'not_observed' : 'pass',
        checked_at: '2026-12-03T12:00:00Z',
        actions: [],
        ...(id === 'active_calls' ? { counts: { active_calls: 0 } } : {}),
    })) as PreparationReport['items'],
    backup: {
        state: 'not_verified',
        reason: 'not_found',
        path: null,
        completed_at: null,
        age_seconds: null,
        provenance: 'none',
    },
    record: { id: null, expires_at: null, state: 'absent' },
    can_record: true,
    can_upgrade: false,
};
