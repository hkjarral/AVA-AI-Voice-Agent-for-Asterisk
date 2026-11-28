import { showServiceRecovery, serviceRefusalMessage } from '../../utils/serviceRecovery';
import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import {PageHeader} from '../../components/ui/PageHeader';
import {SaveBar} from '../../components/ui/SaveBar';
import {useYamlSettings} from '../../hooks/useYamlSettings';
import { AlertCircle, RefreshCw, Loader2 } from 'lucide-react';
import { YamlErrorBanner } from '../../components/ui/YamlErrorBanner';
import { BargeInFields } from './BargeInFields';
import { useRestartRequired } from '../../hooks/useRestartRequired';

const BargeInPage = () => {
    const { restartRequired, refetch } = useRestartRequired();
    const [restartingEngine, setRestartingEngine] = useState(false);
    const [applyMethod, setApplyMethod] = useState<string>('restart');


    const {form, config, yamlError, setConfig} = useYamlSettings(response => {
        setApplyMethod(response.recommended_apply_method || 'restart');
        void refetch();
    });

    const handleApplyAIEngine = async (force: boolean = false) => {
        setRestartingEngine(true);
        try {
            // Prefer hot-reload (no dropped calls) when the backend says it suffices (MED-R1).
            if (applyMethod === 'hot_reload') {
                const response = await axios.post('/api/system/containers/ai_engine/reload');

                if (response.data?.restart_required) {
                    setApplyMethod('restart');
                    await refetch();
                    toast.warning('Hot reload applied partially', { description: response.data.message || 'Restart AI Engine to fully apply changes' });
                    return;
                }

                if (response.data?.status === 'success') {
                    await refetch();
                    toast.success('AI Engine hot reloaded! Changes are now active.');
                    return;
                }

                toast.info(`Hot reload response: ${response.data?.message || 'unknown status'}`);
                return;
            }

            const response = await axios.post(`/api/system/containers/ai_engine/restart?force=${force}`);

            if (showServiceRecovery(response.data)) return;
            if (response.data.status === 'warning') {
                if (!force) {
                    const confirmForce = window.confirm(
                        `${response.data.message}\n\nDo you want to force restart anyway? This may disconnect active calls.`
                    );
                    if (confirmForce) {
                        await handleApplyAIEngine(true);
                    }
                    return;
                }
                toast.warning(response.data.message, { description: 'Force restart is still blocked.' });
                return;
            }

            if (response.data.status === 'degraded') {
                toast.warning('AI Engine restarted but may not be fully healthy', { description: response.data.output || 'Please verify manually' });
                return;
            }

            if (response.data.status === 'success') {
                await refetch();
                toast.success('AI Engine restarted! Changes are now active.');
            }
        } catch (error: unknown) {
            const failure = error as { response?: { data?: { detail?: unknown } }; message?: string };
            const actionLabel = applyMethod === 'hot_reload' ? 'hot reload' : 'restart';
            toast.error(`Failed to ${actionLabel} AI Engine`, { description: serviceRefusalMessage(failure.response?.data?.detail, failure.message || 'Request failed') });
        } finally {
            setRestartingEngine(false);
        }
    };

    const updateBargeInConfig = (field: string, value: unknown) => {
        setConfig({
            ...config,
            barge_in: {
                ...config.barge_in,
                [field]: value
            }
        });
    };

    if (form.loading) return <div className="p-8 text-center text-muted-foreground">Loading configuration...</div>;

    if (!form.value && form.error != null) return <div role="alert">Could not load configuration. <button onClick={form.reload}>Retry</button></div>;
    if (yamlError) return (
        <div className="space-y-6">
            <YamlErrorBanner error={yamlError} />
        </div>
    );

    const bannerMessage = applyMethod === 'hot_reload'
        ? 'Changes saved. Apply Changes to hot reload AI Engine without dropping active calls.'
        : 'Changes to barge-in configurations require an AI Engine restart to take effect.';

    return (
        <div className="space-y-6">
            {restartRequired && (
                <div className="bg-orange-500/15 border-orange-500/30 border text-yellow-800 dark:text-yellow-500 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        {bannerMessage}
                    </div>
                    <button
                        onClick={() => handleApplyAIEngine(false)}
                        disabled={restartingEngine}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-orange-500 text-white hover:bg-orange-600 font-medium disabled:opacity-50"
                    >
                        {restartingEngine ? (
                            <Loader2 className="w-3 h-3 mr-1.5 animate-spin" />
                        ) : (
                            <RefreshCw className="w-3 h-3 mr-1.5" />
                        )}
                        {restartingEngine
                            ? (applyMethod === 'hot_reload' ? 'Applying...' : 'Restarting...')
                            : (applyMethod === 'hot_reload' ? 'Apply Changes' : 'Restart AI Engine')}
                    </button>
                </div>
            )}

            <PageHeader title="Barge-in Settings" description="Configure how callers can interrupt the AI agent during responses." actions={
                <SaveBar dirty={form.dirty} saving={form.saving} error={form.error} lastResult={form.lastResult}
                    onSave={form.save} onReset={form.reset}/>
            }/>

            <BargeInFields config={config} updateBargeInConfig={updateBargeInConfig}/>
        </div>
    );
};

export default BargeInPage;
