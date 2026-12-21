# Understanding the update capacity check

The check does not build an image, remove Docker data or start an update. Its permission probes create, rename and delete only their own temporary job-directory files.

A Web preview is a forecast. Successful measurements may be reused for **less than 60 seconds**, with the same checkout, selected component set, Docker daemon, Admin image/container, policy and client configuration. Changes to source/snapshot inputs, job records or directory access invalidate that forecast. Failed checks are not cached. Every write-side check runs again, including updater-image preparation, job reservation, the selected application build and rollback. A preview does not authorize a write or reserve resources.

## Memory on Proxmox LXC

With lxcfs, Admin 8.0.0 can report only 64 MiB of physical RAM even when the guest has more. Use the host CLI for that update. From Admin 8.0.1, the measurement process limits its own address space without placing a 64 MiB ceiling on the memory reported by lxcfs. Storage discovery and job-directory probes retain their Docker memory limits. If memory is still low, compare the result with `/proc/meminfo` in the guest and check its actual RAM and swap allocation before retrying.

## Missing Buildx

If the check says **Docker Buildx is missing**, repair the environment that actually runs it:

1. For the host CLI, install Docker's `docker-buildx-plugin` package using the instructions for that Docker installation.
2. For Web updates, install or rebuild a matching AVA Admin/updater image containing Buildx. Installing the plugin only on the host does not add it inside the container.
3. Run `docker buildx version` in that same environment and retry. A plugin that exists but cannot inspect its worker receives a different connection/worker message.

## Docker version and filesystem identity

**Web updates and rollback require Docker 23 or later.** An older or unverified Docker version stops the Web check before any helper, image preparation or update starts. AVA reports the installed version when it can verify it and gives two choices:

1. [Upgrade Docker](https://docs.docker.com/engine/install/) to 23 or later, then try again from Updates.
2. From the AVA installation directory on the server, run `agent update --plan`, then `agent update-preflight --services ai_engine,admin_ui` using the components selected by that plan. Add `local_ai_server` only if selected. If the checks pass, use the normal guarded `agent update`; otherwise follow the refusal instructions and keep the installation unchanged.

The host CLI remains supported on older Docker when its checks pass. Native rootless Docker 20.10.24 with overlay2 and no engine-id passed this check. That does not qualify Web updates on Docker 20: the isolated test daemon could not start a standard container under its normal AppArmor policy. No host security policy was changed to make it pass.

AVA measures the Docker host rather than substituting the Admin container's filesystem. Web checks require Docker's engine-id file and the existing narrow identity check. The native Linux host fallback requires a positively identified local `dockerd` peer and matching process-root or mount/device evidence; a socket path or daemon ID alone is insufficient. Unknown storage or an unreachable Docker server still refuses the check, regardless of Docker version. Do not invent an identity file, guess another disk or bypass the normal checks.

For external containerd storage, the isolated measurement helper normally receives only the Unix socket table for each verified daemon. Some Docker hosts refuse to mount that individual procfs file at container startup. Only for that specific missing-file error, AVA retries once with the same daemon PIDs’ read-only network metadata directories and submounts disabled. The helper still reads only the Unix socket tables from those directories. It checks both listener inodes, process identities, storage mounts and the evidence digest as before. Missing evidence or an unsupported mount option still blocks the normal upgrade. No host network access or daemon socket is added to the helper.

## What the disk allowances mean

The current conservative policy budgets **2 GiB** for updater/preparation, plus **3 GiB** for engine, **4 GiB** for Admin, **2 GiB** each for Bot and Agent, and **8 GiB** for a verified default CPU Local AI build or **16 GiB** for other Local AI builds when selected. The snapshot allowance is at least 2 GiB or twice the bounded snapshot-input inventory. These are **planning allowances**, not measured universal build minima. They include headroom for downloaded/build layers and retained images; they cannot predict every architecture, dependency change, cache state or Docker storage layout.

Read-only measurements on 25 November 2026 from the isolated ARM64 Linux/rootless Docker 29.10.1 rehearsal daemon give the following Docker-reported installed-image sizes. No image was built, pruned or replaced to collect this table.

| Native image set | Sum of Docker image Size, upper bound | Sum of per-image unique Size, lower bound |
|---|---:|---:|
| Historical d3aade54 engine + Admin | 1,886,637,251 bytes (1.757 GiB) | 1,445,288,286 bytes |
| Published v7.7.5/05cf7d62 engine + Admin | 2,243,981,509 bytes (2.090 GiB) | 1,343,789,135 bytes |
| Published v7.7.5/05cf7d62 engine + Admin + Local AI | 4,656,252,925 bytes (4.337 GiB) | 3,543,531,594 bytes |

The existing updater images separately reported 403,165,842 bytes (0.375 GiB) for d3aade54 and 545,608,077 bytes (0.508 GiB) for v7.7.5. These installed-image values do not measure updater-image preparation peak space.

The upper bound double-counts shared layers. The lower bound excludes layers shared with any other image on that daemon, including retained recovery and fixture images. Neither is a measurement of peak build space, reclaimable space or the next update's incremental cost. These values describe only the measured installation and do not establish a required minimum for other systems.

Clean, separate peak-build measurements for those two selected image sets are **not available**. The existing warm re-upgrade trace includes Local AI, retained caches, service replacement and earlier rollback work; it cannot isolate per-set build peaks. Its five-second samples observed minimum guest free space of about 34.07 GiB and peak swap use of about 1.71 GiB, with no new OOM after adding swap. Those are historical sampled observations, not guaranteed instantaneous extrema or requirements. Peak space for other image sets has not been measured. Keep retained runtime/recovery images and protect the recovery snapshot; follow the operator's separately reviewed storage guidance rather than treating image Size as disposable space.
