import { showServiceRecovery, serviceRefusalMessage } from '../utils/serviceRecovery';
import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';

interface Options {
    onReconnect?: () => void;
    onDirectoriesFixed?: () => Promise<void> | void;
}

export function useSystemRecovery({ onReconnect, onDirectoriesFixed }: Options = {}) {
    const [fixingDirectories, setFixingDirectories] = useState(false);
    const [reconnectingAri, setReconnectingAri] = useState(false);

    const handleReconnectAri = async () => {
        setReconnectingAri(true);
        try {
            const res = await axios.post('/api/system/containers/ai_engine/restart?force=false&recreate=true');
            if (showServiceRecovery(res.data)) return;
            if (res.data?.status === 'warning') {
                toast.warning('Active calls detected', { description: 'Restart AI Engine manually when calls finish.' });
            } else {
                toast.success('AI Engine restarted', { description: 'ARI credentials reloaded. Connection will update shortly.' });
            }
            onReconnect?.();
        } catch (err: any) {
            toast.error('Failed to restart AI Engine', { description: serviceRefusalMessage(err?.response?.data?.detail, err?.message || 'Unknown error') });
        } finally {
            setReconnectingAri(false);
        }
    };

    const handleFixDirectories = async () => {
        setFixingDirectories(true);
        try {
            const res = await axios.post('/api/system/directories/fix');
            if (res.data.success) {
                await onDirectoriesFixed?.();
                if (res.data.restart_required) {
                    toast.success('Fixes applied!', { description: 'Container restart may be required for changes to take effect.' });
                } else {
                    toast.success('Fixes applied!');
                }
            } else {
                const errors = Array.isArray(res.data.errors) ? res.data.errors.join(', ') : 'Unknown error';
                toast.error('Some fixes failed', { description: errors });
            }
        } catch (err: any) {
            toast.error('Failed to fix directories', { description: err?.message || 'Unknown error' });
        } finally {
            setFixingDirectories(false);
        }
    };

    return { handleReconnectAri, handleFixDirectories, fixingDirectories, reconnectingAri };
}
