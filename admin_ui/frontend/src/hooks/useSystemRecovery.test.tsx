// @vitest-environment jsdom
import { act, renderHook } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import axios from 'axios';
import { toast } from 'sonner';
import { useSystemRecovery } from './useSystemRecovery';
vi.mock('axios');
vi.mock('sonner',()=>({toast:{warning:vi.fn(),error:vi.fn(),success:vi.fn()}}));
describe('ARI recovery structured restart result',()=>{
    it.each(['recovered','failed','unavailable'])('does not claim restart or reload credentials after %s',async recovery_status=>{
        vi.clearAllMocks();
        const reconnect=vi.fn();
        const data={status:'warning',success:false,method:'docker-compose',recovery_status,service_available:recovery_status==='recovered',health_status:'not_checked',message:'The replacement did not become ready.',host_command:'docker compose -p fixture up -d ai_engine',error_output:'',recovery_output:''};
        vi.mocked(axios.post).mockResolvedValue({status:200,data});
        const {result}=renderHook(()=>useSystemRecovery({onReconnect:reconnect}));
        await act(async()=>result.current.handleReconnectAri());
        expect(reconnect).not.toHaveBeenCalled();
        expect(toast.success).not.toHaveBeenCalled();
        expect(recovery_status==='recovered'?toast.warning:toast.error).toHaveBeenCalledWith(data.message,{description:data.host_command});
        expect(result.current.reconnectingAri).toBe(false);
    });
    it('allows the exact successful recreate payload to finish normally', async()=>{
        vi.clearAllMocks();
        const reconnect=vi.fn();
        vi.mocked(axios.post).mockResolvedValue({status:200,data:{status:'success',method:'docker-compose',output:'Service recreated',health_status:'healthy',recovery_status:'not_needed',service_available:true}});
        const {result}=renderHook(()=>useSystemRecovery({onReconnect:reconnect}));
        await act(async()=>result.current.handleReconnectAri());
        expect(reconnect).toHaveBeenCalledOnce();
        expect(toast.success).toHaveBeenCalledWith('AI Engine restarted',expect.any(Object));
        expect(toast.warning).not.toHaveBeenCalled();expect(toast.error).not.toHaveBeenCalled();
    });
});
