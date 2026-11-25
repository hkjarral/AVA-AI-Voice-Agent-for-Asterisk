import { describe, it, expect, vi, beforeEach } from 'vitest';
const { warning, error } = vi.hoisted(() => ({warning:vi.fn(),error:vi.fn()}));
vi.mock('sonner', () => ({toast:{warning,error}}));
import { showServiceRecovery, serviceRecoveryMessage } from './serviceRecovery';
describe('normal service recovery results', () => {
    beforeEach(() => vi.clearAllMocks());
    it.each(['recovered','failed'])('does not turn HTTP 200 %s recovery into success or an active-call force prompt', recovery_status => {
        const data={status:'warning',recovery_status,service_available:recovery_status==='recovered',message:'The new engine was not ready.',host_command:'cd /srv/ava && docker compose -p ava up -d ai_engine'};
        expect(showServiceRecovery(data)).toBe(true);
        const notify=recovery_status==='recovered'?warning:error;
        expect(notify).toHaveBeenCalledOnce();
        expect(notify).toHaveBeenCalledWith(data.message,{description:data.host_command});
        expect(serviceRecoveryMessage(data)).toBe(`${data.message}\n${data.host_command}`);
    });
    it('handles a failed dispatch that left the old service running without a force prompt', () => {
        expect(showServiceRecovery({status:'warning',recovery_status:'not_needed',service_available:true,message:'The prior service is still running.'})).toBe(true);
        expect(warning).toHaveBeenCalledWith('The prior service is still running.',{description:undefined});
    });
    it('shows a missing-message fallback and the host command only once', () => {
        expect(showServiceRecovery({status:'warning',recovery_status:'failed',host_command:'exact host command'})).toBe(true);
        expect(error).toHaveBeenCalledWith('The new service did not become ready. Check the service status before retrying.',{description:'exact host command'});
    });
    it('passes the exact ordinary successful recreate payload through without reporting recovery', () => {
        const data={status:'success',method:'docker-compose',output:'Service recreated',health_status:'healthy',recovery_status:'not_needed',service_available:true};
        expect(showServiceRecovery(data)).toBe(false);
        expect(serviceRecoveryMessage(data)).toBeNull();
        expect(warning).not.toHaveBeenCalled();expect(error).not.toHaveBeenCalled();
    });
    it('reports the exact unavailable failure payload as failed recovery', () => {
        const data={status:'warning',success:false,method:'docker-compose',message:'AVA could not start this service. Check its configuration and run the provided command on the server.',service:'ai_engine',service_available:false,recovery_status:'unavailable',error_output:'',recovery_output:'',health_status:'not_checked',host_command:'cd /srv/ava && docker compose -p ava -f docker-compose.yml up -d --force-recreate ai_engine'};
        expect(showServiceRecovery(data)).toBe(true);
        expect(error).toHaveBeenCalledWith(data.message,{description:data.host_command});
    });
    it('leaves active-call warnings and successful restarts to their callers', () => {
        for (const data of [{status:'warning',message:'Calls active'},{status:'success'},null]) {
            expect(showServiceRecovery(data)).toBe(false);
            expect(serviceRecoveryMessage(data)).toBeNull();
        }
        expect(warning).not.toHaveBeenCalled();expect(error).not.toHaveBeenCalled();
    });
});
