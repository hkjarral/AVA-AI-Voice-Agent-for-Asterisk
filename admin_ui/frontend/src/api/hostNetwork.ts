import axios from 'axios';

/** Compose profile of an optional container. */
export type OptionalProfile = 'ava-bot' | 'ava-agent' | 'whatsapp';

export interface HostNetworkFinding { code: string; sentence: string; fixable: boolean; command: string }
export interface HostNetworkCheck {
    profile: OptionalProfile; ok: boolean; findings: HostNetworkFinding[]; freepbx: boolean;
    fixable: boolean; fix_plan: string[]; fallback_command: string;
}
export interface HostNetworkJob { job_id: string; status: string; reason?: string | null; log: string[]; fallback_command: string }

export const TERMINAL = ['succeeded', 'failed', 'refused', 'needs_fix'];

export const checkHostNetwork = async (profile: OptionalProfile, fresh = false) =>
    (await axios.get<HostNetworkCheck | null>(`/api/system/host-network?profile=${profile}${fresh ? '&fresh=true' : ''}`)).data;
/** Sent only after the operator confirmed the named host changes. */
export const startHostNetworkFix = async (profile: OptionalProfile) =>
    (await axios.post<{job_id: string; status: string}>('/api/system/host-network/fix', {profile, confirm: true})).data;
export const hostNetworkFixStatus = async (jobId: string) =>
    (await axios.get<HostNetworkJob>(`/api/system/host-network/fix/${jobId}`)).data;
