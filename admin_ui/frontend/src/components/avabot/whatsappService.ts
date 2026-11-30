import { useCallback, useEffect, useRef, useState } from 'react';
import { controlWhatsappService, httpStatus, whatsappService, type WhatsAppService } from '../../api/avaBotOnboarding';

/** WhatsApp service state; polls every 3 s while a start or stop is running. */
export function useWhatsAppService() {
    const [service, setService] = useState<WhatsAppService | null>(null);
    const [failed, setFailed] = useState(false);
    const seq = useRef(0);
    const read = useCallback(async () => {
        const n = ++seq.current;
        try { const data = await whatsappService(); if (n === seq.current) { setService(data); setFailed(false); } }
        catch { if (n === seq.current) setFailed(true); }
    }, []);
    useEffect(() => { const current = seq; void read(); return () => { current.current++; }; }, [read]);
    const busy = service?.state === 'starting' || service?.state === 'stopping';
    useEffect(() => {
        if (!busy) return;
        const timer = window.setInterval(() => void read(), 3000);
        return () => window.clearInterval(timer);
    }, [busy, read]);
    const control = useCallback(async (action: 'start' | 'stop') => {
        try { const data = await controlWhatsappService(action); setService(old => ({...old, ...data})); }
        catch (error) { if (httpStatus(error) !== 409) { setFailed(true); return; } setService(old => ({...old, state: action === 'start' ? 'starting' : 'stopping'})); }
        void read();
    }, [read]);
    return {service, failed, read, control};
}

export function serviceProblem(service: WhatsAppService | null) {
    if (service?.state !== 'failed') return '';
    return service.error === 'docker_unavailable' ? 'Ask the person who runs this server to start Docker.' : 'The WhatsApp service did not start.';
}
