import type {ResourcePreflight} from './StorageCapacity';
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
export interface PreparationBackup {
    state: 'verified' | 'own_backup' | 'not_verified';
    reason: string;
    path: string | null;
    completed_at: string | null;
    age_seconds: number | null;
    provenance: 'distinct_uid' | 'operator_trusted' | 'none';
}
export interface PreparationRecord {
    id: string | null;
    expires_at: string | null;
    state: 'absent' | 'valid' | 'expired' | 'changed' | 'unknown' | 'used';
}
export interface PreparationReport {
    resource_preflight?: ResourcePreflight | null;
    schema_version: 1 | 2;
    checked_at?: string;
    generation?: string | null;
    target?: { state: string; ref: string | null; commit: string | null; reason: string };
    items: PreparationItem[];
    backup?: PreparationBackup;
    record?: PreparationRecord;
    can_record: boolean;
    can_upgrade: boolean;
}
