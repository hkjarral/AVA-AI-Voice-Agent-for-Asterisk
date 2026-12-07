# Check or restore engine pairing

Checked on November 24, 2026 against the shipped Compose mounts, the Admin signer, and the engine's verification checks. The AVA administrator reviews pairing in Admin. The host operator checks service ownership and mounts.

1. Open **System → Docker → Engine pairing**. Read the status. On the installation host, the operator can run `agent check` and read the **Engine pairing** row. **Engine paired** means Admin can match its private key with its published public key. A mount warning still requires the host check below.
2. Confirm Admin and the AI Engine share the local loopback network. The normal Linux Compose installation runs both on the same host network. If your PBX or speech service lives on another host, keep this Admin-to-engine connection local. Copying a public key to a separate engine host cannot enable privileged requests over that remote address.
3. For Compose, open this installation's Compose configuration. Under **admin_ui**, check that the named volume `engine_trust` is mounted at `/var/lib/ava-engine-trust` read-write. Under **ai_engine**, check the same named volume and path are mounted read-only. Only these two services should mount the trust volume. Admin's separate `admin_state` volume belongs to Admin.
4. For a native installation, have the host operator create or verify the Admin service user's private state directory. Set `AAVA_ADMIN_STATE_DIR` to its absolute path, owned by that user with mode `0700`. The Admin-owned trust directory `/var/lib/ava-engine-trust` uses mode `0755`. Admin publishes `admin.pub` there with mode `0644`; grant the engine read access only. Leave the private key in Admin's state directory with mode `0600`.
5. If the Compose mounts were wrong, schedule a maintenance window with no active calls. Recreate the affected Admin and engine services using the installation's normal update procedure so the corrected mounts take effect. Reopen **System → Docker** and run `agent check` again.
6. If the mounts are correct and the card still says **Engine not paired**, select **Re-pair engine**. Review the key replacement notice before choosing **Replace key**. The previous key stops authorizing requests. First-start pairing on a healthy fresh installation happens automatically.
7. Check the card again for **Engine paired**, then repeat the original signed action when ready. Keep the new private key on this installation. Its configuration ZIP contains no copy of that key.

**Troubleshooting**

- **Unsafe mounts.** Recheck read-write versus read-only, the shared volume name and other containers using it. After correcting the mounts, choose **Check pairing again**.
- **Container mount permissions could not be verified.** The checker could not inspect Docker. Have the host operator verify the effective mounts. Native installations require the ownership and permission check in step 4.
- **Pairing storage unavailable** or a signed operation still fails. Ask the host operator to check free space, the private directory ownership, trust-file modes, and whether the engine is reachable on loopback. Re-pair only after addressing the reported condition.
