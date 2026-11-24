import type {SaveResult, RevisionReceipt} from './useSettingsForm';

type ServerStep = {service: string; method: string; waits_for_calls?: boolean};
type ServerReceipt = RevisionReceipt & {apply_plan?: {steps: ServerStep[]} | null};
export interface SettingsResponse {
    save_receipt?: {revisions?: ServerReceipt[]; history?: 'unavailable'};
    apply_plan?: ServerStep[];
    recommended_apply_method?: string;
}

export function settingsSaveResult(data: SettingsResponse): SaveResult {
    const receipt = data.save_receipt;
    const steps = data.apply_plan ?? receipt?.revisions?.flatMap(row => row.apply_plan?.steps ?? []);
    return {
        revisions: receipt?.revisions,
        history: receipt?.history,
        applyPlan: steps ? {steps: steps.map(step => ({
            kind: step.method === 'hot_reload' ? 'hot_reload' : 'restart',
            target: step.service,
            waitsForCalls: step.waits_for_calls,
        }))} : undefined,
    };
}
