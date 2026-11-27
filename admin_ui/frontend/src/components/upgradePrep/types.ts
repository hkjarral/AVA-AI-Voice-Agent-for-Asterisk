/** Canonical prepare8 schema-1 presentation contract. */
export type PreparationItemId =
    'server' | 'ownership' | 'accounts' | 'config_agents' | 'active_calls' | 'backup' | 'target';
export interface PreparationItem {
    id: PreparationItemId;
    state: 'not_checked' | 'not_observed' | 'pass' | 'attention' | 'fail';
    reason: string;
    actions: string[];
    checked_at: string | null;
    counts?: Record<string, number>;
}
export interface PreparationReport {
    schema_version: 1;
    items: PreparationItem[];
    can_record: false;
    can_upgrade: false;
}
