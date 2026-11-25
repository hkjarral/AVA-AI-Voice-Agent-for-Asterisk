# Interrupted updates

In **System → Updates**, use **Recent Runs → Follow job** to reopen the exact job after a browser or Admin restart. A quiet log or “stale” heartbeat does not prove that its runner stopped. An unfinished job continues to block a new Web update or rollback.

An authenticated administrator can choose **Cancel this update and allow rollback**. Review the job ID in the confirmation. Cancellation does not stop a container, terminate a process, run rollback, change active-call guards, or delete a lock, journal, source reference or backup.

The server checks the saved running record against this installation's actual Admin bind mount and connected Docker daemon. It must inspect the complete bounded runner inventory twice, find no retained container for that exact job, and hold both the Web submission lease and the existing shared CLI/updater lock. A changed job or daemon invalidates the check. The journal records the administrator, time, prior state digest and proof; repeating the same confirmed request returns the same cancellation.

After cancellation, refresh Recent Runs. Select **Rollback** only when its separate source and backup checks allow it. Review the source job, target and backup again. Existing active-call checks still apply. Cancellation preserves recovery metadata; it does not certify that a named branch still points to the old source. A later upgrade can move a previously checked-out rollback branch. Use the independently verified recovery source required by the rollback check.

## When cancellation is refused

- **Starting / never-launched reservation:** no saved running evidence proves that a runner launched. Image preparation or a delayed request could still create it. Wait for a final result. If preparation was interrupted and cannot finish, use verified host recovery rather than editing the journal to invent a running or failed state.
- **Runner still retained:** even an exited container could be restarted. Wait for normal automatic runner removal. If it remains, have the installation's host administrator verify recovery using the [upgrade recovery guide](INSTALLATION.md#update-planner-recovery-including-issue-518). This button never removes or kills it.
- **Shared lock or submission lease held:** an actual CLI, runner, preparation request or cancellation check is still using it. The refusal clears when that process releases its lock. Age alone never clears it.
- **Docker unreachable, changed daemon, missing install identity, incomplete/oversized inventory, or verification timeout:** absence is not evidence. Restore the correct local Docker and project connection, then refresh. Legacy running jobs with matching installation and runner-produced recovery metadata can be checked when the current serving Admin container ID also matches Docker inspection. The shipped Compose has no custom hostname or host-UTS override. A legacy custom hostname or ambiguous container identity without a recorded daemon witness is refused; use verified host recovery. New reservations record the daemon identity before launch. Incomplete legacy records cannot be safely cancelled here.
- **Job changed while reviewed:** refresh and review the current exact job. A heartbeat or a final result can invalidate the old confirmation.
- **Uncertain runner creation or response:** a Docker timeout may have created a runner. Its starting/running reservation remains visible instead of being marked failed. Follow its exact ID in Recent Runs; refresh the original job first. A response can be lost after a durable write. Do not start another job or repeatedly submit an unconfirmed action.

New runners check the durable cancellation before startup writes, and the CLI checks a reused Web job/backup identity while holding the unchanged updater lock. An old retained runner without this fence is never accepted merely because its container is stopped. No process is killed to make a check pass.

These are recovery controls for this installation. They do not establish call, provider or carrier readiness. Rollback and host recovery have their own data and migration limits; see [operator migration rollback boundaries](OPERATOR_MIGRATION.md#rollback-boundaries).
