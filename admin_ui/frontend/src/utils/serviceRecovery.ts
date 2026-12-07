import { toast } from 'sonner';

const fallbackMessage = 'The new service did not become ready.';
const fallbackRemediation = 'Keep calls paused. Review and undo saved changes before trying another restart. Check the service status and get upgrade help if recovery is unavailable.';
const pendingNotice = 'The new settings are still saved and will apply when this service next reloads its settings.';

type ServiceRecovery = {
    status?: unknown;
    recovery_status?: unknown;
    message?: unknown;
    service_available?: unknown;
    settings_pending?: unknown;
    remediation?: unknown;
    inspection_command?: unknown;
    host_command?: unknown;
};

const nonempty = (value: unknown): string | undefined =>
    typeof value === 'string' && value.trim() ? value : undefined;

function presentation(data: ServiceRecovery | null | undefined) {
    if (!data || data.status !== 'warning' || !['recovered', 'failed', 'not_needed', 'unavailable'].includes(String(data.recovery_status))) return null;
    const message = nonempty(data.message) || fallbackMessage;
    // host_command is a forward operation. Repeating it can reapply the failing
    // settings; only the backend's separate read-only inspection is guidance.
    const description = [data.settings_pending === true ? pendingNotice : undefined,
        nonempty(data.remediation) || fallbackRemediation, nonempty(data.inspection_command)]
        .filter(Boolean).join('\n');
    return { message, description };
}

/** Recovery is a completed attempt, not a successful application or permission to force. */
export function serviceRecoveryMessage(data: ServiceRecovery | null | undefined): string | null {
    const result = presentation(data);
    return result ? `${result.message}\n${result.description}` : null;
}

export function showServiceRecovery(data: ServiceRecovery | null | undefined): boolean {
    const result = presentation(data);
    if (!result) return false;
    const notify = (data?.recovery_status === 'recovered' || (data?.recovery_status === 'not_needed' && data?.service_available === true)) ? toast.warning : toast.error;
    notify(result.message, { description: result.description });
    return true;
}

/** A verified refusal is distinct from a completed recovery attempt. */
export function serviceRefusalMessage(detail: unknown, fallback?: unknown): string {
    if (nonempty(detail)) return detail as string;
    if (detail && typeof detail === 'object') {
        const refusal = detail as { message?: unknown; remediation?: unknown; inspection_command?: unknown };
        const message = nonempty(refusal.message);
        if (message) return [message, nonempty(refusal.remediation), nonempty(refusal.inspection_command)]
            .filter(Boolean).join('\n');
    }
    return nonempty(fallback) || 'The service operation was refused. Check the service status before retrying.';
}
