import { showServiceRecovery, serviceRefusalMessage } from '../utils/serviceRecovery';
import {useSettingsForm, equalSettings, type SaveResult} from '../hooks/useSettingsForm';
import {PageHeader} from '../components/ui/PageHeader';
import {SaveBar} from '../components/ui/SaveBar';
import {settingsSaveResult} from '../hooks/settingsSaveResult';
import { useState, useEffect } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { usePendingAction } from '../hooks/usePendingAction';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import yaml from 'js-yaml';
import { sanitizeConfigForSave } from '../utils/configSanitizers';
import { Settings, Radio, Star, AlertCircle, RefreshCw, Loader2, Plus, Trash2, Copy } from 'lucide-react';
import { IconButton } from '../components/ui/IconButton';
import { YamlErrorBanner, YamlErrorInfo } from '../components/ui/YamlErrorBanner';
import HelpTooltip from '../components/ui/HelpTooltip';
import { ConfigCard } from '../components/ui/ConfigCard';
import { Modal } from '../components/ui/Modal';
import { FormInput, FormSelect } from '../components/ui/FormComponents';
import { getCachedConfig, loadConfigYaml } from '../utils/configCache';
import AudioResetButton, { AudioResetResponse } from '../components/config/AudioResetButton';
import AudioEnvironmentOverrideWarning from '../components/config/AudioEnvironmentOverrideWarning';

type ApplyState = {
    pendingApply: boolean;
    applyMethod: 'hot_reload' | 'restart';
};

const mergeApplyRecommendation = (
    current: ApplyState,
    method: 'none' | 'hot_reload' | 'restart',
): ApplyState => {
    if (method === 'none') return current;
    if (current.pendingApply && current.applyMethod === 'restart') return current;
    return { pendingApply: true, applyMethod: method };
};

const ProfilesPage = () => {
	const { confirm } = useConfirmDialog();
    const { pendingAction, isPending, runAction } = usePendingAction();
	const [config, setConfig] = useState<any>(() => getCachedConfig()?.config ?? {});
	const [agents, setAgents] = useState<any[]>([]);
	const [agentsLoading, setAgentsLoading] = useState(true);
	const [agentsLoadFailed, setAgentsLoadFailed] = useState(false);
	const [loading, setLoading] = useState(() => getCachedConfig() == null);
    const [error, setError] = useState<string | null>(null);
    const [yamlError, setYamlError] = useState<YamlErrorInfo | null>(() => getCachedConfig()?.yamlError ?? null);
	const [editingProfile, setEditingProfile] = useState<string | null>(null);
	const [isNewProfile, setIsNewProfile] = useState(false);
	const [newProfileName, setNewProfileName] = useState('');
	const [applying, setApplying] = useState(false);
    const [applyState, setApplyState] = useState<ApplyState>({
        pendingApply: false,
        applyMethod: 'restart',
    });
    const { pendingApply, applyMethod } = applyState;
    const form = useSettingsForm<Record<string, any>>({
        initial: () => ({}), load: async () => ({}),
        active: !!editingProfile && !isNewProfile,
        canSave: () => !isPending(),
        save: edited => saveProfileEdit(edited),
        invalidate: ['agents','changes','home','profiles'],
    });
    const profileForm = form.value ?? {};
    const setProfileForm = form.setValue;
    const [builtInAudioProfiles, setBuiltInAudioProfiles] = useState<ReadonlySet<string> | null>(null);

    useEffect(() => {
        fetchConfig();
        fetchAgents();
        fetchProfileAudioBaselines();
    }, []);

    const fetchProfileAudioBaselines = async () => {
        try {
            const response = await axios.get<{ built_in_profiles?: unknown }>(
                '/api/config/profiles/audio/baselines',
            );
            const profiles = response.data?.built_in_profiles;
            if (!Array.isArray(profiles) || !profiles.every((name) => typeof name === 'string')) {
                throw new Error('Invalid profile audio baseline metadata');
            }
            setBuiltInAudioProfiles(new Set(profiles));
        } catch (err) {
            console.error('Failed to load profile audio baseline metadata', err);
            setBuiltInAudioProfiles(null);
        }
    };

    const isCustomAudioProfile = (profileName: string): boolean | undefined => (
        builtInAudioProfiles ? !builtInAudioProfiles.has(profileName) : undefined
    );

    const fetchAgents = async () => {
        setAgentsLoading(true);
        try {
            const response = await axios.get<any[]>('/api/agents');
            setAgents(Array.isArray(response.data) ? response.data : []);
            setAgentsLoadFailed(false);
        } catch (err) {
            console.error('Failed to load Agents for audio-profile usage', err);
            setAgents([]);
            setAgentsLoadFailed(true);
        } finally {
            setAgentsLoading(false);
        }
    };

    const fetchConfig = async (force = false) => {
        try {
            const r = await loadConfigYaml(force);
            if (r.yamlError) {
                setYamlError(r.yamlError);
                setConfig({});
                setError(null);
            } else {
                setConfig(r.config || {});
                setError(null);
                setYamlError(null);
            }
            return r.config || {};
        } catch (err) {
            console.error('Failed to load config', err);
            const status = (err as any)?.response?.status;
            if (status === 401) {
                setError('Not authenticated. Please refresh and log in again.');
            } else {
                setError('Failed to load configuration. Check backend logs and try again.');
            }
            setYamlError(null);
            return null;
        } finally {
            setLoading(false);
        }
    };

    const handleProfileAudioResetComplete = async (profileName: string, response: AudioResetResponse) => {
        const method = response?.recommended_apply_method || 'restart';
        setApplyState((current) => mergeApplyRecommendation(current, method));
        const refreshed = await fetchConfig(true);
        if (refreshed && editingProfile === profileName) {
            form.begin({ ...(refreshed.profiles?.[profileName] || {}) });
        }
    };

    const saveConfig = async (newConfig: any) => {
        try {
            const sanitized = sanitizeConfigForSave(newConfig);
            const response = await axios.post('/api/config/yaml', { content: yaml.dump(sanitized) });
            const method = (response.data?.recommended_apply_method || 'restart') as 'hot_reload' | 'restart';
            setApplyState((current) => mergeApplyRecommendation(current, method));
            setConfig(sanitized);
            return settingsSaveResult(response.data);
        } catch (err) {
            console.error('Failed to save config', err);
            toast.error('Failed to save configuration', {
                description: (err as any)?.response?.data?.detail || (err as Error)?.message,
            });
            return false;
        }
    };

	    const applyChanges = async (force: boolean = false) => {
	        setApplying(true);
	        try {
	            if (applyMethod === 'hot_reload') {
	                const response = await axios.post('/api/system/containers/ai_engine/reload');
	                const status = response.data?.status ?? (response.status === 200 ? 'success' : undefined);
	                if (status === 'partial' || response.data?.restart_required) {
	                    setApplyState({ pendingApply: true, applyMethod: 'restart' });
	                    toast.warning('Hot reload applied partially', { description: 'Restart AI Engine to fully apply changes' });
	                    return;
	                }
	                if (status === 'success' || response.status === 200) {
	                    setApplyState((current) => ({ ...current, pendingApply: false }));
	                    toast.success('AI Engine hot reloaded! Changes are now active.');
	                    fetchConfig(true);
	                    return;
	                }
	            }

	            const response = await axios.post(`/api/system/containers/ai_engine/restart?force=${force}`);
            if (showServiceRecovery(response.data)) return;
	            const status = response.data?.status ?? (response.status === 200 ? 'success' : undefined);
	            if (status === 'warning') {
	                toast.warning(response.data.message, { description: 'Use force restart if needed.' });
	                return;
	            }
	            if (status === 'degraded') {
	                setApplyState((current) => ({ ...current, pendingApply: false }));
	                toast.warning('AI Engine restarted but may not be fully healthy', { description: response.data.output || 'Please verify manually' });
	                fetchConfig(true);
	                return;
	            }
	            if (status === 'success' || response.status === 200) {
	                setApplyState((current) => ({ ...current, pendingApply: false }));
	                toast.success('AI Engine restarted! Changes are now active.');
	                fetchConfig(true);
	                return;
	            }
	        } catch (err: any) {
	            const action = applyMethod === 'hot_reload' ? 'hot reload' : 'restart';
	            toast.error(`Failed to ${action} AI Engine`, { description: serviceRefusalMessage(err.response?.data?.detail, err.message) });
	        } finally {
	            setApplying(false);
	        }
	    };

	const handleEditProfile = (name: string) => {
        if (isPending()) return;
		setEditingProfile(name);
		form.begin({ ...config.profiles?.[name] });
		setIsNewProfile(false);
		setNewProfileName('');
	};

	const handleAddProfile = () => {
        if (isPending()) return;
		setEditingProfile('new_profile');
		form.begin({
			output_resampler: 'linear',
			chunk_ms: 'auto',
			idle_cutoff_ms: 600,
			internal_rate_hz: 8000,
			provider_pref: {
				input_encoding: 'mulaw',
				input_sample_rate_hz: 8000,
				output_encoding: 'mulaw',
				output_sample_rate_hz: 8000
			},
			transport_out: {
				encoding: 'slin',
				sample_rate_hz: 8000
			}
		});
		setIsNewProfile(true);
		setNewProfileName('');
	};

    const saveProfileEdit = async (edited: Record<string, unknown>): Promise<SaveResult> => {
        if (!editingProfile || agentsLoading || agentsLoadFailed) throw new Error('Agent usage could not be verified. Reload before saving.');
        const using = getAgentsUsingProfile(editingProfile);
        if (using.length) throw new Error(`Cannot modify '${editingProfile}' while in use by ${using.join(', ')}. Clone the profile first.`);
        const live = await loadConfigYaml(true);
        if (live.yamlError || !equalSettings(live.config?.profiles?.[editingProfile], form.savedValue))
            throw new Error('The saved profile changed. Reopen it before editing.');
        const config = {...live.config, profiles:{...live.config.profiles, [editingProfile]:edited}};
        const result = await saveConfig(config);
        if (!result) throw new Error('Failed to save the profile.');
        setEditingProfile(null);
        return result;
    };

    const closeEditor = async () => {
        if (isPending() || form.saving) return;
        if (!isNewProfile && form.dirty && !await confirm({title:'Discard unsaved changes?',
            description:'Your profile edits have not been saved.', confirmText:'Discard changes', cancelText:'Keep editing', variant:'destructive'})) return;
        setEditingProfile(null); setIsNewProfile(false); setNewProfileName('');
        form.begin({});
    };

	const handleSaveProfile = () => runAction('save', async () => {
		if (!editingProfile) return;

		const profileKey = isNewProfile ? newProfileName.trim() : editingProfile;
		if (!profileKey) {
			toast.error('Profile name is required');
			return;
		}
		if (profileKey === 'default') {
			toast.error("Profile name 'default' is reserved", { description: 'profiles.default selects the default profile' });
			return;
		}
		if (isNewProfile && (config.profiles?.[profileKey] != null)) {
			toast.error(`Profile '${profileKey}' already exists`);
			return;
		}
		const newConfig = {
			...config,
			profiles: { ...(config.profiles || {}) },
		};
		
		newConfig.profiles[profileKey] = profileForm;
		if (!await saveConfig(newConfig)) return;
		setEditingProfile(null);
		setIsNewProfile(false);
		setNewProfileName('');
	});

    const updateProfileField = (field: string, value: any) => {
        setProfileForm({ ...profileForm, [field]: value });
    };

    const updateOptionalProfileNumber = (field: string, rawValue: string) => {
        setProfileForm((current: Record<string, unknown>) => {
            const next = { ...current };
            if (rawValue.trim() === '') {
                delete next[field];
            } else {
                next[field] = parseInt(rawValue, 10);
            }
            return next;
        });
    };

    const updateNestedField = (section: string, field: string, value: any) => {
        setProfileForm({
            ...profileForm,
            [section]: {
                ...profileForm[section],
                [field]: value
            }
        });
    };

    // Get contexts that use this profile
    const getContextsUsingProfile = (profileName: string) => {
        if (!config.contexts) return [];
        return Object.entries(config.contexts)
            .filter(([_, ctx]: [string, any]) => ctx.profile === profileName)
            .map(([name]) => name);
    };

    const getAgentsUsingProfile = (profileName: string) => {
        const configuredDefault = config.profiles?.default;
        const defaultProfileName = typeof configuredDefault === 'string' && configuredDefault
            ? configuredDefault
            : 'telephony_ulaw_8k';
        return agents
            .filter((agent) => {
                const explicitProfile = typeof agent?.audio_profile === 'string'
                    ? agent.audio_profile.trim()
                    : '';
                return (explicitProfile || defaultProfileName) === profileName;
            })
            .map((agent) => agent?.display_name || agent?.name || agent?.slug || agent?.id)
            .filter(Boolean);
    };

    const getProfileSupport = (profileName: string, profile: any): 'ga' | 'enhanced' | 'wideband' | 'experimental' | 'provider-native' | 'custom' => {
        if (profileName === 'telephony_enhanced_8k') return 'enhanced';
        if (profileName === 'telephony_ulaw_8k' || profileName === 'telephony_responsive') return 'ga';
        if (profileName === 'wideband_pcm_16k') return 'wideband';
        if (profileName === 'openai_realtime_24k') return 'experimental';
        const wireRate = Number(profile?.transport_out?.sample_rate_hz || 0);
        if (wireRate > 8000) return 'experimental';
        const providerRate = Number(profile?.provider_pref?.output_sample_rate_hz || profile?.internal_rate_hz || 0);
        if (wireRate === 8000 && providerRate > 8000) return 'provider-native';
        return 'custom';
    };

    // Get profile description
    const getProfileDescription = (profileName: string) => {
        const descriptions: Record<string, string> = {
            'telephony_responsive': 'GA 8 kHz telephony transport with adaptive timing',
            'telephony_ulaw_8k': 'GA 8 kHz telephony transport matching G.711 μ-law',
            'telephony_enhanced_8k': 'Opt-in 8 kHz telephony with alias-safe downsampling for clearer 16/24 kHz provider audio',
            'wideband_pcm_16k': 'Opt-in 16 kHz AudioSocket transport with provider-native PCM conversion; use only with a G.722 or other end-to-end wideband call path',
            'openai_realtime_24k': 'Experimental profile with 24 kHz provider-native processing and an 8 kHz Asterisk wire leg'
        };
        return descriptions[profileName] || 'Custom audio profile';
    };

    const handleCloneProfile = (profileName: string) => {
        if (isPending()) return;
        const sourceData = config.profiles?.[profileName] || {};
        let cloneName = `${profileName}_copy`;
        let suffix = 2;
        while (config.profiles?.[cloneName]) {
            cloneName = `${profileName}_copy_${suffix}`;
            suffix++;
        }
        setEditingProfile('new_profile');
        form.begin({ ...sourceData });
        setIsNewProfile(true);
        setNewProfileName(cloneName);
    };

    const handleDeleteProfile = (profileName: string) => runAction(`delete:${profileName}`, async () => {
        const currentProfiles = config.profiles || {};
        const currentProfileKeys = Object.keys(currentProfiles).filter((k) => k !== 'default');
        const currentDefaultProfile = currentProfiles.default || 'telephony_ulaw_8k';

        if (currentProfileKeys.length <= 1) {
            toast.error('Cannot delete the last remaining audio profile');
            return;
        }
		if (agentsLoading || agentsLoadFailed) {
			toast.error(`Cannot safely delete '${profileName}'`, {
				description: 'Agent usage could not be verified. Reload the page and try again.',
			});
			return;
		}

        if (currentDefaultProfile === profileName) return;
        const contextsUsing = getContextsUsingProfile(profileName);
        const agentsUsing = getAgentsUsingProfile(profileName);
        if (agentsUsing.length > 0) {
            toast.error(`Cannot delete '${profileName}'`, {
                description: `Used by Agent${agentsUsing.length === 1 ? '' : 's'}: ${agentsUsing.join(', ')}. Move those Agents to another profile first.`,
            });
            return;
        }
        const remainingProfiles = currentProfileKeys.filter((p) => p !== profileName);
        const fallbackDefault =
            (remainingProfiles.includes('telephony_ulaw_8k') ? 'telephony_ulaw_8k' : remainingProfiles[0]) || 'telephony_ulaw_8k';

        const isDefault = currentDefaultProfile === profileName || currentProfiles.default === profileName;

        const lines: string[] = [];
        if (isDefault) {
            lines.push(`This profile is currently set as the default. Default will be changed to "${fallbackDefault}".`);
        }
        if (contextsUsing.length > 0) {
            lines.push(`Used by ${contextsUsing.length} legacy YAML agent definition(s): ${contextsUsing.join(', ')}. They will fall back to the default profile.`);
        }
        lines.push('This cannot be undone.');

        const confirmed = await confirm({
            title: `Delete audio profile "${profileName}"?`,
            description: lines.join('\n\n'),
            confirmText: 'Delete',
            variant: 'destructive'
        });
        if (!confirmed) return;

        const newConfig = { ...config };
        newConfig.profiles = { ...(newConfig.profiles || {}) };

        delete newConfig.profiles[profileName];

        // If any contexts reference this profile, remove the explicit override so they fall back to default.
        if (newConfig.contexts) {
            const nextContexts: Record<string, any> = { ...newConfig.contexts };
            Object.entries(nextContexts).forEach(([ctxName, ctx]) => {
                if (ctx && typeof ctx === 'object' && ctx.profile === profileName) {
                    const nextCtx = { ...ctx };
                    delete nextCtx.profile;
                    nextContexts[ctxName] = nextCtx;
                }
            });
            newConfig.contexts = nextContexts;
        }

        // If this was the default profile, switch profiles.default to a safe remaining value.
        if (newConfig.profiles.default === profileName || isDefault) {
            newConfig.profiles.default = fallbackDefault;
        }

        if (!await saveConfig(newConfig)) return;

        if (editingProfile === profileName) {
            setEditingProfile(null);
            setIsNewProfile(false);
            setNewProfileName('');
        }
    });

    if (loading) return <div className="p-8 text-center text-muted-foreground">Loading profiles...</div>;

    if (yamlError) return (
        <div className="space-y-6">
            <YamlErrorBanner error={yamlError} />
        </div>
    );

    const profiles = config.profiles || {};
    const profileKeys = Object.keys(profiles).filter(k => k !== 'default');
    const defaultProfile = profiles.default || 'telephony_ulaw_8k';

	return (
		<fieldset disabled={!!pendingAction || form.saving} aria-busy={!!pendingAction || form.saving} className="min-w-0 space-y-6">
			{pendingApply && (
				<div className="bg-orange-500/15 border border-orange-500/30 text-yellow-700 dark:text-yellow-400 p-4 rounded-md flex flex-wrap items-center justify-between gap-2">
					<div className="flex items-center">
						<AlertCircle className="w-5 h-5 mr-2" />
						{applyMethod === 'hot_reload' ? 'Changes saved. Apply to make them active.' : 'Changes saved. Restart required to make them active.'}
					</div>
					<button
						onClick={async () => {
							const msg = applyMethod === 'hot_reload'
								? 'Apply profile changes via hot reload now? Active calls should continue, new calls use updated config.'
								: 'Restart AI Engine now? This may disconnect active calls.';
							const confirmed = await confirm({
								title: applyMethod === 'hot_reload' ? 'Apply Changes?' : 'Restart AI Engine?',
								description: msg,
								confirmText: applyMethod === 'hot_reload' ? 'Apply' : 'Restart',
								variant: 'default'
							});
							if (confirmed) {
								applyChanges(false);
							}
						}}
						disabled={applying || !pendingApply}
						className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-orange-500 text-white hover:bg-orange-600 font-medium disabled:opacity-50"
					>
						{applying ? (
							<Loader2 className="w-3 h-3 mr-1.5 animate-spin" />
						) : (
							<RefreshCw className="w-3 h-3 mr-1.5" />
						)}
						{applying ? 'Applying...' : applyMethod === 'hot_reload' ? 'Apply Changes' : 'Restart AI Engine'}
					</button>
				</div>
			)}
            {!editingProfile && form.lastResult && <SaveBar receiptOnly dirty={false} saving={false} lastResult={form.lastResult}
                onSave={form.save} onReset={form.reset}/>}
            {agentsLoadFailed && (
                <div className="bg-red-500/15 border border-red-500/30 text-red-700 dark:text-red-400 p-4 rounded-md flex items-center">
                    <AlertCircle className="w-5 h-5 mr-2" />
                    Agent usage could not be verified. Editing and deleting existing profiles is disabled until this page is reloaded successfully.
                </div>
            )}
            {error && (
                <div className="bg-red-500/15 border border-red-500/30 text-red-700 dark:text-red-400 p-4 rounded-md flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        {error}
                    </div>
                    <button
                        onClick={() => window.location.reload()}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-red-500 text-white hover:bg-red-600 font-medium"
                    >
                        Reload
                    </button>
                </div>
            )}
            <AudioEnvironmentOverrideWarning />
			<PageHeader title="Audio Profiles"
                description={`${profileKeys.length} profiles · Default: ${defaultProfile} · ${agentsLoading ? 'Loading' : agentsLoadFailed ? 'Unknown' : agents.length} agents assigned`}
                actions={<button
					onClick={handleAddProfile}
					className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 bg-primary text-primary-foreground shadow hover:bg-primary/90 h-9 px-4 py-2"
				>
					<Plus className="w-4 h-4 mr-2" />
					Add Profile
				</button>} />

	            <ConfigCard>
                    <p className="text-sm text-muted-foreground mb-4">Encoding and sampling per call path · agents pick a profile in Agents → Voice &amp; audio</p>
	                <div className="grid grid-cols-1 gap-4">
	                    {profileKeys.map((profileName) => {
	                        const profile = profiles[profileName];
	                        const agentsUsing = getAgentsUsingProfile(profileName);
	                        const isDefault = defaultProfile === profileName;
	                        const support = getProfileSupport(profileName, profile);
                            const canDelete = profileKeys.length > 1 && !agentsLoading && !agentsLoadFailed && !isDefault && agentsUsing.length === 0;
	                        
	                        return (
	                            <article
	                                key={profileName}
	                                onClick={(event) => { if (!(event.target as HTMLElement).closest('button')) handleEditProfile(profileName); }}
                            >
                            <div className="group relative border-b border-border pb-6">
                                <div className="flex flex-col items-start gap-2 md:flex-row md:justify-between">
                                    <div className="flex min-w-0 max-w-full items-start gap-3 mb-2">
                                        <div className="p-2 bg-secondary rounded-md">
                                            <Radio className="w-5 h-5 text-primary" />
                                        </div>
                                        <div className="min-w-0">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <h4 className="max-w-full break-all font-semibold text-lg">{profileName}</h4>
                                                {isDefault && (
                                                    <span className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-semibold text-primary">
                                                        <Star className="w-3 h-3" />
                                                        Default
                                                    </span>
                                                )}
                                                <span className={[
                                                    'inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold',
                                                    support === 'ga'
                                                        ? 'bg-green-500/15 text-green-700 dark:text-green-300'
                                                        : support === 'enhanced'
                                                            ? 'bg-blue-500/15 text-blue-700 dark:text-blue-300'
                                                        : support === 'wideband'
                                                            ? 'bg-violet-500/15 text-violet-700 dark:text-violet-300'
                                                        : support === 'experimental' || support === 'provider-native'
                                                            ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                                                            : 'bg-secondary text-muted-foreground'
                                                ].join(' ')}>
                                                    {support === 'ga'
                                                        ? 'GA telephony'
                                                        : support === 'enhanced'
                                                            ? 'Enhanced · opt-in'
                                                        : support === 'wideband'
                                                            ? 'Wideband · opt-in · Asterisk 20.17+'
                                                        : support === 'experimental'
                                                            ? 'Experimental'
                                                            : support === 'provider-native'
                                                                ? 'Provider native'
                                                                : 'Custom'}
                                                </span>
                                            </div>
                                            <p className="text-sm text-muted-foreground mt-1">
                                                {getProfileDescription(profileName)}
                                            </p>
                                        </div>
                                    </div>
	                                    <div className="flex flex-wrap items-center gap-1 ">
	                                        <AudioResetButton
	                                            scope="profile"
	                                            target={profileName}
	                                            customProfile={isCustomAudioProfile(profileName)}
	                                            compact
	                                            onResetComplete={(response) => handleProfileAudioResetComplete(profileName, response)}
	                                        />
	                                        <IconButton
	                                            icon={Copy}
	                                            onClick={(e) => {
	                                                e.stopPropagation();
	                                                handleCloneProfile(profileName);
	                                            }}
	                                            className="p-2 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground"
	                                            label={`Clone profile ${profileName}`}
	                                            title="Clone profile"
	                                        />
	                                        <IconButton
	                                            icon={Settings}
	                                            label={`Edit profile ${profileName}`}
	                                            onClick={(e) => {
	                                                e.stopPropagation();
	                                                handleEditProfile(profileName);
	                                            }}
	                                            className="p-2 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground"
	                                        />
                                            <IconButton
                                                icon={pendingAction === `delete:${profileName}` ? Loader2 : Trash2}
                                                iconClassName={pendingAction === `delete:${profileName}` ? 'animate-spin' : undefined}
                                                aria-busy={pendingAction === `delete:${profileName}`}
                                                variant="destructive"
                                                onClick={(e) => {
                                                    e.stopPropagation();
                                                    handleDeleteProfile(profileName);
                                                }}
                                                disabled={!canDelete}
                                                label={`Delete profile ${profileName}`}
                                                title={!canDelete
                                                    ? agentsLoading || agentsLoadFailed
                                                        ? 'Agent usage must be verified before deleting a profile'
                                                        : isDefault || agentsUsing.length > 0
                                                            ? 'The default profile or a profile in use cannot be deleted. Move its agents first.'
                                                            : 'Cannot delete the last remaining audio profile'
                                                    : undefined}
                                                className={[
                                                    "p-2 rounded-md",
                                                    canDelete
                                                        ? "hover:bg-destructive/10 text-destructive"
                                                        : "text-muted-foreground/50 cursor-not-allowed hover:bg-transparent disabled:opacity-100"
                                                ].join(' ')}
                                            />
	                                    </div>
	                                </div>

                                <div className="grid grid-cols-2 gap-3 break-words text-sm md:grid-cols-6">
                                    <div className="bg-secondary/30 p-2 rounded-md">
                                        <span className="font-medium text-xs uppercase tracking-wider text-muted-foreground block">Internal rate <HelpTooltip ariaLabel="Internal rate help" content="Sample rate AVA uses inside the engine." /></span>
                                        <p className="text-foreground font-mono">{profile.internal_rate_hz || 8000} Hz</p>
                                    </div>
                                    <div className="bg-secondary/30 p-2 rounded-md">
                                        <span className="font-medium text-xs uppercase tracking-wider text-muted-foreground block">Chunk <HelpTooltip ariaLabel="Chunk help" content="Audio packet length; auto lets AVA choose." /></span>
                                        <p className="text-foreground font-mono">{profile.chunk_ms == null || profile.chunk_ms === 'auto' ? 'auto' : `${profile.chunk_ms} ms`}</p>
                                    </div>
                                    <div className="bg-secondary/30 p-2 rounded-md">
                                        <span className="font-medium text-xs uppercase tracking-wider text-muted-foreground block">Provider in <HelpTooltip ariaLabel="Provider in help" content="Format sent to the AI provider." /></span>
                                        <p className="text-foreground font-mono">{profile.provider_pref?.input_encoding || 'mulaw'}</p>
                                    </div>
                                    <div className="bg-secondary/30 p-2 rounded-md">
                                        <span className="font-medium text-xs uppercase tracking-wider text-muted-foreground block">Transport out <HelpTooltip ariaLabel="Transport out help" content="Format sent back to Asterisk." /></span>
                                        <p className="text-foreground font-mono">{profile.transport_out?.encoding || 'slin'}</p>
                                    </div>
                                    <div className="bg-secondary/30 p-2 rounded-md">
                                        <span className="font-medium text-xs uppercase tracking-wider text-muted-foreground block">Downsampling <HelpTooltip ariaLabel="Downsampling help" content="How AVA lowers the sample rate for the phone line." /></span>
                                        <p className="text-foreground font-mono">
                                            {profile.output_resampler === 'bandlimited' ? 'Alias-safe' : 'Compatibility'}
                                        </p>
                                    </div>
                                    <div className="bg-secondary/30 p-2 rounded-md">
                                        <span className="font-medium text-xs uppercase tracking-wider text-muted-foreground block">Barge DSP <HelpTooltip ariaLabel="Barge DSP help" content="Signal level that counts as the caller speaking over AVA." /></span>
                                        <p className="text-foreground font-mono">
                                            {profile.talk_detect_talking_threshold ?? config.barge_in?.pipeline_talk_detect_talking_threshold ?? 256}
                                        </p>
                                    </div>
                                </div>

                                {(
                                    <div className="mt-3">
                                        <span className="font-medium text-xs uppercase tracking-wider text-muted-foreground block mb-2">Used by <HelpTooltip ariaLabel="Used by help" content="Agents assigned this profile." /></span>
                                        <div className="flex flex-wrap gap-1.5">
                                            {agentsUsing.length === 0 && <span className="text-sm text-muted-foreground">{agentsLoading ? 'Loading agent usage…' : agentsLoadFailed ? 'Agent usage unavailable' : 'Not used by any agent'}</span>}
                                            {agentsUsing.map((agent, index) => (
                                                <span key={`${agent}-${index}`} className="px-2 py-1 rounded-md text-xs bg-accent text-accent-foreground font-medium border border-accent-foreground/10">
                                                    {agent}
                                                </span>
                                            ))}
                                        </div>
                                    </div>
                                )}
                            </div>
                            </article>
                        );
                    })}
                </div>
                <p className="mt-4 text-sm text-muted-foreground">Which profile? 8 kHz μ-law for ordinary phone lines · wideband only when the whole call path is G.722 · the experimental profile only when a provider asks for 24 kHz. <HelpTooltip ariaLabel="Which profile help" content="A short guide to choosing the right profile." /></p>
            </ConfigCard>

				<Modal
					isOpen={!!editingProfile}
                    busy={!!pendingAction || form.saving}
					onClose={closeEditor}
                    headerActions={!isNewProfile && <SaveBar dirty={form.dirty} saving={form.saving}
                        disabled={!!pendingAction} error={form.error} lastResult={form.lastResult}
                        onSave={form.save} onReset={form.reset}/>}
                    title={isNewProfile ? 'Add Profile' : `Edit Profile: ${editingProfile}`}
					size="lg"
					footer={
						<>
                            {!isNewProfile && (
                                <div className="flex items-center gap-2 mr-auto">
                                    {editingProfile && (
                                        <AudioResetButton
                                            scope="profile"
                                            target={editingProfile}
                                            customProfile={isCustomAudioProfile(editingProfile)}
                                            onResetComplete={(response) => handleProfileAudioResetComplete(editingProfile, response)}
                                        />
                                    )}
                                    <button
                                        onClick={() => {
                                            if (editingProfile) {
                                                handleDeleteProfile(editingProfile);
                                            }
                                        }}
                                        disabled={!editingProfile || profileKeys.length <= 1 || agentsLoading || agentsLoadFailed || editingProfile === defaultProfile || getAgentsUsingProfile(editingProfile).length > 0}
                                        title={agentsLoading || agentsLoadFailed
                                            ? 'Agent usage must be verified before deleting a profile'
                                            : editingProfile && (editingProfile === defaultProfile || getAgentsUsingProfile(editingProfile).length > 0)
                                                ? 'The default profile or a profile in use cannot be deleted. Move its agents first.'
                                                : profileKeys.length <= 1
                                                ? 'Cannot delete the last remaining audio profile'
                                                : undefined}
                                        className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 border border-destructive/30 text-destructive hover:bg-destructive/10 h-9 px-4 py-2"
                                    >
                                        {pendingAction === `delete:${editingProfile}` && <Loader2 aria-hidden="true" className="w-4 h-4 mr-2 animate-spin" />}
                                        Delete
                                    </button>
                                </div>
                            )}
							<button
								onClick={closeEditor}
                            className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground h-9 px-4 py-2"
						>
							Cancel
						</button>
                        {isNewProfile && <button
                            onClick={handleSaveProfile}
                            aria-busy={pendingAction === 'save'}
                            className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 bg-primary text-primary-foreground shadow hover:bg-primary/90 h-9 px-4 py-2"
                        >
                            {pendingAction === 'save' && <Loader2 aria-hidden="true" className="w-4 h-4 mr-2 animate-spin" />}
                            Create profile
                        </button>}
					</>
				}
			>
				{isNewProfile && (
					<div className="pb-4 border-b border-border mb-4">
						<FormInput
							label="Profile Name"
							value={newProfileName}
							onChange={(e) => setNewProfileName(e.target.value)}
							placeholder="e.g., telephony_pcm_16k"
							tooltip="Key under profiles.<name>. Use lowercase letters, numbers, and underscores."
						/>
					</div>
				)}
				<div className="space-y-6">
					{/* Core Settings */}
					<div>
						<h4 className="font-semibold mb-3">Core Settings</h4>
						<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <FormInput
                                label="Chunk Duration (ms)"
                                value={profileForm.chunk_ms || 'auto'}
                                onChange={(e) => updateProfileField('chunk_ms', e.target.value)}
                                tooltip="Audio packet size. Use 'auto' for adaptive."
                            />
                            <FormInput
                                label="Idle Cutoff (ms)"
                                type="number"
                                value={profileForm.idle_cutoff_ms || 0}
                                onChange={(e) => updateProfileField('idle_cutoff_ms', parseInt(e.target.value))}
                                tooltip="Silence before input considered finished."
                            />
                            <FormInput
                                label="Internal Sample Rate (Hz)"
                                type="number"
                                value={profileForm.internal_rate_hz || 8000}
                                onChange={(e) => updateProfileField('internal_rate_hz', parseInt(e.target.value))}
                                tooltip="Processing sample rate (8000, 16000, 24000)."
                            />
                            <FormInput
                                label="TALK_DETECT Talking Threshold"
                                type="number"
                                min={1}
                                max={32768}
                                value={profileForm.talk_detect_talking_threshold ?? config.barge_in?.pipeline_talk_detect_talking_threshold ?? 256}
                                onChange={(e) => updateOptionalProfileNumber('talk_detect_talking_threshold', e.target.value)}
                                tooltip="Per-profile Asterisk DSP magnitude threshold for pipeline barge-in. Higher values reject more playback echo. The wideband profile uses 1000; profiles without an override inherit the global barge-in value."
                            />
                            <FormSelect
                                label="Output Downsampling"
                                value={profileForm.output_resampler || 'linear'}
                                onChange={(e) => updateProfileField('output_resampler', e.target.value)}
                                options={[
                                    { value: 'linear', label: 'Compatibility' },
                                    { value: 'bandlimited', label: 'Alias-safe' }
                                ]}
                                tooltip="Controls conversion from provider-native 16/24 kHz audio to the lower Asterisk rate. Alias-safe removes frequencies that cannot fit in 8 kHz telephony and reduces sibilant hiss."
                            />
                        </div>
                    </div>

                    {/* Provider Preferences */}
                    <div>
                        <h4 className="font-semibold mb-3">Provider Preferences</h4>
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <FormSelect
                                label="Input Encoding"
                                value={profileForm.provider_pref?.input_encoding || 'mulaw'}
                                onChange={(e) => updateNestedField('provider_pref', 'input_encoding', e.target.value)}
                                options={[
                                    { value: 'mulaw', label: 'μ-law' },
                                    { value: 'pcm16', label: 'PCM16' },
                                    { value: 'linear16', label: 'Linear16' }
                                ]}
                                tooltip="Audio encoding sent TO the provider (STT/realtime). Match the provider's preferred format to avoid extra resampling: mulaw for PSTN-grade telephony, pcm16/linear16 for wideband cloud APIs."
                            />
                            <FormInput
                                label="Input Sample Rate (Hz)"
                                type="number"
                                value={profileForm.provider_pref?.input_sample_rate_hz || 8000}
                                onChange={(e) => updateNestedField('provider_pref', 'input_sample_rate_hz', parseInt(e.target.value))}
                                tooltip="Sample rate of the audio sent to the provider. Common values: 8000 (telephony), 16000 (wideband), 24000 (OpenAI Realtime)."
                            />
                            <FormSelect
                                label="Output Encoding"
                                value={profileForm.provider_pref?.output_encoding || 'mulaw'}
                                onChange={(e) => updateNestedField('provider_pref', 'output_encoding', e.target.value)}
                                options={[
                                    { value: 'mulaw', label: 'μ-law' },
                                    { value: 'pcm16', label: 'PCM16' },
                                    { value: 'linear16', label: 'Linear16' }
                                ]}
                                tooltip="Audio encoding the provider returns (TTS output). Match the format the provider natively produces to avoid a transcoding step."
                            />
                            <FormInput
                                label="Output Sample Rate (Hz)"
                                type="number"
                                value={profileForm.provider_pref?.output_sample_rate_hz || 8000}
                                onChange={(e) => updateNestedField('provider_pref', 'output_sample_rate_hz', parseInt(e.target.value))}
                                tooltip="Sample rate of the audio the provider returns. Will be resampled down to transport_out rate before going to Asterisk."
                            />
                        </div>
                    </div>

                    {/* Transport Output */}
                    <div>
                        <h4 className="font-semibold mb-3">Transport Output</h4>
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <FormSelect
                                label="Encoding"
                                value={profileForm.transport_out?.encoding || 'slin'}
                                onChange={(e) => updateNestedField('transport_out', 'encoding', e.target.value)}
                                options={[
                                    { value: 'slin', label: 'SLIN (8kHz)' },
                                    { value: 'slin16', label: 'SLIN16 (16kHz)' },
                                    { value: 'ulaw', label: 'μ-law' }
                                ]}
                                tooltip="Encoding written to the selected Asterisk media transport. SLIN16 wideband is supported through AudioSocket; ExternalMedia RTP uses the 8 kHz telephony profiles."
                            />
                            <FormInput
                                label="Sample Rate (Hz)"
                                type="number"
                                value={profileForm.transport_out?.sample_rate_hz || 8000}
                                onChange={(e) => updateNestedField('transport_out', 'sample_rate_hz', parseInt(e.target.value))}
                                tooltip="Sample rate of the audio frames sent to Asterisk. Must match the encoding above (slin=8000, slin16=16000, ulaw=8000)."
                            />
                        </div>
                    </div>
                </div>
            </Modal>
        </fieldset>
    );
};

export default ProfilesPage;
