import { Button } from '../ui';
import { serviceProblem, useWhatsAppService } from './whatsappService';

const LABELS = {absent: 'Not started', starting: 'Starting…', running: 'Running', failed: 'Did not start', stopping: 'Stopping…'} as const;

/** The WhatsApp service this server runs for linked-device numbers. */
export default function WhatsAppServiceState() {
    const {service, failed, missing, control} = useWhatsAppService();
    const problem = serviceProblem(service);
    const state = service?.state;
    if (missing) return null;
    return <div aria-label="WhatsApp service" role="group" className="flex flex-wrap items-center gap-3 text-sm">
        <span>WhatsApp service · {failed ? 'Unavailable' : state ? LABELS[state] ?? state : 'Checking…'}</span>
        {(state === 'absent' || state === 'failed') && <Button size="sm" variant="secondary" onClick={() => void control('start')}>Start WhatsApp service</Button>}
        {problem && <span role="alert" className="text-danger">{problem}</span>}
    </div>;
}
