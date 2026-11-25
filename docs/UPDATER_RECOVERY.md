# Interrupted updates

Open **System → Updates → Recent Runs → Follow job**. You can reopen the same job after closing your browser or restarting Admin. If the job is still **Starting**, wait at least 10 minutes after the last activity. A long build can be quiet while it is still working.

1. Select **Cancel this update and allow rollback** and confirm the job ID. AVA checks the Docker server for this installation twice, looks for containers that could still run the job, and checks whether the web or command-line updater is in use. For a job marked **Starting**, it also checks the start time, the job record, the log and any partial writes. Any sign of recent work means you should wait.
2. Refresh the job. **Cancelled** means AVA saved who cancelled it and when. If the response was interrupted, reopen the same job to see what was saved.
3. To go back to an earlier version, select the **source update that made the backup**. Review its recovery point and select **Rollback** when offered. Cancelling an update that never started may produce no backup of its own. AVA checks the recovery source and active calls again. [Rollback boundaries](OPERATOR_MIGRATION.md#rollback-boundaries)

## When cancellation is refused

If Docker is disconnected, restore the original connection first. If another update is active, follow that update until it finishes. A stopped container can still be started again. Wait for Docker to remove it normally. If the same refusal persists, ask the person who manages the installation to perform these checks on the Linux server.

1. Open a terminal in this AVA installation as its usual operator. Record the job ID and current time from Recent Runs. Run `pwd -P`, `git rev-parse HEAD`, `docker context show` and `docker compose ps`. Confirm the checkout and Docker server match the installation you opened in Admin. A different Docker context can show an empty list even while the original update is running.
2. Run `docker ps -a --format '{{.Names}}  {{.Status}}'`. Look for **aava-update-** or **aava-rollback-** followed by the first 12 characters of the job ID. If a container still exists, record its name and status. Leave it in place. If a command fails or there may be another updater, restore access and repeat the check.
3. Run `lslocks` and look for the installation’s `.agent/updates/control.lock` and `.agent/updates/update.lock`. A listed holder means another process is working. Check the modification times of this exact job’s JSON and log in `.agent/updates/jobs/` with `ls -l`. Leave the locks, job files and backups in place. An empty lock list alone cannot establish that cancellation is safe.
4. After 10 quiet minutes on the correct server, reopen the original job and try cancellation again. If the job or container still cannot be identified, keep the existing services running. Give your host administrator the job ID, times, current commit, container names and statuses. Omit logs, configuration and credentials. Before any manual restoration, identify the matching source and backup and follow the installation’s [update recovery procedure](INSTALLATION.md#update-planner-recovery-including-issue-518).
