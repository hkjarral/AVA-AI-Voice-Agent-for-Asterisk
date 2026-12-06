# Docker build checks and recovery

This guide covers the v7.7.5 builder and preflight flow. Older checkouts, including v7.7.1, need
the [legacy recovery commands](CLI_TOOLS_GUIDE.md#standalone-compose-and-older-helpers).

## Check before building

Run `./preflight.sh` for system, resource, permissions, network and PBX checks.
It is read-only by default; review suggested changes before explicitly running
`sudo ./preflight.sh --apply-fixes`. No build check edits Docker configuration,
creates an insecure builder, restarts Docker or pulls base images.

Run this as the user who will install/update AVA:

```bash
./preflight.sh --build-check
```

The JSON report contains builder, driver, context, UID, engine ID, node status
and `connectivity: not-probed`. It checks Docker access, the actual builder,
Compose `build --print`, and Bake `--allow`/`--load` capabilities. A stopped
container builder is reported without bootstrapping it. A real build is still
required to verify registry access, package downloads and image loading.

`sudo` can change HOME, Docker credentials, context, socket and builder settings.
A successful root check does not qualify the login user. `install.sh` consumes a
fresh preflight build report under its own identity and stops on failure.
The Compose plugin works directly; preflight does not require or create a
`docker-compose` compatibility alias. Preflight proposes platform package-manager commands for missing/outdated CLI
capabilities; it no longer installs a pinned amd64-only Buildx binary. If a
manually installed user plugin shadows the package, inspect that user's plugin
paths and rerun the capability check after correcting it.

Full preflight retains its existing CPU/RAM/disk, permissions and runtime checks;
build readiness alone does not qualify a PBX, GPU or complete fresh installation.

The UI bootstrap limits its private umask to environment-file creation. It
prepares the data/media directory entries for runtime UID 1000, including after
a partially applied preflight, without changing existing database or media files.

## One builder for each operation

AVA uses the built-in `default` builder attached to the active Docker context.
It ignores a globally selected custom builder unless `BUILDX_BUILDER` explicitly
selects it. The choice applies to Compose, export and Bake retries, CLI updates,
Admin UI builds, updater-image builds and packaged rollback. Global builder
selection is unchanged. Docker endpoint/context overrides remain in force.
Direct updater-image builds explicitly load their result into Docker too; a
successful custom-builder build must produce the local image used to start the
updater, rather than leaving it only in BuildKit's cache.

To intentionally use a custom builder:

```bash
BUILDX_BUILDER=my-builder ./scripts/compose-build.sh admin_ui
```

That builder must be available to the executing identity. Admin/updater containers
have their own Docker client configuration; a host-only named builder is not
automatically available inside them. An unavailable explicit builder fails with
instructions instead of silently switching. For recurring GUI use, configure the
override in its environment and make the builder configuration accessible there;
otherwise retain `default`. Never copy registry credentials into an issue report.

Build explicit services before starting them. Preserve project and Compose
overlays on both commands. Compose plugin and standalone Compose 2+ are supported.
For example, with the plugin:

```bash
./scripts/compose-build.sh -p asterisk-ai-voice-agent admin_ui &&
  docker compose -p asterisk-ai-voice-agent up -d --no-build --pull never admin_ui
```

The shared runner retries only the exact Compose host-network entitlement error.
It exports the same services/options, validates the selected default group and
requested definitions (unused definitions may be exported by older Compose), and runs
Bake with `--allow=network.host --load` and explicit targets. It does not retry
unrelated errors, grant `security.insecure`, or recreate containers after failure.
Engine changes still require the updater's active-call checks and recovery journal.

## Diagnose the failing layer

| Failure | Check / recovery |
| --- | --- |
| `additional privileges requested ... --allow=network.host` | Use the helper; do not pass this flag to `compose up`. Upgrade Compose/Buildx if capability checks fail. |
| `load metadata`, `FROM`, `lookup registry-1.docker.io: i/o timeout` | BuildKit daemon DNS/proxy/egress. A custom `docker-container` builder has its own network. Build-step host networking does not change it. |
| `RUN apt-get/pip/npm`, `Temporary failure resolving` | Build-step DNS, proxy, repository availability, TLS and egress. Read the actual failing command. |
| Unauthorized / rate limited | Registry login/credentials and pull limits for the executing identity. Entitlement retries do not repair these. |
| No space left / disk quota | `docker system df` and filesystem free space. Remove only operator-approved unused resources; avoid blanket prune commands. |
| Permission denied / daemon unavailable | Socket access and actual Docker endpoint/context. Recheck as the installing user; do not assume sudo uses the same daemon. |

After diagnosing a custom builder failure, explicitly test the built-in builder
with `BUILDX_BUILDER=default ./scripts/compose-build.sh admin_ui` (or the selected
service). The same policy applies to `ai_engine`; drain calls before recreation.
Manual `docker pull python:...` / `docker pull node:...` commands are unnecessary.
A host lookup or successful pull proves only that path, not custom BuildKit DNS.

If network configuration needs repair, preserve existing daemon/BuildKit settings,
use resolvers/proxies approved for that environment, validate the merged config,
and schedule any restart with the operator. Never overwrite `daemon.json` with a
generic DNS snippet or restart the host's running containers as an installation fix.

Docker contracts: [builder/context selection](https://docs.docker.com/build/builders/),
[Compose build/export](https://docs.docker.com/reference/cli/docker/compose/build/),
[Bake entitlements and image loading](https://docs.docker.com/reference/cli/docker/buildx/bake/).

## Update storage capacity

The update preview and Prepare for 8.0 list the selected build components, their allowance, backup contribution and each limiting filesystem by mount point. Available space on the Dashboard or Docker's data-root alone does not establish containerd capacity. Docker's data-root and an external containerd image store may reside on different filesystems; relocating one does not relocate the other. See [Docker daemon data directory](https://docs.docker.com/engine/daemon/#daemon-data-directory).

Review the mount with insufficient space before confirmation. The remedy is to grow the filesystem that holds `/var/lib`: follow [grow the filesystem that holds /var/lib](#grow-the-filesystem-that-holds-varlib) below. On FreePBX 17 that is the `/var` logical volume (19 GiB by default), which also holds the distro containerd store even when Docker's data-root is elsewhere. The storage probe only accepts a containerd store on the same filesystem as `/var/lib`, so moving the store to another filesystem is not a supported fix. Do not move a live store, edit an unverified path or delete rollback images to bypass the guard. Verify the actual mounted store and rerun preflight afterward.

For a verified 7.x → 7.7.x hop, unavailable external-store proof is a warning; that capacity is unknown, not sufficient. Independently measured insufficient capacity remains blocking. For the later 8.0 hop, that proof is mandatory. From the **7.7.x installation directory**, the administrator reviews and runs `sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage` on the native Linux Docker host. Reprepare after Docker/containerd restarts or storage mount changes. This script is absent in 7.7.5: on the first hop, fetch it from the target release ref as described in [prepare external storage before the first hop](UPGRADE_7_7_6.md#prepare-external-storage-before-the-first-hop), and use the [source 7.7.5 CLI fallback](UPGRADE_7_7_6.md#source-775-cli-fallback) for blocked first-hop discovery.

The build allowance for all three services with the qualified default CPU Local AI profile is **17 GiB**: 2 GiB base headroom + 3 GiB engine + 4 GiB Admin + 8 GiB Local AI. GPU, custom or unrecognized Local AI profiles retain a 16 GiB component, making the all-service allowance **25 GiB**. Only selected service components are charged. This is a planning allowance, not a universal minimum or a promise that every GPU/custom build will fit.

Cold and cached-warm builds were measured on native Ubuntu 26.04, AMD64, Docker 29.4.2 using filesystem free-space (`statvfs`) samples every 0.5 seconds. Existing images and build cache were retained; no pruning was used. Peak additional filesystem usage for the cold selected-service builds was:

| Component | Sampled cold peak increase | Build allowance |
| --- | ---: | ---: |
| Engine | 1.614 GiB | 3 GiB |
| Admin | 3.013 GiB | 4 GiB |
| Local AI, qualified default CPU profile | 6.350 GiB | 8 GiB |
| Sum of service peaks | 10.977 GiB | 15 GiB, plus 2 GiB base headroom |

Cached-warm repeats added at most 4 MiB in the sampled free-space measurements. The engine and Admin coefficients leave margins over their observed cold peaks. The default CPU Local AI allowance leaves 1.650 GiB above its sampled peak. The lower allowance applies only when the selected build can be qualified against that measured profile; GPU, custom, other-architecture or unrecognized builds keep the larger allowance because they were not measured. Subsecond peaks, other architectures, downloaded models and custom layouts are not established by these measurements; allow additional space where needed.

Backup space is charged additionally on the filesystem that holds it, with shared-filesystem accounting avoiding duplicate charges. Existing rollback images and cache already occupy the measured filesystem: their size is reflected in available free space and is not charged a second time. Retain rollback images; the allowance is not an instruction to prune them.

### Grow the filesystem that holds /var/lib

Use this when the update preview or Prepare for 8.0 reports too little space on the filesystem that holds `/var/lib` (the containerd store and the probe's marker both live there). On FreePBX 17 this is the `/var` logical volume, 19 GiB by default. Every step below runs online, with calls and services still up; nothing needs to be stopped. Take a backup of the server first, and never move or copy the live containerd store to another disk: the probe will refuse a store that is not on the `/var/lib` filesystem.

1. Check how much is missing. Run `df -h /var/lib` and compare the available figure with the required figure shown in the update preview. Grow by at least the difference; a few extra GiB leaves room for rollback images.
2. Grow the virtual disk in your hypervisor (VMware, Proxmox, Hyper-V, cloud console). Then run `lsblk` and `sudo pvs` to find the disk (for example `/dev/sda`), the partition that holds the LVM physical volume (for example `/dev/sda2`, or an extended partition `/dev/sda2` containing a logical partition `/dev/sda5`) and the volume group name.
3. Grow the partition with `growpart` (package `cloud-guest-utils` on Debian and Ubuntu, `cloud-utils-growpart` on RHEL-based systems). For a single partition: `sudo growpart /dev/sda 2`. For an extended partition with a logical partition inside it, grow the extended partition first, then the logical one: `sudo growpart /dev/sda 2` followed by `sudo growpart /dev/sda 5`. Use the numbers from step 2.
4. Tell LVM the physical volume is bigger: `sudo pvresize /dev/sda5` (or the partition from step 2).
5. Grow the logical volume that holds `/var`. Find it with `df -h /var` (for example `/dev/mapper/<vg>-var`), then run `sudo lvextend -L +<size>G /dev/<vg>/<lv>` with the size from step 1.
6. Grow the filesystem to fill the volume. Check the type with `df -Th /var`. For ext4: `sudo resize2fs /dev/<vg>/<lv>`. For xfs: `sudo xfs_growfs /var`.
7. Confirm with `df -h /var/lib`, then from the AVA installation directory run `sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage` again (on the first hop, fetch the probe as described in [prepare external storage before the first hop](UPGRADE_7_7_6.md#prepare-external-storage-before-the-first-hop)) and re-run the update preview or Prepare for 8.0.

If any step fails, stop and ask your server administrator or [get help](../README.md#community-and-support) with the exact command and message. Do not delete rollback images, update jobs or backups to make room.
