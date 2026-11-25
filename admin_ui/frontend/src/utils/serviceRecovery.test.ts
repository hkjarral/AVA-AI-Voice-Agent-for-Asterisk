import { describe, it, expect, vi, beforeEach } from 'vitest';
const { warning, error } = vi.hoisted(() => ({warning:vi.fn(),error:vi.fn()}));
vi.mock('sonner', () => ({toast:{warning,error}}));
import { showServiceRecovery, serviceRecoveryMessage, serviceRefusalMessage } from './serviceRecovery';

const pending = 'The new settings are still saved and will apply when this service next reloads its settings.';
const remediation = 'Undo the changes on the settings page and save before trying another restart. Keep calls paused until the service is ready.';
const inspection = 'cd /srv/ava && docker compose -p ava -f docker-compose.yml ps ai_engine';
const forward = 'cd /srv/ava && docker compose -p ava -f docker-compose.yml up -d --force-recreate ai_engine';

describe('normal service recovery results', () => {
    beforeEach(() => vi.clearAllMocks());
    it.each(['recovered','failed','unavailable'])('shows saved-setting consequences and safe inspection for %s, never the failing forward command', recovery_status => {
        const data={status:'warning',success:false,method:'docker-compose',recovery_status,service_available:recovery_status==='recovered',health_status:'unhealthy',message:recovery_status==='recovered'?'AVA put the previous image back.':'AVA could not put the previous service back.',settings_pending:true,remediation,inspection_command:inspection,host_command:forward};
        expect(showServiceRecovery(data)).toBe(true);
        const notify=recovery_status==='recovered'?warning:error;
        expect(notify).toHaveBeenCalledOnce();
        expect(notify).toHaveBeenCalledWith(data.message,{description:`${pending}\n${remediation}\n${inspection}`});
        expect(serviceRecoveryMessage(data)).toBe(`${data.message}\n${pending}\n${remediation}\n${inspection}`);
        expect(JSON.stringify(notify.mock.calls)).not.toContain(forward);
    });
    it('does not treat a legacy forward command as a recovery remedy', () => {
        expect(showServiceRecovery({status:'warning',recovery_status:'failed',host_command:forward})).toBe(true);
        expect(JSON.stringify(error.mock.calls)).not.toContain(forward);
        expect(error).toHaveBeenCalledWith('The new service did not become ready.',{description:'Keep calls paused. Review and undo saved changes before trying another restart. Check the service status and get upgrade help if recovery is unavailable.'});
    });
    it('reports a failed dispatch that left the prior service running without a force prompt', () => {
        expect(showServiceRecovery({status:'warning',recovery_status:'not_needed',service_available:true,message:'The prior service is still running.',settings_pending:true,remediation})).toBe(true);
        expect(warning).toHaveBeenCalledWith('The prior service is still running.',{description:`${pending}\n${remediation}`});
    });
    it('passes the exact ordinary successful recreate payload through without reporting recovery', () => {
        const data={status:'success',method:'docker-compose',output:'Service recreated',health_status:'healthy',recovery_status:'not_needed',service_available:true};
        expect(showServiceRecovery(data)).toBe(false);
        expect(serviceRecoveryMessage(data)).toBeNull();
        expect(warning).not.toHaveBeenCalled();expect(error).not.toHaveBeenCalled();
    });
    it('leaves active-call warnings and successful restarts to their callers', () => {
        for (const data of [{status:'warning',message:'Calls active'},{status:'success'},null]) {
            expect(showServiceRecovery(data)).toBe(false);
            expect(serviceRecoveryMessage(data)).toBeNull();
        }
        expect(warning).not.toHaveBeenCalled();expect(error).not.toHaveBeenCalled();
    });
});


describe('verified service refusals', () => {
    it('preserves a plain safe refusal and formats only inspection guidance from an object', () => {
        expect(serviceRefusalMessage('A verified refusal.')).toBe('A verified refusal.');
        expect(serviceRefusalMessage({message:'No restorable image.',remediation:'Check saved identity.',inspection_command:inspection,host_command:forward}))
            .toBe(`No restorable image.\nCheck saved identity.\n${inspection}`);
        expect(serviceRefusalMessage({unexpected:'object'},'Safe fallback.')).toBe('Safe fallback.');
    });
});
