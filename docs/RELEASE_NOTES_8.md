# AVA 8.0 release notes (draft)

Coming from 7.7.6 or older? Update to 7.7.7 first; see the [upgrade guide](UPGRADE_8.md#1-if-you-are-on-776-or-older).

This is the 8.0 release-page draft. It does not announce publication of an 8.0 release or RC. Use the exact published tag named by the release maintainer. See the [changelog](../CHANGELOG.md) for the feature list and contributor credit, and [What changes in 8.0](UPGRADE_8.md#what-changes-in-80) for operator guidance.

## 1. If you are on 7.7.6 or older

1. Open **System → Updates → Advanced** and select `release/7.7`.
2. Review the preview and update to **7.7.7**. Wait until the update finishes and verify the version and agreed test call.
3. Open **Prepare for 8.0** in the updated **Updates** page. Run the checks and resolve items needing action. A backup is recommended and advisory.
4. When the intended 8.0 release or RC is available and the check allows it, follow [the full upgrade procedure](UPGRADE_8.md), review the fresh preparation and confirm that exact target. If the page says **"AVA 8.0 is not available yet."**, stay on 7.7.7 and check later.

7.7.7 checks and prepares the server for the major update; a direct jump from 7.7.6 or older is not the supported path. **Older Updates pages may offer 8.0 directly under Stable. Choose release/7.7 first.**

## 2. If you already updated straight to 8.0

Record the current version and installed images. Keep the original update job and any pre-upgrade recovery copy. Do not reinstall 7.7.7 over the current 8.0 data just to get the preparation check.

The first-start checklist is pending in the 8.0 release candidate. Its planned notice is:

> This server was updated to 8.0 without the 7.7.7 preparation. Calls keep working. Check these items now:

The planned notice identifies missing preparation; it is not a call-health result. The planned **Mark as checked** action records acknowledgement and does not repair the installation. Until that checklist is available, use [the manual checks and concrete actions](UPGRADE_8.md#2-if-you-already-updated-straight-to-80):

| Item | Next action |
| --- | --- |
| **Server and storage** | Verify Docker, Compose, capacity and the selected release's prerequisites. Resolve deficiencies before another update. |
| **Installation access** | Review a fresh update preview; use the guide's ownership recovery route for the message that names the problem. Do not change owners in bulk. |
| **People and sign-in** | Confirm administrator access, review **Users**, and follow the selected release's account notes. Preserve account data if access fails and get help. |
| **Agents and settings** | Review active/default Agents, routing, credentials, greetings and tools; compare retained Agents and History. Fix problems in the AVA admin pages. |
| **Active calls** | Check engine and PBX call state. Pause new calls and wait for current calls to finish before further changes; use the agreed test window to verify two-way audio. |
| **Backup** | Locate and verify the pre-upgrade copy, if available. A new 8.0 backup cannot recreate older data. Backup is advisory; use the verified restore route only with matching evidence. |
| **AVA 8.0 release** | Match actual source and running images to the chosen published release or RC and its prerequisites. Keep the job evidence if the version is uncertain. |

Without a verified backup, AVA warns: "You have not verified a backup. If the upgrade fails, you may not be able to go back." Preserve newer business records before any restore. Follow [verified recovery](UPGRADE_8.md#go-back-to-the-previous-version) and [upgrade help](../README.md#community-and-support) for failed or uncertain checks; do not force checkout, edit migration markers or delete update locks. Keep credentials, caller data, private logs and recovery copies out of public help requests.
