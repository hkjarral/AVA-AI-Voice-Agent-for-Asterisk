import {ProviderFormSection} from './ProviderSettingsSections';
import {InheritedField} from '../SetPerAgentNotice';
import { Field, TextArea, TextInput, Toggle } from '@/components/ui';
import { modelIds, providerVoices } from '../../../config/providerCatalog';
import React, { useState, useEffect, useRef } from 'react';
import { toast } from 'sonner';
import { Plus, Trash2, AlertTriangle } from 'lucide-react';
import HelpTooltip from '../../ui/HelpTooltip';
import { FormInput, FormSelect, FormLabel, FormSwitch } from '../../ui/FormComponents';
import { Capability, ensureModularKey, isRegisteredProvider, getUnregisteredReason, REGISTERED_PROVIDER_TYPES } from '../../../utils/providerNaming';
import { GOOGLE_LIVE_MODEL_OPTIONS } from '../../../utils/googleLiveModels';
import { MODULAR_SUBTYPES, inferSubtype } from '../../../config/modularProviderSubtypes';
import type { ProviderSubtype, Capability as SubtypeCapability } from '../../../config/modularProviderSubtypes';
import ModularSubtypeForm from './ModularSubtypeForm';
import ProviderCredentialsCard from './ProviderCredentialsCard';
import { endpointCredentialProcedure } from './ProviderCredentialGuide';

interface GenericProviderFormProps {
    config: any;
    onChange: (newConfig: any) => void;
    isNew?: boolean;
}

const PROVIDER_TYPES = [
    { value: 'full', label: 'Full Agent (STT+LLM+TTS)' },
    { value: 'elevenlabs', label: 'ElevenLabs TTS / Agent' },
    { value: 'modular', label: 'Modular (Single Capability)' },
];

const CAPABILITIES: { value: Capability; label: string }[] = [
    { value: 'stt', label: 'Speech-to-Text (STT)' },
    { value: 'llm', label: 'Large Language Model (LLM)' },
    { value: 'tts', label: 'Text-to-Speech (TTS)' },
];

const GOOGLE_LIVE_SUGGESTED_MODELS = GOOGLE_LIVE_MODEL_OPTIONS.map((modelOption) => modelOption.value);

const PERSONA_KEYS = ['greeting','instructions','prompt'];
const CORE_CONFIG_KEYS = [
    ...PERSONA_KEYS,
    'name',
    'type',
    'base_url',
    'base_url_stt',
    'base_url_tts',
    'base_url_llm',
    'capabilities',
    'enabled',
    'api_key',
    'api_key_file',
    'api_key_env',
];

function credentialProcedure(subtype: ProviderSubtype, config: GenericProviderFormProps['config'], capability: SubtypeCapability) {
    const endpoint = subtype.fields.find(field => ['chat_base_url', 'llm_base_url', 'stt_base_url'].includes(field.key));
    if (!endpoint) return undefined;
    const address = config[endpoint.key] || config.base_url || endpoint.default;
    return endpointCredentialProcedure(address, config.type || subtype.yamlType, capability);
}

const getManagedSubtypeKeys = (subtype?: ProviderSubtype) =>
    new Set(subtype?.fields.map(field => field.key) ?? []);

const PROVIDER_OPTIONS: Record<string, Record<string, string[]>> = {
    deepgram: {
        model: [...modelIds('deepgram', 'stt'), ...modelIds('deepgram', 'flux_stt')],
        stt_model: [...modelIds('deepgram', 'stt'), ...modelIds('deepgram', 'flux_stt')],
        tts_model: [...providerVoices('deepgram', 'tts'), ...providerVoices('deepgram', 'flux_tts')].map(voice => voice.id),
    },
    openai: {
        model: modelIds('openai', 'llm'), llm_model: modelIds('openai', 'llm'),
        chat_model: modelIds('openai', 'llm'), stt_model: modelIds('openai', 'stt'), tts_model: modelIds('openai', 'tts'),
        voice: providerVoices('openai', 'tts').map(voice => voice.id), tts_voice: providerVoices('openai', 'tts').map(voice => voice.id), response_format: ['wav', 'pcm'],
    },
    groq: {
        stt_model: modelIds('groq', 'stt'), tts_model: modelIds('groq', 'tts'),
        voice: providerVoices('groq', 'tts').map(voice => voice.id), response_format: ['json', 'verbose_json', 'text', 'wav'],
    },
    openai_realtime: { model: modelIds('openai_realtime', 'realtime'), voice: providerVoices('openai_realtime', 'realtime').map(voice => voice.id) },
    google_live: { model: GOOGLE_LIVE_SUGGESTED_MODELS, llm_model: GOOGLE_LIVE_SUGGESTED_MODELS, tts_voice_name: providerVoices('google_live', 'live').map(voice => voice.id) },
    minimax: { chat_model: modelIds('minimax', 'llm'), model: modelIds('minimax', 'llm') },
};

const initialCustomFields = (config: GenericProviderFormProps['config'], isNew?: boolean) => {
    const managed = getManagedSubtypeKeys(inferSubtype(config));
    const fields = Object.entries(config)
        .filter(([key, value]) => !CORE_CONFIG_KEYS.includes(key) && !managed.has(key) && typeof value !== 'object')
        .map(([key, value]) => ({ key, value: String(value) }));
    if (config.type === 'full') {
        // Match the one-time full-agent normalization below before the first edit.
        const continuous = fields.find(field => field.key === 'continuous_input');
        if (continuous) continuous.value = 'true';
        else fields.push({ key: 'continuous_input', value: 'true' });
    } else if (isNew && !config.type && !fields.some(field => field.key === 'continuous_input')) {
        fields.push({ key: 'continuous_input', value: 'true' });
    }
    return fields;
};

const GenericProviderForm: React.FC<GenericProviderFormProps> = ({ config, onChange, isNew }) => {
    const [customFields, setCustomFields] = useState(() => initialCustomFields(config, isNew));
    const capability = config.type !== 'full' && config.capabilities?.length === 1
        ? config.capabilities[0] as SubtypeCapability : undefined;
    // An explicit choice matters for subtypes sharing a YAML type (e.g. DeepSeek
    // and OpenAI). It belongs only to the current capability/type, not the form.
    const [subtypeChoice, setSubtypeChoice] = useState<{
        capability: SubtypeCapability | undefined; type: string; subtype?: ProviderSubtype;
    } | null>(null);
    const selectedSubtype = subtypeChoice && subtypeChoice.capability === capability && subtypeChoice.type === config.type
        ? subtypeChoice.subtype : inferSubtype(config);
    const [newNameLocked, setNewNameLocked] = useState(false);
    const nameLocked = capability !== undefined && (!isNew || newNameLocked);
    const setSelectedSubtype = (subtype?: ProviderSubtype) => {
        setSubtypeChoice({ capability, type: subtype?.yamlType ?? config.type, subtype });
    };

    // A provider-specific field has one owner: the structured subtype form.
    useEffect(() => {
        if (!selectedSubtype) return;
        const managedSubtypeKeys = getManagedSubtypeKeys(selectedSubtype);
        setCustomFields(fields => fields.filter(field => !managedSubtypeKeys.has(field.key)));
    }, [selectedSubtype]);

    const initializedFull = useRef(false);
    useEffect(() => {
        if (config.type !== 'full') {
            initializedFull.current = false;
            return;
        }
        if (initializedFull.current) return;
        initializedFull.current = true;
        setCustomFields(fields => fields.some(field => field.key === 'continuous_input')
            ? fields.map(field => field.key === 'continuous_input' ? { ...field, value: 'true' } : field)
            : [...fields, { key: 'continuous_input', value: 'true' }]);
        if (config.continuous_input !== true) {
            // Preserve all existing settings; initialization is not a user edit.
            onChange({ ...config, continuous_input: true });
        }
    }, [config, onChange]);

    const getBaseConfig = () => {
        const activeSubtype = selectedSubtype ?? inferSubtype(config);
        const knownKeys = [...CORE_CONFIG_KEYS, ...getManagedSubtypeKeys(activeSubtype)];
        const base: any = {};
        knownKeys.forEach(key => {
            if (config[key] !== undefined) {
                base[key] = config[key];
            }
        });
        return base;
    };

    const updateConfig = (updates: any, fields = customFields) => {
        // Start with base config (known keys only)
        const baseConfig = getBaseConfig();
        const updatedConfig = { ...baseConfig, ...updates };

        // Merge custom fields
        fields.forEach(field => {
            if (field.key) {
                let val: any = field.value;
                if (val === 'true') val = true;
                else if (val === 'false') val = false;
                else if (!isNaN(Number(val)) && val !== '') val = Number(val);
                updatedConfig[field.key] = val;
            }
        });

        onChange(updatedConfig);
    };

    const handleTypeChange = (type: string) => {
        setSubtypeChoice(null);
        setNewNameLocked(false);
        const updates: any = { type };
        let newFields = [...customFields];

        if (type === 'full') {
            updates.capabilities = ['stt', 'llm', 'tts'];
            updates.continuous_input = true;
            newFields = newFields.map(field => field.key === 'continuous_input' ? { ...field, value: 'true' } : field);
            if (!newFields.some(f => f.key === 'continuous_input')) {
                newFields.unshift({ key: 'continuous_input', value: 'true' });
            }
        } else {
            updates.capabilities = [];
            // remove continuous_input from custom fields for modular
            newFields = newFields.filter(f => f.key !== 'continuous_input');
        }

        setCustomFields(newFields);
        updateConfig(updates, newFields);
    };

    const handleCapabilityChange = (cap: Capability) => {
        // If editing existing modular provider, do not allow capability change
        if (!isNew && config.capabilities && config.capabilities.length === 1 && config.type !== 'full') {
            toast.error('Modular capability cannot be changed after save. Please delete and recreate the provider with the desired capability.');
            return;
        }
        // Require a base name before selecting capability
        if (!config.name || config.name.trim() === '') {
            toast.error('Please enter a provider name before selecting a capability.');
            return;
        }
        const updates: any = { capabilities: [cap] };
        const base = (config.name || '').replace(/_(stt|llm|tts)$/i, '');
        const normalized = ensureModularKey(base || config.name || '', cap);
        updates.name = normalized;
        // Lock name once a capability is chosen (still allow programmatic suffix swap)
        setSubtypeChoice(null);
        setNewNameLocked(true);
        updateConfig(updates);
    };

    const handleSubtypeChange = (subtypeId: string) => {
        const cap = (config.capabilities || [])[0] as SubtypeCapability | undefined;
        if (!cap) return;
        const subtypes = MODULAR_SUBTYPES[cap] || [];
        const subtype = subtypes.find(s => s.id === subtypeId);
        if (!subtype) {
            setSelectedSubtype(undefined);
            return;
        }
        setSelectedSubtype(subtype);
        // Set the YAML type and apply defaults
        const defaults: Record<string, any> = { type: subtype.yamlType };
        subtype.fields.forEach(f => {
            if (f.default !== undefined && (config[f.key] === undefined || config[f.key] === '')) {
                defaults[f.key] = f.default;
            }
        });
        const previousSubtype = selectedSubtype ?? inferSubtype(config);
        if (cap === 'stt' && ['deepgram', 'deepgram_flux'].includes(subtype.id)
            && previousSubtype && ['deepgram', 'deepgram_flux'].includes(previousSubtype.id)
            && previousSubtype.id !== subtype.id) {
            defaults.model = subtype.fields.find(field => field.key === 'model')?.default;
        }
        const managedSubtypeKeys = getManagedSubtypeKeys(subtype);
        const additionalFields = customFields.filter(field => !managedSubtypeKeys.has(field.key));
        setCustomFields(additionalFields);
        updateConfig(defaults, additionalFields);
    };

    const handleSubtypeFieldChange = (key: string, value: any, related?: Record<string, any>) => {
        setCustomFields(fields => fields.filter(field => field.key !== key && !Object.prototype.hasOwnProperty.call(related ?? {}, field.key)));
        // Directly merge into config without going through getBaseConfig()
        // which strips subtype-specific keys like chat_base_url, chat_model, etc.
        const updated = { ...config, [key]: value, ...related };
        onChange(updated);
    };

    const handleFieldChange = (index: number, field: 'key' | 'value', value: string) => {
        const activeSubtype = selectedSubtype ?? inferSubtype(config);
        if (field === 'key' && PERSONA_KEYS.includes(value)) {
            toast.error('Manage greeting and prompt on the Agents page.');
            return;
        }
        if (field === 'key' && getManagedSubtypeKeys(activeSubtype).has(value)) {
            toast.error(`“${value}” is configured in Provider Configuration above.`);
            return;
        }

        const newFields = [...customFields];
        newFields[index] = { ...newFields[index], [field]: value };
        setCustomFields(newFields);

        // Propagate changes to parent immediately
        if (newFields[index].key || field === 'key') { // Update if key exists or we are changing the key
            const baseConfig = getBaseConfig();
            const customProps: any = {};
            newFields.forEach(f => {
                if (f.key) {
                    let v: any = f.value;
                    if (v === 'true') v = true;
                    else if (v === 'false') v = false;
                    else if (!isNaN(Number(v)) && v !== '') v = Number(v);
                    customProps[f.key] = v;
                }
            });
            onChange({ ...baseConfig, ...customProps });
        }
    };

    const addField = () => {
        if (customFields.length < 10) {
            setCustomFields([...customFields, { key: '', value: '' }]);
        }
    };

    const removeField = (index: number) => {
        const fieldToRemove = customFields[index];
        const newFields = customFields.filter((_, i) => i !== index);
        setCustomFields(newFields);

        // Remove key from config
        if (fieldToRemove.key) {
            const newConfig = { ...config };
            delete newConfig[fieldToRemove.key];

            // Re-apply remaining fields to be safe
            newFields.forEach(f => {
                if (f.key) {
                    let v: any = f.value;
                    if (v === 'true') v = true;
                    else if (v === 'false') v = false;
                    else if (!isNaN(Number(v)) && v !== '') v = Number(v);
                    newConfig[f.key] = v;
                }
            });

            onChange(newConfig);
        }
    };

    // Helper to get options for a specific key based on provider name/type
    const getOptionsForKey = (key: string) => {
        // Try to infer provider from name or type
        const name = (config.name || '').toLowerCase();
        let providerKey = '';

        if (name.includes('openai') && name.includes('realtime')) providerKey = 'openai_realtime';
        else if (name.includes('openai')) providerKey = 'openai';
        else if (name.includes('groq')) providerKey = 'groq';
        else if (name.includes('deepgram')) providerKey = 'deepgram';
        else if (name.includes('google') || name.includes('gemini')) providerKey = 'google_live';

        // If we identified a provider, ONLY show options for that provider
        if (providerKey && PROVIDER_OPTIONS[providerKey]) {
            return PROVIDER_OPTIONS[providerKey][key] || null;
        }

        // Only fallback to all options if we couldn't identify the provider
        // This prevents "deepgram" showing "gpt" models if the key is just "model"
        const allOptions = new Set<string>();
        Object.values(PROVIDER_OPTIONS).forEach(p => {
            if (p[key]) {
                p[key].forEach(opt => allOptions.add(opt));
            }
        });

        if (allOptions.size > 0) return Array.from(allOptions);
        return null;
    };

    return (
        <div className="space-y-8">
            {/* Core Identity */}
            <div className="space-y-4 border-b border-border pb-6">
                <ProviderFormSection tab="connection"><div className="flex justify-between items-start">
                    <h4 className="font-semibold flex items-center gap-2">
                        Provider Details
                        <HelpTooltip content="Basic identification for this provider." />
                    </h4>
                    <div className="w-32">
                        <FormSwitch
                            label="Enabled"
                            checked={config.enabled ?? true}
                            onChange={(e) => updateConfig({ enabled: e.target.checked })}
                        />
                    </div>
                </div></ProviderFormSection>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <ProviderFormSection tab="models"><FormInput
                        label="Provider Name"
                        value={config.name || ''}
                        onChange={(e) => updateConfig({ name: (e.target.value || '').toLowerCase() })}
                        placeholder={config.type === 'full' ? "e.g., my-openai-agent" : "e.g., my_provider_stt"}
                        disabled={!isNew || (config.type !== 'full' && nameLocked)}
                        tooltip={config.type === 'full' ? "Unique identifier for this agent." : "Suffix (_stt, _llm, _tts) is enforced after capability selection."}
                    /></ProviderFormSection>

                    <ProviderFormSection tab="connection"><FormSelect
                        label="Provider Type"
                        options={PROVIDER_TYPES}
                        value={config.type === 'full' ? 'full' : 'modular'}
                        onChange={(e) => handleTypeChange(e.target.value)}
                        tooltip="Full Agent = all-in-one; Modular = single capability (STT/LLM/TTS)."
                    /></ProviderFormSection>
                </div>

                <ProviderFormSection tab="models"><div className="space-y-2">
                    <FormLabel>Capabilities</FormLabel>
                    <div className="flex gap-4">
                        {config.type === 'full' ? (
                            CAPABILITIES.map(cap => (
                                <Field key={cap.value} className="flex items-center space-x-2 opacity-70 cursor-not-allowed" label={<><span className="text-sm">{cap.label}</span></>} help="Select which pipeline capability this provider supplies. Provider keys must use the matching capability suffix."><Toggle role="checkbox" checked disabled /></Field>
                            ))
                        ) : (
                            CAPABILITIES.map(cap => {
                                const selected = (config.capabilities || []).includes(cap.value);
                                const lockChange = !isNew && (config.capabilities || []).length === 1;
                                return (
                                    <Field key={cap.value} className={`flex items-center space-x-2 ${lockChange ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer'}`} label={<><span className="text-sm">{cap.label}</span></>} help="Select which pipeline capability this provider supplies. Provider keys must use the matching capability suffix."><Toggle
                                            role="checkbox"
                                            className="text-primary"
                                            checked={selected}
                                            disabled={lockChange}
                                            onChange={() => handleCapabilityChange(cap.value)}
                                        /></Field>
                                );
                            })
                        )}
                    </div>
                    {config.type !== 'full' && (
                        <p className="text-xs text-muted-foreground mt-1">
                            Select exactly one capability. Name will auto-suffix (e.g., <code>_stt</code>) and then lock.
                        </p>
                    )}
                </div></ProviderFormSection>

                {/* Unregistered Provider Warning */}
                {config.type && !isRegisteredProvider(config) && (
                    <ProviderFormSection tab="models"><div className="bg-amber-500/10 border border-amber-500/30 text-amber-700 dark:text-amber-400 p-4 rounded-md">
                        <div className="flex items-start gap-3">
                            <AlertTriangle className="w-5 h-5 flex-shrink-0 mt-0.5" />
                            <div className="space-y-2">
                                <p className="font-semibold">Unregistered Provider Type</p>
                                <p className="text-sm">{getUnregisteredReason(config)}</p>
                                <p className="text-sm">
                                    This provider can be saved but <strong>will not work in pipelines</strong> until engine support is added.
                                </p>
                                <p className="text-xs text-amber-600 dark:text-amber-500">
                                    Supported types: {REGISTERED_PROVIDER_TYPES.join(', ')}
                                </p>
                            </div>
                        </div>
                    </div></ProviderFormSection>
                )}

                {/* Groq Tool Calling Warning */}
                {(config.name || '').toLowerCase().includes('groq') && (
                    <ProviderFormSection tab="models"><div className="bg-amber-500/10 border border-amber-500/30 text-amber-700 dark:text-amber-400 p-4 rounded-md">
                        <div className="flex items-start gap-3">
                            <AlertTriangle className="w-5 h-5 flex-shrink-0 mt-0.5" />
                            <div className="space-y-2">
                                <p className="font-semibold">Groq Tool Calling Limitation</p>
                                <p className="text-sm">
                                    Groq does not support function/tool calling reliably and will return errors if tools are enabled.
                                </p>
                                <p className="text-sm">
                                    Tools are allowlisted for each <strong>agent</strong>. If this provider is backed by Groq, leave agent tools empty.
                                </p>
                            </div>
                        </div>
                    </div></ProviderFormSection>
                )}
            </div>

            {/* Modular Provider Subtype Selection + Fields */}
            {config.type !== 'full' && (config.capabilities || []).length === 1 && (() => {
                const cap = (config.capabilities || [])[0] as SubtypeCapability;
                const subtypes = MODULAR_SUBTYPES[cap] || [];
                return (
                    <div className="space-y-4 border-b border-border pb-6">
                        <ProviderFormSection tab="connection"><h4 className="font-semibold flex items-center gap-2">
                            Provider Configuration
                            <HelpTooltip content="Select the type of provider to see its specific settings." />
                        </h4></ProviderFormSection>

                        <ProviderFormSection tab="connection"><FormSelect
                            label={`${cap.toUpperCase()} Provider Type`}
                            options={[
                                { value: '', label: 'Select provider type...' },
                                ...subtypes.map(s => ({ value: s.id, label: s.label })),
                            ]}
                            value={selectedSubtype?.id || ''}
                            onChange={(e) => handleSubtypeChange(e.target.value)}
                            tooltip="Choose which type of provider this is. This determines the available settings and correct YAML field names."
                        /></ProviderFormSection>

                        {selectedSubtype && (
                            <div className="space-y-4">
                                <ModularSubtypeForm
                                    subtype={selectedSubtype}
                                    config={config}
                                    onChange={handleSubtypeFieldChange}
                                />
                                {((cap === 'llm' && ['openai', 'google', 'telnyx', 'telenyx', 'minimax'].includes(selectedSubtype.yamlType)) || (cap === 'stt' && ['deepgram', 'deepgram_flux', 'google'].includes(selectedSubtype.id))) && (
                                    <ProviderFormSection tab="connection"><ProviderCredentialsCard
                                        providerKey={isNew ? undefined : config.name}
                                        credentialType="api-key"
                                        label={`${selectedSubtype.label} API Key`}
                                        procedure={credentialProcedure(selectedSubtype, config, cap)}
                                        placeholder="Paste provider API key"
                                        envVarFallback={cap === 'stt' ? `${selectedSubtype.yamlType.toUpperCase()}_API_KEY` : `${String(config.name || selectedSubtype.yamlType).replace(/_llm$/i, '').toUpperCase()}_API_KEY`}
                                        inlineValue={
                                            config.api_key ||
                                            (config.api_key_env
                                                ? `\${${config.api_key_env}}`
                                                : undefined)
                                        }
                                        helpText={
                                            selectedSubtype.yamlType === 'openai'
                                                ? 'For a trusted self-hosted endpoint with no authentication, save the literal value “not-needed”.'
                                                : 'The key is stored in an owner-only provider-scoped file and is never written into webhook configuration.'
                                        }
                                        onConfigPatch={(patch) => {
                                            const next = { ...config, ...patch };
                                            Object.keys(next).forEach((key) => next[key] === undefined && delete next[key]);
                                            onChange(next);
                                        }}
                                    /></ProviderFormSection>
                                )}
                                {cap === 'tts' && selectedSubtype.yamlType === 'fishaudio' && (
                                    <ProviderFormSection tab="connection"><ProviderCredentialsCard
                                        providerKey={isNew ? undefined : config.name}
                                        credentialType="api-key"
                                        label="Fish Audio API Key"
                                        placeholder="Paste Fish Audio API key"
                                        envVarFallback="FISH_AUDIO_API_KEY"
                                        inlineValue={
                                            config.api_key ||
                                            (config.api_key_env
                                                ? `\${${config.api_key_env}}`
                                                : undefined)
                                        }
                                        helpText="Stored in an owner-only provider-scoped file. Use Test Connection to verify it without exposing the key."
                                        onConfigPatch={(patch) => {
                                            const next = { ...config, ...patch };
                                            Object.keys(next).forEach((key) => next[key] === undefined && delete next[key]);
                                            onChange(next);
                                        }}
                                    /></ProviderFormSection>
                                )}
                            </div>
                        )}

                        {!selectedSubtype && subtypes.length > 0 && (
                            <ProviderFormSection tab="connection"><p className="text-sm text-muted-foreground italic">
                                Select a provider type above to configure connection settings.
                            </p></ProviderFormSection>
                        )}
                    </div>
                );
            })()}

            {/* Connection Details — only for Full Agents (modular providers use subtype form above) */}
            {(config.type === 'full' || (config.type !== 'full' && (config.capabilities || []).length !== 1)) && (
                <ProviderFormSection tab="connection"><div className="space-y-4 border-b border-border pb-6">
                    <h4 className="font-semibold flex items-center gap-2">
                        Connection Settings
                    </h4>

                    {(config.type || 'modular') === 'full' ? (
                        <div className="space-y-3">
                            <FormInput
                                label="Base URL / WebSocket URL"
                                value={config.base_url || ''}
                                onChange={(e) => updateConfig({ base_url: e.target.value })}
                                placeholder="wss://api.provider.com/v1/realtime"
                                tooltip="Required for full agents. Used for combined STT/LLM/TTS APIs."
                            />
                        </div>
                    ) : (
                        <p className="text-sm text-muted-foreground">Select a capability to configure connection settings.</p>
                    )}
                </div></ProviderFormSection>
            )}

            {/* Dynamic Configuration */}
            <div className="space-y-4">
                <ProviderFormSection tab="advanced"><div className="flex justify-between items-center">
                    <h4 className="font-semibold flex items-center gap-2">
                        {selectedSubtype ? 'Additional Configuration Fields' : 'Configuration Fields'}
                        <HelpTooltip content={selectedSubtype
                            ? 'Advanced key-value pairs not already provided in Provider Configuration above.'
                            : 'Add up to 10 custom key-value pairs for provider configuration.'}
                        />
                    </h4>
                    <button
                        type="button"
                        onClick={addField}
                        disabled={customFields.length >= 10}
                        className="text-xs flex items-center gap-1 text-primary hover:underline disabled:opacity-50"
                    >
                        <Plus className="w-3 h-3" /> Add Field
                    </button>
                </div></ProviderFormSection>

                {selectedSubtype ? (
                    <ProviderFormSection tab="models"><div className="text-xs text-muted-foreground">
                        Optional advanced settings only. Fields already shown in Provider Configuration are kept in sync there and are not repeated here.
                    </div></ProviderFormSection>
                ) : config.type !== 'full' && (
                    <ProviderFormSection tab="models"><div className="text-xs text-muted-foreground">
                        {(() => {
                            const cap = (config.capabilities || [])[0];
                            if (cap === 'stt') return 'Examples: model / stt_model (e.g., whisper-1, nova-2)';
                            if (cap === 'llm') return 'Examples: model (e.g., gpt-4o-mini), max_tokens, temperature';
                            if (cap === 'tts') return 'Examples: voice_name / tts_voice, tts_model';
                            return 'Select a capability to see example fields.';
                        })()}
                    </div></ProviderFormSection>
                )}

                {PERSONA_KEYS.filter(key=>!isNew && typeof config[key] === 'string').map(key=>(
                    <ProviderFormSection tab="models" key={key}><InheritedField name={key}><Field label={key === 'greeting' ? 'Greeting' : key === 'instructions' ? 'System Instructions' : 'Prompt'} help="Provider text is a fallback for agents that inherit it. Configure agent-specific conversation text on the agent page.">
                        <TextArea value={config[key]} onChange={event=>updateConfig({[key]:event.target.value})}/>
                    </Field></InheritedField></ProviderFormSection>
                ))}
                <ProviderFormSection tab="advanced"><div className="space-y-3">
                    {customFields.length === 0 && (
                        <div className="text-sm text-muted-foreground italic p-2 border border-dashed rounded">
                            {selectedSubtype
                                ? 'No additional fields configured. Use “Add Field” only for an advanced setting not available above.'
                                : 'No custom fields added. Click "Add Field" to configure specific settings like model or voice.'}
                        </div>
                    )}

                    {customFields.map((field, index) => {
                        const options = getOptionsForKey(field.key);
                        return (
                            <div key={index} className="flex gap-3 items-start">
                                <div className="flex-1">
                                    <TextInput
                                        type="text"
                                        className="font-mono"
                                        aria-label={`Configuration key ${index + 1}`}
                                        placeholder={selectedSubtype ? 'Additional key' : 'Key (e.g. model)'}
                                        value={field.key}
                                        onChange={(e) => handleFieldChange(index, 'key', e.target.value)}
                                    />
                                </div>
                                <div className="flex-1 flex items-center gap-2">
                                    <TextInput
                                        type="text"
                                        aria-label={`Value for ${field.key || `configuration key ${index + 1}`}`}
                                        placeholder="Value (e.g. gpt-4o)"
                                        value={field.value}
                                        onChange={(e) => handleFieldChange(index, 'value', e.target.value)}
                                    />
                                    {options && (
                                        <HelpTooltip content={
                                            <div className="text-xs">
                                                <p className="font-semibold mb-1">Suggested Values:</p>
                                                <ul className="list-disc list-inside max-h-40 overflow-y-auto">
                                                    {options.map(opt => <li key={opt}>{opt}</li>)}
                                                </ul>
                                            </div>
                                        } />
                                    )}
                                </div>
                                <button
                                    type="button"
                                    onClick={() => removeField(index)}
                                    className="p-2 text-muted-foreground hover:text-destructive transition-colors"
                                >
                                    <Trash2 className="w-4 h-4" />
                                </button>
                            </div>
                        );
                    })}
                </div></ProviderFormSection>

                {config.type === 'full' && (
                    <ProviderFormSection tab="models"><div className="bg-blue-50/50 dark:bg-blue-900/10 p-3 rounded text-xs text-muted-foreground border border-blue-100 dark:border-blue-900/20">
                        <p className="font-semibold mb-1">Tip: Full Agents usually require:</p>
                        <ul className="list-disc list-inside space-y-1">
                            <li><code>continuous_input</code>: true (Required)</li>
                            <li><code>input_encoding</code>: mulaw</li>
                            <li><code>output_encoding</code>: mulaw</li>
                        </ul>
                    </div></ProviderFormSection>
                )}
            </div>
        </div>
    );
};

export default GenericProviderForm;
