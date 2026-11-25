# Back up or restore AVA configuration

Checked on November 24, 2026 against the Raw YAML export and import controls. A configuration ZIP can contain credentials embedded in configuration files even when optional secrets are excluded. Keep the archive in your organization's restricted backup storage.

1. Open **Developer → Raw YAML** and select **Export**. Enter the current password for your signed-in administrator account.
2. For a configuration-only backup, leave **Include credentials from .env and operator account and scoped API token hashes** clear. Select it only when your recovery plan needs those protected records. Select **Download backup**.
3. Move the ZIP from your browser's download folder into approved private storage. Label the installation and date. Before a restore, keep a separate current backup of the destination and confirm that the host recovery login is available to its authorized operator.
4. Inspect the selected ZIP's filenames offline on a trusted workstation. Check that it belongs to the intended installation and contains the configuration you expect. AVA recognizes the root files `ai-agent.local.yaml`, `ai-agent.yaml`, and `.env`, and its own exported operator account snapshot. The import confirmation applies these files to the running installation.
5. Return to **Raw YAML**, select **Import** and choose the intended ZIP. Read **Import Configuration?**. Files provided by the ZIP replace the corresponding current settings. Select **Import** only after checking that scope.
6. When the ZIP includes operator accounts, AVA prompts for **Current password**. Review the replacement of named accounts and scoped token records, then select **Restore accounts**. Existing named sessions end, service credentials are reissued, and the host recovery login remains available.
7. After AVA reloads, sign in with a restored account if needed. Open **Change History** to check the grouped import, review the restored configuration, and follow the installation's apply or restart prompt when safe. Verify the intended users, roles, token status and connection settings.

**Troubleshooting**

- **Backup ZIP rejected.** Use the original AVA ZIP and check its root filenames. A directory of extracted files or an unrelated archive cannot restore an AVA configuration.
- **Password refused or too many attempts.** Enter the current password for the signed-in account. Wait for an active lockout to expire before retrying. The password authorizes the operation; treat the downloaded ZIP itself as sensitive.
- **Restore interrupted or access changed.** Use the host recovery login if required. Inspect the grouped import in **Change History** and resolve the displayed recovery state before trying another import. Review grants and revoke restored scoped tokens whose access should have ended since the backup.
