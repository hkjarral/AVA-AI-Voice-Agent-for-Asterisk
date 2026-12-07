# Connect an external reporting database

Checked on November 24, 2026 against the export settings, saved connection test and queue worker. The database administrator prepares the reporting destination; the AVA administrator controls which call data leaves AVA.

1. Ask the database administrator to create a dedicated reporting database or schema in PostgreSQL, MySQL or MariaDB. Give a dedicated export account access to that destination from the Admin and AI Engine hosts. It needs to create the export tables and select, insert, update and delete rows in them.
2. Obtain the connection URL through your secret store. Use the database driver scheme for your service (`postgresql://`, `mysql://` or `mariadb://`). Ask the database administrator to include the correct host, port, database, encoded credentials and certificate-verification settings for the deployment.
3. In AVA, open **Environment → System → Call History → External database export**. Enter the URL in **Export database URL**, or select **Replace Export database URL** to change a saved value. Check **Table prefix**; the default is `ava_`.
4. Choose **Transcripts** and **Caller numbers** independently. Both default to **Mask**. Choose **Omit** if the destination does not need those fields. **Include** sends unmasked values. Review the destination and access policy before enabling export.
5. Select **Save Changes**. Once the URL is saved, choose **Test saved connection**. The Admin test can create the export tables and inserts then deletes a synthetic probe row. A successful result reads **Saved connection succeeded**.
6. Turn on **Enable call export**, save it, and use **Apply Changes** during a maintenance window with no active calls. Applying recreates the AI Engine. Select **Refresh status** under **Engine export status** and confirm it shows **Enabled**.
7. After an eligible call record is queued, check **Last successful export** and the queued count. A database administrator can verify that the prefixed calls table contains the record for the expected installation. An empty queue before any calls have been exported is normal.
8. To export existing history, use **Backfill call history**. Enter **From (UTC)** and **Until (UTC, exclusive)**, review the period and select **Queue date range**. For a recorded gap, **Use gap range** fills these fields. The confirmation reports how many new queue entries were created.

**Troubleshooting**

- **Test saved connection** is disabled. Save the URL and pending export settings first. For a connection failure, check the database name, reachability from Admin, TLS trust and privileges to create tables and write and delete the probe.
- The probe succeeds but the queue grows. Confirm the AI Engine received the saved settings after **Apply Changes**, check reachability from the engine host, and read **Engine export status**. Once the destination recovers, the worker can drain pending entries.
- **Quarantined** records remain. Correct the destination issue shown in the status, then backfill the affected UTC range. Tightening a privacy setting queues an update to exported records; separately retained copies and backups remain under the database operator's control.
