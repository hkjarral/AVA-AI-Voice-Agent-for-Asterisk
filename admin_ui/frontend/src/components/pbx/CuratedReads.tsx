import { useRef, useState } from 'react';
import axios from 'axios';
import HelpTooltip from '../ui/HelpTooltip';
import {useSettingsForm} from '../../hooks/useSettingsForm';
import {Button, Toggle, TextInput, Select} from '../ui';
type Key = 'uptime' | 'channels' | 'pjsip_module' | 'queues' | 'endpoints' | 'contacts' | 'version' | 'media_inventory' | 'modules' | 'workload' | 'applications' | 'bridge_inventory' | 'installed_display';
type Settings = { version: number; enabled: Record<Key, boolean> };
type Observation = {
    coverage: 'known' | 'unknown';
    observed_at: number;
    reason?: string | null;
    data: Record<string, number | string | boolean> | null;
};
const groups: { key: Key; label: string; command: string }[] = [
    { key: 'installed_display', label: 'Other Asterisk displays', command: 'core show functions' },
    { key: 'applications', label: 'Dialplan application registration', command: 'core show applications' },
    {key:'bridge_inventory',label:'Bridge observations',command:'bridge show all'},
    { key: 'workload', label: 'PBX workload', command: 'core show taskprocessors' },
    { key: 'media_inventory', label: 'Media inventory', command: 'core show codecs' },
    { key: 'version', label: 'Asterisk version', command: 'core show version' },
    { key: 'queues', label: 'Queue display counts', command: 'queue show' },
    { key: 'endpoints', label: 'Endpoint display counts', command: 'pjsip show endpoints' },
    { key: 'contacts', label: 'Contact display counts', command: 'pjsip show contacts' },
    { key: 'uptime', label: 'System uptime', command: 'core show uptime' },
    { key: 'channels', label: 'Channel counts', command: 'core show channels count' },
    { key: 'modules', label: 'Module inventory', command: 'module show' },
    { key: 'pjsip_module', label: 'PJSIP module', command: 'module show like res_pjsip.so' },
];
const mediaForms = [
    {command: 'core show codecs', label: 'All codec rows'},
    {command: 'core show codecs audio', label: 'Audio codec rows'},
    {command: 'core show codecs video', label: 'Video codec rows'},
    {command: 'core show codecs image', label: 'Image codec rows'},
    {command: 'core show codecs text', label: 'Text codec rows'},
    {command: 'core show channeltypes', label: 'Registered channel drivers'},
    {command: 'core show file formats', label: 'Registered file formats'},
    {command: 'core show image formats', label: 'Registered image formats'},
];
function detail(key: Key, value: Observation) {
    if (value.coverage !== 'known' || !value.data) {
        switch (value.reason) {
            case 'remote_host': return 'This check needs Asterisk on the same host as AVA. For a separate PBX, open the remote connection check.';
            case 'busy': return 'Another check is running. Try again in a moment.';
            case 'socket_identity_unverified': return 'AVA could not verify the local Asterisk socket. Open System → Asterisk and run the connection check.';
            case 'display_not_advertised': return 'AVA could not verify that exact display as safe in this installation’s Asterisk help. Check the command spelling. Displays that can print credentials are withheld.';
            case 'invalid_evidence': return 'AVA could not verify the format of this Asterisk listing. Check it on the PBX. Its current status is unknown.';
            case 'disabled': return 'This check was turned off. Reload the settings to see the current choices.';
            default: return 'AVA could not read this measurement. Check the connection in System → Asterisk and try again.';
        }
    }
    const data = value.data;
    if (key === 'installed_display') {
        const count = data.value;
        switch (data.measurement) {
            case 'log_level': return `The SIP library reported logging level ${count}.`;
            case 'active_channels': return `Asterisk reported ${count} active call ${count === 1 ? 'channel' : 'channels'}. One call can use several channels.`;
            case 'calendar_types': return `Asterisk listed ${count} calendar integration types.`;
            case 'listed_ciphers': return `Asterisk listed ${count} available encryption ciphers. This does not show which cipher a call used.`;
            case 'functions': return `Asterisk reported ${count} installed dialplan functions.`;
            case 'failed_faxes': return `Asterisk reported ${count} failed faxes in its statistics.`;
            case 'version': return `The installed module reported version ${count}.`;
            case 'empty': return 'Asterisk reported that it found no objects for this display.';
            default: return `Asterisk reported the operational text below with private-looking values hidden.${data.truncated ? " This is a partial listing; omitted rows cannot establish totals or absence." : " This display alone does not establish service or call health."}`;
        }
    }
    if (key === 'bridge_inventory') {
        if ('observed_bridge_technologies' in data) return `Asterisk displayed ${data.observed_bridge_technologies} bridge technology rows with ${data.observed_suspended_technologies} suspended. There is no native total; this is not complete inventory or a readiness check.`;
        return `Asterisk displayed ${data.observed_bridges} bridge ${data.observed_bridges === 1 ? 'row' : 'rows'} with ${data.observed_bridge_member_channels} bridge-member ${data.observed_bridge_member_channels === 1 ? 'channel' : 'channels'}. Memberships are not distinct calls or people. There is no native total; these rows do not prove complete inventory, media health or transfer success.`;
    }
    if (key === 'workload') {
        if ('reported_alerted_subsystems' in data) return `Asterisk reported ${data.reported_alerted_subsystems} alerted taskprocessor subsystems. Only the zero-alert listing is currently verified; positive or unfamiliar listings remain unknown. This does not establish PBX health.`;
        return `Asterisk listed ${data.reported_taskprocessors} taskprocessors with ${data.queued_tasks} queued tasks across ${data.nonempty_queues} nonempty queues. The largest current queue is ${data.largest_current_queue}; the historical maximum depth is ${data.historical_max_depth}. The processed-task counter totals ${data.processed_tasks}. Historical counters are not current backlog or reported subsystem alerts.`;
    }
    if (key === 'modules') {
        if (data.state) {
            if (data.state === 'not_loaded') return 'The exact requested module was not listed. This does not establish phone-line health.';
            return `The exact requested module is ${data.state === 'running' ? 'running' : 'not running'}. Its use count is ${data.use_count}. This is not a phone-line health check.`;
        }
        return `Asterisk listed ${data.observed_modules} modules: ${data.running_modules} running and ${data.not_running_modules} not running. Names and descriptions are not shared.`;
    }
    if (key === 'media_inventory') {
        if ('registered_channeltypes' in data) return `Asterisk listed ${data.registered_channeltypes} registered channel drivers. Registration does not establish readiness.`;
        if ('registered_file_formats' in data) return `Asterisk listed ${data.registered_file_formats} registered file formats. Registration does not establish usable media.`;
        if ('registered_image_formats' in data) return `Asterisk listed ${data.registered_image_formats} registered image formats. Registration does not establish usable media.`;
        return `Asterisk displayed ${data.observed_codecs} codec rows (${data.audio_codecs} audio, ${data.video_codecs} video, ${data.image_codecs} image, ${data.text_codecs} text). The listing has no total; these counts do not verify configured codecs or call compatibility.`;
    }
    if (key === 'version' && 'pjproject_version' in data) return `PJPROJECT version ${data.pjproject_version}. This does not establish provider readiness.`;
    if (key === 'applications') return 'state' in data ? `The exact requested dialplan application is ${data.state === 'registered' ? 'registered' : 'not registered'}. Registration does not establish working routing or calls.` : `Asterisk listed ${data.registered_applications} registered dialplan applications. This does not establish working routing or calls.`;
    if (key === 'queues')
        return `Asterisk listed ${data.observed_queues} queues with ${data.queued_callers} queued callers and ${data.observed_members} ${data.observed_members === 1 ? 'member' : 'members'}. These counts cover the displayed queues.`;
    if (key === 'endpoints' && data.schema_version === 3)
        return `Asterisk listed ${data.observed_endpoints} endpoints: ${data.unavailable_endpoints} marked Unavailable, ${data.not_in_use_endpoints} marked Not in use, and ${data.in_use_endpoints} marked In use across ${data.active_channels} active endpoint channels. These are endpoint-channel counts, not a count of distinct calls. Contact reachability and phone-line health are separate.`;
    if (key === 'endpoints' && data.schema_version === 2)
        return `Asterisk listed ${data.observed_endpoints} endpoints: ${data.unavailable_endpoints} marked Unavailable and ${data.not_in_use_endpoints} marked Not in use; ${data.available_contacts} Avail, ${data.nonqualified_contacts} NonQual and ${data.unavailable_contacts ?? 0} Unavail contact rows. NonQual reachability is unknown.`;
    if (key === 'contacts' && data.schema_version === 2)
        return `Asterisk listed ${data.observed_contacts} contacts: ${data.available_contacts} marked Avail, ${data.nonqualified_contacts} marked NonQual and ${data.unavailable_contacts ?? 0} marked Unavail. NonQual reachability is unknown.`;
    if (key === 'endpoints')
        return `Asterisk listed ${data.unavailable_endpoints} endpoints marked Unavailable with ${data.active_channels} active channels. These counts cover the displayed endpoints.`;
    if (key === 'contacts')
        return `Asterisk listed ${data.observed_contacts} contacts and marked ${data.available_contacts} available.`;
    if (key === 'version')
        return `Asterisk version ${data.version}. Build user and host are not included.`;
    if (key === 'uptime')
        return `Asterisk has run for ${data.uptime_seconds} seconds. The last reload was ${data.reload_seconds} seconds ago.`;
    if (key === 'channels')
        return `${data.active_calls} active calls across ${data.active_channels} channels. Asterisk has processed ${data.calls_processed} calls.`;
    return data.state === 'running'
        ? `The PJSIP module is running. Its use count is ${data.use_count}.`
        : 'res_pjsip.so is not loaded.';
}
export default function CuratedReads({ canManage, preservesSectionNavigation=false }: { canManage: boolean; preservesSectionNavigation?:boolean }) {
    const accepted = useRef<Settings | undefined>(undefined);
    const [installedForm, setInstalledForm] = useState('core show functions');
    const [technical, setTechnical] = useState(false);
    const [bridgeForm, setBridgeForm] = useState('bridge show all');
    const [workloadForm, setWorkloadForm] = useState('core show taskprocessors');
    const [mediaForm, setMediaForm] = useState('core show codecs');
    const [versionForm, setVersionForm] = useState('core show version');
    const [module, setModule] = useState('');
    const [application, setApplication] = useState('');
    const applicationValid = application === '' || /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(application);
    const [endpointSchema, setEndpointSchema] = useState('2');
    const moduleValid = module === '' || /^[A-Za-z][A-Za-z0-9_-]{0,59}\.so$/.test(module);
    const [queue, setQueue] = useState('');
    const queueValid = queue === '' || (/^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$/.test(queue) && queue.toLowerCase() !== 'rules');
    const [reading, setReading] = useState(false);
    const [message, setMessage] = useState('');
    const [results, setResults] = useState<Partial<Record<Key, Observation>>>({});
    const form = useSettingsForm<Settings>({
        preservesSectionNavigation,
        active: canManage,
        load: async () => {
            const {data} = await axios.get<Settings>('/api/pbx/catalog/settings');
            if (!data?.enabled) throw new Error('Display settings unavailable');
            return data;
        },
        save: async value => {
            const {data} = await axios.put<Settings>('/api/pbx/catalog/settings', {
                expected: value.version, enabled: value.enabled,
            });
            accepted.current = data;
            setResults({});
            setMessage('Display settings saved.');
        },
        acceptedValue: value => accepted.current ?? value,
    });
    const settings = form.savedValue;
    const choices = form.value?.enabled;
    const busy = form.saving || reading;
    async function read(key: Key, command: string) {
        if (key === 'installed_display') command = installedForm;
        if (key === 'bridge_inventory') command = bridgeForm;
        if (key === 'workload') command = workloadForm;
        if (key === 'applications' && !applicationValid) return;
        if (key === 'applications' && application) command = `core show application ${application}`;
        if (key === 'media_inventory') command = mediaForm;
        if (key === 'version') command = versionForm;
        if (key === 'modules' && !moduleValid) return;
        if (key === 'modules' && module !== '') command = `module show like ${module}`;
        if (key === 'queues' && !queueValid) return;
        if (key === 'queues' && queue !== '') command = `queue show ${queue}`;
        setReading(true);
        setMessage('');
        try {
            const pjsip = key === 'endpoints' || key === 'contacts';
            let response;
            const schemas = !pjsip ? [undefined] : key === 'endpoints' && endpointSchema === '3' ? [3, 2, undefined] : [2, undefined];
            for (const schema of schemas) {
                try {
                    response = await axios.post('/api/pbx/catalog/read', {
                        command,
                        ...(key === 'installed_display' && technical ? {raw:true} : {}),
                        ...(schema === undefined ? {} : {listing_schema: schema}),
                    });
                    break;
                } catch (error) {
                    if (schema === undefined || (error as {response?: {status?: number}})?.response?.status !== 422) throw error;
                }
            }
            if (!response) throw new Error('Display schema unavailable');
            const { data } = response;
            setResults(previous => ({ ...previous, [key]: data }));
        } catch (error) {
            const status = axios.isAxiosError(error) ? error.response?.status : undefined;
            setMessage(status === 400 && key === 'installed_display' ?
                'AVA refused this display. Use a complete technical show or list command. Private settings and commands that change the phone system are excluded.' :
                'AVA could not read this measurement. Check your access and the Asterisk connection, then try again.'
            );
            setResults(previous => ({ ...previous, [key]: undefined }));
        } finally {
            setReading(false);
        }
    }
    return (
        <section className="space-y-3 rounded border p-4" aria-label="Asterisk status checks">
            <h2 className="text-lg font-semibold">Asterisk status checks</h2>
            <p>
                Choose which measurements people can request in AVA and in a linked direct chat. Enable a group and save it before using its Read button. Channel and queue counts require call read permission. The uptime group also permits the seconds format; channel counts also permit the fixed core call-counter forms in Ask AVA. These observations do not verify a requested reload or successful calls.
            </p>
            <p>
                When someone requests a check in chat, their chat provider receives the result. PJSIP reads count displayed rows only. Not in use is an endpoint device state; a contact may be static or registered. NonQual is not qualified and does not establish current reachability or mean offline. Unavail records Asterisk’s qualification failure; it does not establish carrier or call health. A listed contact does not prove registration. To test whether calls can reach you, place a test call.
            </p>
            {form.error != null && <p role="alert">AVA could not confirm the display settings. <Button variant="secondary" disabled={busy} onClick={() => void form.reload()}>Reload settings</Button></p>}
            {message && <p role="status">{message}</p>}
            {settings &&
                choices &&
                groups.map(group => (
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded border p-3" key={group.key}>
                        <h3>{group.label}</h3>
                        {group.key === 'installed_display' && <HelpTooltip ariaLabel="About other Asterisk displays"
                            content="AVA checks the command against help on your phone system. In a direct chat, the chat provider receives the sanitized operational text and any technical output you request."/>}
                        {canManage && (
                            <label>
                                <Toggle
                                    role="checkbox"
                                    aria-label={`Enable ${group.label}`}
                                    checked={choices[group.key] === true}
                                    disabled={busy}
                                    onChange={event =>
                                        form.setValue({...form.value!, enabled: {...choices, [group.key]: event.target.checked}})
                                    }
                                />{' '}
                                Enable {group.label} <HelpTooltip content="Allows this reviewed read when the display-group settings are saved." ariaLabel={`Enable ${group.label} help`}/>
                            </label>
                        )}
                        {group.key === 'installed_display' && <div className="w-full space-y-2">
                            <label>Exact Asterisk display <HelpTooltip content="Enter the full display command. AVA checks which commands this phone system supports." ariaLabel="Exact Asterisk display help"/>
                                <TextInput value={installedForm} maxLength={90} disabled={busy || !settings.enabled.installed_display}
                                    onChange={event=>{setInstalledForm(event.target.value); setResults(previous=>({...previous,installed_display:undefined}));}} />
                            </label>
                            <p>1. Enter the full display, such as core show functions. 2. Choose Read Other Asterisk displays. AVA checks which commands your phone system supports.</p>
                            {settings.enabled.installed_display && <label><Toggle role="checkbox" checked={technical} disabled={busy || !settings.enabled.installed_display}
                                onChange={event=>{setTechnical(event.target.checked); setResults(previous=>({...previous,installed_display:undefined}));}} /> Include the sanitized technical output <HelpTooltip content="Includes sanitized operational text in the requested display. Review it before sharing." ariaLabel="Sanitized technical output help"/></label>}
                        </div>}
                        {group.key === 'applications' && <label className="w-full space-y-1">
                            <span>One exact application name (optional)</span> <HelpTooltip content="Leave blank for the registered count. Names are case-sensitive. Registration does not verify working routing or calls." ariaLabel="One exact application name (optional) help"/>
                            <TextInput aria-label="One exact application name (optional)" value={application} maxLength={64} disabled={busy || !settings.enabled.applications}
                                onChange={event => {setApplication(event.target.value);setResults(previous => ({...previous,applications:undefined}));}} />
                            <span className="block text-sm">Leave blank for the registered count. Names are case-sensitive. Registration does not verify working routing or calls.</span>
                        </label>}
                        {group.key === 'modules'  && <label className="w-full space-y-1">
                            <span>One exact module file (optional)</span> <HelpTooltip content="Leave blank for module counts. Use one exact .so file; substring or ambiguous matches stay unknown." ariaLabel="One exact module file (optional) help"/>
                            <TextInput aria-label="One exact module file (optional)" value={module} maxLength={63} disabled={busy || !settings.enabled.modules}
                                onChange={event => {setModule(event.target.value);setResults(previous => ({...previous,modules:undefined}));}} />
                            <span className="block text-sm">Leave blank for module counts. Use one exact .so file; substring or ambiguous matches stay unknown. The res_pjsip.so command keeps the separate PJSIP module switch below. Module names and descriptions are not shared.</span>
                        </label>}
                        {group.key === 'queues' && <label className="w-full space-y-1">
                            <span>One exact queue (optional)</span> <HelpTooltip content="Leave blank for the reviewed queue listing. Queue names are case-sensitive." ariaLabel="One exact queue (optional) help"/>
                            <TextInput aria-label="One exact queue (optional)" value={queue} maxLength={64} disabled={busy || !settings.enabled.queues}
                                onChange={event => {setQueue(event.target.value); setResults(previous => ({...previous, queues: undefined}));}} />
                            <span className="block text-sm">Leave blank for the reviewed queue listing. Queue names are case-sensitive; only letters, digits, underscore and hyphen are supported. Other layouts remain unknown.</span>
                        </label>}
                        {group.key === 'bridge_inventory' && <label className="w-full space-y-1">
                            <span>Bridge display</span> <HelpTooltip content="Choose observed bridge memberships or listed technologies. Displayed rows do not establish a native total." ariaLabel="Bridge display help"/>
                            <Select aria-label="Bridge display" aria-describedby="bridge-display-help" value={bridgeForm} disabled={busy || !settings.enabled.bridge_inventory}
                                onChange={event => {setBridgeForm(event.target.value);setResults(previous=>({...previous,bridge_inventory:undefined}));}}>
                                <option value="bridge show all">Observed bridge memberships</option>
                                <option value="bridge technology show">Listed bridge technologies</option>
                            </Select>
                            <span id="bridge-display-help" className="block whitespace-normal text-sm">Active bridge counts require call read permission. Both lists have no native total and report displayed rows only. Only reviewed holding-bridge and unsuspended technology layouts qualify; other output remains unknown. Names, IDs and channel details are not shared.</span>
                        </label>}
                        {group.key === 'workload' && <label className="w-full space-y-1">
                            <span>Workload display</span> <HelpTooltip content="This measures task queues, not calls. It does not measure CPU use or call health." ariaLabel="Workload display help"/>
                            <Select aria-label="Workload display" value={workloadForm} disabled={busy || !settings.enabled.workload}
                                onChange={event => {setWorkloadForm(event.target.value); setResults(previous => ({...previous, workload: undefined}));}}>
                                <option value="core show taskprocessors">Current task queues and historical counters</option>
                                <option value="core show taskprocessor alerted subsystems">Reported taskprocessor subsystem alerts</option>
                            </Select>
                            <span className="block text-sm">This measures task queues, not calls. It does not measure CPU use or call health. Unverified output remains unknown.</span>
                        </label>}
                        {group.key === 'endpoints' && <label className="w-full space-y-1">
                            <span>Endpoint display</span> <HelpTooltip content="Active endpoint counts require call read permission. Older servers may return the compatible idle listing." ariaLabel="Endpoint display help"/>
                            <Select aria-label="Endpoint display" aria-describedby="endpoint-display-help" value={endpointSchema} disabled={busy || !settings.enabled.endpoints}
                                onChange={event => {setEndpointSchema(event.target.value); setResults(previous => ({...previous, endpoints: undefined}));}}>
                                <option value="2">Idle inventory (compatible)</option>
                                <option value="3">Include active endpoints</option>
                            </Select>
                            <span id="endpoint-display-help" className="block whitespace-normal text-sm">Active endpoint counts require call read permission. Only reviewed active layouts qualify. Caller, channel and dialplan details are never shared. Older servers may return the compatible idle listing.</span>
                        </label>}
                        {group.key === 'media_inventory'  && <label className="w-full space-y-1">
                            <span>Media display</span> <HelpTooltip content="Choose the reviewed media inventory to read from this phone system." ariaLabel="Media display help"/>
                            <Select aria-label="Media display" value={mediaForm} disabled={busy || !settings.enabled.media_inventory}
                                onChange={event => {setMediaForm(event.target.value); setResults(previous => ({...previous, media_inventory: undefined}));}}>
                                {mediaForms.map(form => <option key={form.command} value={form.command}>{form.label}</option>)}
                            </Select>
                        </label>}
                        {group.key === 'version' && <label className="w-full space-y-1">
                            <span>Version display</span> <HelpTooltip content="Choose the Asterisk or PJPROJECT version display." ariaLabel="Version display help"/>
                            <Select aria-label="Version display" value={versionForm} disabled={busy || !settings.enabled.version}
                                onChange={event => {setVersionForm(event.target.value); setResults(previous => ({...previous, version: undefined}));}}>
                                <option value="core show version">Asterisk</option>
                                <option value="pjsip show version">PJPROJECT</option>
                            </Select>
                        </label>}
                        <Button variant="secondary"
                            type="button"
                            disabled={busy || !settings.enabled[group.key] || (group.key === 'queues' && !queueValid) || (group.key === 'modules' && !moduleValid) || (group.key === 'applications' && !applicationValid)}
                            onClick={() => read(group.key, group.command)}
                        >
                            Read {group.label}
                        </Button>
                        <p>{settings.enabled[group.key] ? 'Enabled' : 'Disabled'}</p>
                        {results[group.key] && (
                            <>
                                <p>{detail(group.key, results[group.key]!)}</p>
                                {group.key === 'installed_display' && results[group.key]?.coverage === 'known' &&
                                    <pre className="whitespace-pre-wrap break-words text-sm">{String(results[group.key]?.data?.output || '')}</pre>}
                                <p>
                                    Checked at{' '}
                                    {new Date(results[group.key]!.observed_at * 1000).toISOString()}
                                </p>
                            </>
                        )}
                    </div>
                ))}
            {canManage && settings && (
                <Button type="button" disabled={busy || !form.dirty} onClick={() => void form.save()}>
                    Save display groups
                </Button>
            )}
        </section>
    );
}
