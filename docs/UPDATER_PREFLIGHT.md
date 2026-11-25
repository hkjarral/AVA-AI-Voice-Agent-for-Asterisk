# Understanding the update capacity check

The check does not build an image, remove Docker data or start an update. Its permission probes create, rename and delete only their own temporary job-directory files.

A Web preview is a forecast. Successful measurements may be reused for **less than 60 seconds**, with the same checkout, selected component set, Docker daemon, Admin image/container, policy and client configuration. Changes to source/snapshot inputs, job records or directory access invalidate that forecast. Failed checks are not cached. Every write-side check runs again, including updater-image preparation, job reservation, the selected application build and rollback. A preview does not authorize a write or reserve resources.

## Missing Buildx

If the check says **Docker Buildx is missing**, repair the environment that actually runs it:

1. For the host CLI, install Docker's `docker-buildx-plugin` package using the instructions for that Docker installation.
2. For Web updates, install or rebuild a matching AVA Admin/updater image containing Buildx. Installing the plugin only on the host does not add it inside the container.
3. Run `docker buildx version` in that same environment and retry. A plugin that exists but cannot inspect its worker receives a different connection/worker message.

## Older Docker and filesystem identity

AVA must measure the Docker host, not substitute the Admin container's unrelated filesystem. Where Docker supplies `DockerRootDir/engine-id`, the existing narrow identity-file check remains in use.

For a known pre-23 Docker with `overlay2`, Web preflight can use an immutable locally installed Admin-image helper. It inspects that exact helper's full container ID, image ID and overlay upper directory, then requires the helper's own hostname, root mount options and device to match. It mounts only the selected project and fixed host memory information; it gets no Docker socket, Docker root directory, host root, host PID namespace, extra capabilities or network. If separate project/Docker backing disks cannot be proved, AVA charges both allowances to the Docker budget.

This fallback is deliberately narrow. Missing or conflicting overlay metadata, another storage implementation, a changed daemon or an unidentifiable current Admin process refuses the Web check. The pre-23 positive path has synthetic shape tests; the available native rehearsal daemon uses Docker 29's different snapshotter, so this is not a claim of native pre-23 qualification.

When a Web check cannot identify the host:

1. On the actual installation host, run `agent update-preflight --services ai_engine,admin_ui` (include `local_ai_server` only when selected).
2. If its direct Docker-process/filesystem checks pass, use the normal guarded host CLI update. The native Linux fallback requires a positively identified local `dockerd` peer and matching process-root or mount/device evidence; a socket path or daemon ID alone is insufficient.
3. If that check cannot identify the host either, keep the installation unchanged and contact support. Do not invent an identity file, guess another disk or bypass the normal checks.

## What the disk allowances mean

The current conservative policy budgets **2 GiB** for updater/preparation, plus **6 GiB** for engine, **4 GiB** for Admin and **16 GiB** for Local AI when selected. The snapshot allowance is at least 2 GiB or twice the bounded snapshot-input inventory. These are **planning allowances**, not measured universal build minima. They include headroom for downloaded/build layers and retained images; they cannot predict every architecture, dependency change, cache state or Docker storage layout.

Read-only measurements on 25 November 2026 from the isolated ARM64 Linux/rootless Docker 29.10.1 rehearsal daemon give the following Docker-reported installed-image sizes. No image was built, pruned or replaced to collect this table.

| Native image set | Sum of Docker image Size, upper bound | Sum of per-image unique Size, lower bound |
|---|---:|---:|
| Historical d3aade54 engine + Admin | 1,886,637,251 bytes (1.757 GiB) | 1,445,288,286 bytes |
| Published v7.7.5/05cf7d62 engine + Admin | 2,243,981,509 bytes (2.090 GiB) | 1,343,789,135 bytes |
| Published v7.7.5/05cf7d62 engine + Admin + Local AI | 4,656,252,925 bytes (4.337 GiB) | 3,543,531,594 bytes |

The existing updater images separately reported 403,165,842 bytes (0.375 GiB) for d3aade54 and 545,608,077 bytes (0.508 GiB) for v7.7.5. These installed-image values do not measure updater-image preparation peak space.

The upper bound double-counts shared layers. The lower bound excludes layers shared with any other image on that daemon, including retained recovery and fixture images. Neither is a measurement of peak build space, reclaimable space or the next update's incremental cost. Exact image IDs, layer IDs and native Size/SharedSize evidence are retained with the private RC receipt.

Clean, separate peak-build measurements for those two selected image sets are **not available**. The existing warm re-upgrade trace includes Local AI, retained caches, service replacement and earlier rollback work; it cannot isolate per-set build peaks. Its five-second samples observed minimum guest free space of about 34.07 GiB and peak swap use of about 1.71 GiB, with no new OOM after adding swap. Those are historical sampled observations, not guaranteed instantaneous extrema or requirements. Current candidate-image build peaks remain unqualified. Keep retained runtime/recovery images and protect the recovery snapshot; follow the operator's separately reviewed storage guidance rather than treating image Size as disposable space.
