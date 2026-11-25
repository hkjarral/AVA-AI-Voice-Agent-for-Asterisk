type Service = { container?: string; image?: string; health?: string };
type Snapshot = { head?: string; settings_hash?: string; services?: Record<string, Service | null> };
type Evidence = {
  before?: Snapshot; after?: Snapshot;
  old_services_healthy?: boolean; target_on_disk?: boolean; settings_match?: boolean;
};

function fingerprint(value?: string) {
  if (!value || !/^(sha256:)?[a-f0-9]{40,64}$/.test(value)) return 'Unverified';
  return <code title={value}>{value.replace('sha256:', '').slice(0, 12)}</code>;
}

function serviceState(service?: Service | null) {
  if (!service) return 'Unverified';
  const health = ['healthy','unhealthy','starting'].includes(service.health ?? '') ? service.health : 'unknown';
  return <>{fingerprint(service.image)} · {health}</>;
}

export default function FailedBuildEvidence({stage, reason, evidence, onRetry, retryDisabled}: {
  stage?: string; reason: string; evidence?: Evidence; onRetry?: () => void; retryDisabled?: boolean;
}) {
  const preflight = stage === 'resource_preflight';
  const build = Boolean(evidence) || (stage === 'docker_failure' && reason.startsWith('An image build failed'));
  const before = evidence?.before;
  const after = evidence?.after;
  const services = ['ai_engine','admin_ui','local_ai_server'].filter(name =>
    name in (before?.services ?? {}) || name in (after?.services ?? {}));
  return <section aria-label="Update failure" className="space-y-2 rounded-md border border-destructive/30 bg-destructive/10 p-3 text-sm">
    <h3 className="font-medium">{preflight ? 'The update was refused before it started.' :
      build ? 'The update stopped while building an image.' : stage?.replace(/_/g,' ') || 'Update failed'}</h3>
    {preflight && <p>Your checkout, operator configuration and running services stayed as they were.</p>}
    <p>{reason}</p>
    {build && <>
      {evidence?.old_services_healthy && <p>The previous containers were still healthy when the update stopped.</p>}
      {evidence?.target_on_disk && <p>The code on disk matched the update target.</p>}
      {evidence?.settings_match && <p>The saved operator configuration matched its pre-update fingerprint.</p>}
      {(!evidence?.old_services_healthy || !evidence?.settings_match || !evidence?.target_on_disk) &&
        <p>AVA could not verify every part of the installation. Check the recorded values before choosing a recovery action.</p>}
      {evidence && <table className="w-full text-left">
        <caption className="text-left">Checks recorded at the time of failure</caption>
        <thead><tr><th>Check</th><th>Before update</th><th>After failure</th></tr></thead>
        <tbody>
          <tr><th>Git commit</th><td>{fingerprint(before?.head)}</td><td>{fingerprint(after?.head)}</td></tr>
          <tr><th>Operator configuration</th><td>{fingerprint(before?.settings_hash)}</td><td>{fingerprint(after?.settings_hash)}</td></tr>
          {services.map(name=><tr key={name}><th>{name}</th><td>{serviceState(before?.services?.[name])}</td><td>{serviceState(after?.services?.[name])}</td></tr>)}
        </tbody>
      </table>}
      <ol className="list-decimal space-y-1 pl-5">
        <li><strong>Roll back</strong> to restore the previous code and configuration. Open this job in Recent Runs to check whether its saved source is available.</li>
        <li><strong>Retry the build</strong> after freeing the required resources. A Local AI build requires 3.5 GiB of physical RAM and 8 GiB of available memory plus free swap. Allow 2 GiB of Docker storage plus 6 GiB for the engine, 4 GiB for Admin and 16 GiB for Local AI when selected. The preflight also checks space for a backup.</li>
      </ol>
      {onRetry && <button type="button" onClick={onRetry} disabled={retryDisabled}
        className="rounded-md border border-border px-3 py-2 hover:bg-accent disabled:opacity-50">Retry the build</button>}
    </>}
  </section>;
}
