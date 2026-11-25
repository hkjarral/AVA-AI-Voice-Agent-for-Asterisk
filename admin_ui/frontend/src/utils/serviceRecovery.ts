import { toast } from 'sonner';

const fallbackMessage = 'The new service did not become ready. Check the service status before retrying.';

type ServiceRecovery = {
    status?: unknown;
    recovery_status?: unknown;
    message?: unknown;
    service_available?: unknown;
    host_command?: unknown;
};

/** Recovery is a completed attempt, not a successful application or permission to force. */
export function serviceRecoveryMessage(data: ServiceRecovery | null | undefined): string | null {
    if (!data || data.status !== 'warning' || !['recovered', 'failed', 'not_needed', 'unavailable'].includes(String(data.recovery_status))) return null;
    const message = typeof data.message === 'string' && data.message.trim()
        ? data.message : fallbackMessage;
    return typeof data.host_command === 'string' && data.host_command.trim()
        ? `${message}\n${data.host_command}` : message;
}

export function showServiceRecovery(data: ServiceRecovery | null | undefined): boolean {
    const message = serviceRecoveryMessage(data);
    if (message === null) return false;
    const command = typeof data?.host_command === 'string' && data.host_command.trim() ? data.host_command : undefined;
    const notify = (data?.recovery_status === 'recovered' || (data?.recovery_status === 'not_needed' && data?.service_available === true)) ? toast.warning : toast.error;
    notify(typeof data?.message === 'string' && data.message.trim() ? data.message : fallbackMessage,
        { description: command });
    return true;
}
