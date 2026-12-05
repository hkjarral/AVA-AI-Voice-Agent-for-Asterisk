export interface ResourcePreflight {
    capacity?: {
        components: { name: string; bytes: number }[];
        build_required_bytes: number;
        backup_required_bytes: number;
        filesystems: {
            kind: 'docker' | 'project' | 'containerd';
            mount_point: string;
            available_bytes: number;
            required_bytes: number;
            backup_bytes: number;
        }[];
        external_verified: boolean;
        allowance_scope?: string;
    };
    warnings?: string[];
}

const capacityBytes = (bytes: number) => `${(bytes / 1024 ** 3).toFixed(1)} GiB`;
export function StorageCapacity({ value, label }: { value: ResourcePreflight; label: string }) {
    return (
        <section
            aria-label={label}
            className="rounded-md border border-border p-3 space-y-2 text-sm"
        >
            <h3 className="font-medium">Storage before updating</h3>
            {value.capacity && (
                <>
                    {value.capacity.allowance_scope && <p>{value.capacity.allowance_scope}</p>}
                    <p>
                        Selected build allowance:{' '}
                        {capacityBytes(value.capacity.build_required_bytes)}; backup:{' '}
                        {capacityBytes(value.capacity.backup_required_bytes)}.
                    </p>
                    <ul className="list-disc pl-5">
                        {value.capacity.components.map(component => (
                            <li key={component.name}>
                                <code className="font-mono bg-muted px-1">{component.name}</code>:{' '}
                                {capacityBytes(component.bytes)}
                            </li>
                        ))}
                    </ul>
                    <div className="overflow-auto">
                        <table className="w-full text-left">
                            <thead>
                                <tr>
                                    <th>Store</th>
                                    <th>Mount</th>
                                    <th>Available</th>
                                    <th>Required</th>
                                    <th>Backup included</th>
                                </tr>
                            </thead>
                            <tbody>
                                {value.capacity.filesystems.map((filesystem, index) => (
                                    <tr key={`${filesystem.kind}-${index}`}>
                                        <td>{filesystem.kind}</td>
                                        <td>
                                            <code className="font-mono bg-muted px-1">
                                                {filesystem.mount_point}
                                            </code>
                                        </td>
                                        <td>{capacityBytes(filesystem.available_bytes)}</td>
                                        <td>{capacityBytes(filesystem.required_bytes)}</td>
                                        <td>{capacityBytes(filesystem.backup_bytes)}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                    <p>
                        External containerd capacity:{' '}
                        {value.capacity.external_verified ? 'verified' : 'not verified'}.
                    </p>
                    <p>
                        Docker’s data-root and containerd’s image store can use different
                        filesystems. Expand the limiting filesystem or plan a supported
                        containerd-store relocation; moving Docker’s data-root alone does not move
                        that store.{' '}
                        <a
                            className="text-primary underline"
                            href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/BUILD_TROUBLESHOOTING.md#update-storage-capacity"
                        >
                            Storage guidance
                        </a>
                    </p>
                </>
            )}
            {(value.warnings ?? []).map((warning, index) => (
                <pre key={index} className="whitespace-pre-wrap break-words font-mono text-xs">
                    {warning}
                </pre>
            ))}
        </section>
    );
}
