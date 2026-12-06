-- Historical schema49 installation layout; synthetic defaults; migration times normalized.
BEGIN TRANSACTION;
CREATE TABLE account_audit(
                seq INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, ts TEXT NOT NULL, actor TEXT,
                target TEXT NOT NULL, summary TEXT NOT NULL, changes TEXT NOT NULL, actor_principal_id TEXT);
CREATE TABLE account_import_issuance(
                created_by TEXT NOT NULL, issuance_id TEXT NOT NULL, PRIMARY KEY(created_by,issuance_id));
CREATE TABLE account_import_receipts(id TEXT PRIMARY KEY);
CREATE TABLE account_import_token_bindings(
                id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, created_by TEXT NOT NULL,
                scopes TEXT NOT NULL, expires_at TEXT, revoked_at TEXT, recovery_creator TEXT);
CREATE TABLE account_mutation_receipts(
                account_id TEXT NOT NULL,actor_id TEXT NOT NULL,operation TEXT NOT NULL,request_id TEXT NOT NULL,
                versioned INTEGER NOT NULL,PRIMARY KEY(account_id,actor_id,operation,request_id));
CREATE TABLE account_password_reset_requests(
                account_id TEXT NOT NULL, actor TEXT NOT NULL, request_id TEXT NOT NULL,
                PRIMARY KEY(account_id,actor,request_id));
CREATE TABLE accounts(
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                username_key TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('viewer','admin')), extra_capabilities TEXT NOT NULL,
                disabled INTEGER NOT NULL DEFAULT 0, token_version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, session_generation TEXT NOT NULL DEFAULT '', edit_version TEXT NOT NULL DEFAULT '');
CREATE TABLE agent_action_refs(
        ref_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('action','proposal')),
        name TEXT NOT NULL, inputs_json TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE agent_audit(
        id INTEGER PRIMARY KEY, at TEXT NOT NULL, turn_id TEXT, investigation TEXT, principal_hash TEXT NOT NULL,
        kind TEXT NOT NULL, name TEXT NOT NULL, args_hash TEXT NOT NULL, args_redacted_json TEXT NOT NULL,
        result_sha256 TEXT, result_bytes INTEGER, decision TEXT NOT NULL, latency_ms INTEGER, model TEXT, prompt_version TEXT);
CREATE TABLE agent_audit_retention(month TEXT PRIMARY KEY);
CREATE TABLE agent_cancel_outbox(
        turn_id TEXT PRIMARY KEY,created REAL NOT NULL,delivered REAL);
CREATE TABLE agent_card_cancellations(
        ref_id TEXT NOT NULL,scope TEXT NOT NULL,link_id TEXT NOT NULL,kind TEXT NOT NULL,
        version INTEGER NOT NULL,digest TEXT NOT NULL,at REAL NOT NULL,settled INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(ref_id,scope));
CREATE TABLE agent_card_origins(
        turn_id TEXT NOT NULL,item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,
        generation INTEGER NOT NULL,binding TEXT NOT NULL,boot_id TEXT,PRIMARY KEY(turn_id,item));
CREATE TABLE agent_eval_capture(
        id INTEGER PRIMARY KEY, at REAL NOT NULL, audit_id INTEGER, turn_id TEXT, name TEXT NOT NULL,
        result_redacted_json TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE agent_install(
        id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, first_bootstrapped_at REAL,
        last_seen_at REAL, health TEXT, api_version INTEGER, install_failure TEXT, generation INTEGER NOT NULL DEFAULT 0, draining INTEGER NOT NULL DEFAULT 0, draining_operation_id TEXT);
INSERT INTO "agent_install" VALUES(1,0,NULL,NULL,NULL,NULL,NULL,0,0,NULL);
CREATE TABLE agent_investigations(
        id TEXT PRIMARY KEY, conversation TEXT NOT NULL, conversation_epoch INTEGER NOT NULL, state TEXT NOT NULL
        CHECK(state IN ('active','awaiting_approval','awaiting_dispatch','closed','revoked')),
        taint INTEGER NOT NULL DEFAULT 0, verify_only INTEGER NOT NULL DEFAULT 0,
        opened_at REAL NOT NULL, last_turn_at REAL, closed_at REAL, purge_after REAL, close_reason TEXT, closed_by_turn TEXT);
CREATE TABLE agent_legacy_cards(
        turn_id TEXT NOT NULL,item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,
        generation INTEGER NOT NULL,binding TEXT NOT NULL,consumed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(turn_id,item));
CREATE TABLE agent_legacy_native_cards(
        receipt TEXT PRIMARY KEY,item TEXT NOT NULL,scope TEXT NOT NULL,action TEXT NOT NULL,
        version INTEGER NOT NULL,digest TEXT NOT NULL,channel TEXT NOT NULL,generation INTEGER NOT NULL,
        binding TEXT NOT NULL,consumed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE agent_queue(
        id INTEGER PRIMARY KEY, conversation TEXT NOT NULL, request_json TEXT NOT NULL, queued_at REAL NOT NULL);
CREATE TABLE agent_replies(
        turn_id TEXT NOT NULL, reply_seq INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('interim','final','notice')),
        text TEXT NOT NULL, evidence_json TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL,
        delivery TEXT CHECK(delivery IN ('sync','due','claimed','attempted','sent','held','uncertain','withheld')),
        handle TEXT UNIQUE, receipt TEXT UNIQUE, lease INTEGER, PRIMARY KEY(turn_id, reply_seq));
CREATE TABLE agent_resumes(
        resume_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('action','proposal')),
        ref_id TEXT NOT NULL, outcome TEXT NOT NULL, outcome_seq INTEGER NOT NULL, delivered_at REAL, acked_at REAL,
        UNIQUE(kind, ref_id, outcome_seq));
CREATE TABLE agent_revocations(
        investigation TEXT PRIMARY KEY, revoked_at REAL NOT NULL, sent_at REAL);
CREATE TABLE agent_settings(
        id INTEGER PRIMARY KEY CHECK(id=1), eval_capture INTEGER NOT NULL DEFAULT 0, eval_capture_by TEXT,
        eval_capture_at REAL);
INSERT INTO "agent_settings" VALUES(1,0,NULL,NULL);
CREATE TABLE agent_turns(
        turn_id TEXT PRIMARY KEY, investigation TEXT NOT NULL, conversation TEXT NOT NULL, sender_link_id TEXT NOT NULL,
        audience TEXT NOT NULL, capabilities_hash TEXT NOT NULL, conversation_epoch INTEGER NOT NULL, state TEXT NOT NULL
        CHECK(state IN ('admitted','running','awaiting','finished','failed','revoked')), request_id TEXT UNIQUE,
        admitted_at REAL NOT NULL, finished_at REAL, reply_seq INTEGER NOT NULL DEFAULT 0,
        rounds INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0, user_command TEXT, question TEXT, late_card TEXT, declared_intent TEXT, wrap_up INTEGER NOT NULL DEFAULT 0);
CREATE TABLE agent_verification(
        resume_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, investigation TEXT NOT NULL,
        rounds INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0);
CREATE TABLE api_tokens(
                id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, scopes TEXT NOT NULL,
                created_by TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT,
                last_used_at TEXT, revoked_at TEXT, issuance_id TEXT, recovery_creator TEXT, UNIQUE(created_by,issuance_id));
CREATE TABLE assistant_actions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,at TEXT NOT NULL,account_id TEXT,channel TEXT NOT NULL,
                kind TEXT NOT NULL,result TEXT NOT NULL,message_text TEXT,revision INTEGER,call_id TEXT);
CREATE TABLE assistant_activity_settings(
                id INTEGER PRIMARY KEY CHECK(id=1),capture_text INTEGER NOT NULL CHECK(capture_text IN (0,1)));
CREATE TABLE bot_clock(
                id INTEGER PRIMARY KEY CHECK(id=1), latest INTEGER NOT NULL);
INSERT INTO "bot_clock" VALUES(1,0);
CREATE TABLE bot_exchange_counts(
                        account_id TEXT NOT NULL, installation_binding TEXT NOT NULL,
                        delivered INTEGER NOT NULL, tests_delivered INTEGER NOT NULL,
                        PRIMARY KEY(account_id,installation_binding));
CREATE TABLE bot_exchange_daily(installation_binding TEXT NOT NULL,
                day TEXT NOT NULL, delivered INTEGER NOT NULL, PRIMARY KEY(installation_binding,day));
CREATE TABLE bot_exchange_receipts(
                receipt TEXT PRIMARY KEY, account_id TEXT NOT NULL, link_id TEXT NOT NULL, channel TEXT NOT NULL,
                conversation TEXT NOT NULL, expires_at INTEGER NOT NULL, setup_test INTEGER NOT NULL, installation_binding TEXT NOT NULL DEFAULT '', generation INTEGER NOT NULL DEFAULT 0, admitted INTEGER NOT NULL DEFAULT 0, audience TEXT NOT NULL DEFAULT '', account_version INTEGER NOT NULL DEFAULT 0, privacy_notice INTEGER NOT NULL DEFAULT 0, feed_welcome INTEGER NOT NULL DEFAULT 0, memory_welcome INTEGER NOT NULL DEFAULT 0);
CREATE TABLE bot_install(
                id INTEGER PRIMARY KEY CHECK(id=1), install_id TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 0, telegram_token TEXT, telegram_username TEXT, license_key TEXT, first_connected_at INTEGER,
                api_version INTEGER, last_seen_at INTEGER, health TEXT);
INSERT INTO "bot_install" VALUES(1,'21fa61e1823ae90a0c17e782f4b27171',0,0,NULL,NULL,NULL,NULL,NULL,NULL,NULL);
CREATE TABLE bot_removal_erased(operation_id TEXT PRIMARY KEY);
CREATE TABLE bot_removal_fences(operation_id TEXT PRIMARY KEY);
CREATE TABLE bot_removal_notices(
        id TEXT PRIMARY KEY, title TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE bot_removal_purges(
        investigation TEXT PRIMARY KEY, acknowledged INTEGER NOT NULL DEFAULT 0);
CREATE TABLE bot_removal_scope(operation_id TEXT NOT NULL,investigation TEXT NOT NULL,PRIMARY KEY(operation_id,investigation));
CREATE TABLE bot_removal_settlements(operation_id TEXT NOT NULL,investigation TEXT NOT NULL,reason TEXT NOT NULL,PRIMARY KEY(operation_id,investigation));
CREATE TABLE bot_removal_turns(operation_id TEXT NOT NULL,turn_id TEXT NOT NULL,binding TEXT NOT NULL,PRIMARY KEY(operation_id,turn_id,binding));
CREATE TABLE call_ava_failures(caller TEXT NOT NULL,at REAL NOT NULL);
CREATE TABLE call_ava_grants(
                call_id TEXT PRIMARY KEY, caller TEXT NOT NULL, digest BLOB NOT NULL, expires REAL NOT NULL,
                version INTEGER NOT NULL);
CREATE TABLE call_ava_lockouts(
                id TEXT PRIMARY KEY, caller TEXT, started REAL NOT NULL, expires REAL, cleared REAL,
                reported INTEGER NOT NULL DEFAULT 0);
CREATE TABLE call_ava_settings(
                id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
                pin TEXT, allowlist TEXT NOT NULL DEFAULT '[]', engine TEXT NOT NULL DEFAULT 'null',
                extension TEXT, version INTEGER NOT NULL DEFAULT 1);
INSERT INTO "call_ava_settings" VALUES(1,1,NULL,'[]','null',NULL,1);
CREATE TABLE call_ava_tool_audit(
                id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, caller TEXT NOT NULL, tool TEXT NOT NULL,
                at REAL NOT NULL, outcome TEXT NOT NULL);
CREATE TABLE call_feed_disclosures(
        link_id TEXT PRIMARY KEY, scope TEXT NOT NULL
    );
CREATE TABLE call_feed_references(
        token TEXT PRIMARY KEY, link_id TEXT NOT NULL, scope TEXT NOT NULL,
        record_id TEXT NOT NULL, purpose TEXT NOT NULL, parent TEXT,
        transcript_offset INTEGER NOT NULL, expires INTEGER NOT NULL
    );
CREATE TABLE call_feed_reply_guards(
        receipt TEXT PRIMARY KEY, scope TEXT NOT NULL, mode TEXT NOT NULL, expires INTEGER NOT NULL
    );
CREATE TABLE chat_action_intents(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL,
        account_id TEXT NOT NULL, payload TEXT NOT NULL, scope TEXT NOT NULL, link_id TEXT NOT NULL, room TEXT NOT NULL,
        channel TEXT NOT NULL, generation INTEGER NOT NULL, binding TEXT NOT NULL,
        title TEXT NOT NULL, state TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
        created INTEGER NOT NULL, updated INTEGER NOT NULL, deadline INTEGER NOT NULL,
        next_check INTEGER NOT NULL DEFAULT 0, checks INTEGER NOT NULL DEFAULT 0,
        was_deferred INTEGER NOT NULL DEFAULT 0, home_pending INTEGER NOT NULL DEFAULT 0,
        notice TEXT, receipt TEXT, lease INTEGER);
CREATE TABLE chat_action_master(
        id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN(0,1)),
        version INTEGER NOT NULL);
INSERT INTO "chat_action_master" VALUES(1,1,1);
CREATE TABLE chat_action_master_notifications(
        event_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL, occurred REAL NOT NULL);
CREATE TABLE chat_action_switches(
        name TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN(0,1)), version INTEGER NOT NULL);
CREATE TABLE chat_action_usage(
        name TEXT NOT NULL, day INTEGER NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(name,day));
CREATE TABLE chat_apply_usage(day INTEGER PRIMARY KEY, count INTEGER NOT NULL);
CREATE TABLE chat_approval_results(
       item TEXT NOT NULL,action TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,
       revision INTEGER NOT NULL,account TEXT NOT NULL,channel TEXT NOT NULL,
       day INTEGER NOT NULL,PRIMARY KEY(item,action,version,digest));
CREATE TABLE chat_approval_settings(
        id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
        version INTEGER NOT NULL DEFAULT 1, first_revision INTEGER);
INSERT INTO "chat_approval_settings" VALUES(1,1,1,NULL);
CREATE TABLE chat_boot_orders(
        channel TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,
        timestamp_ns INTEGER NOT NULL,PRIMARY KEY(channel,generation,binding));
CREATE TABLE chat_call_approvals(
        job_id TEXT NOT NULL,version INTEGER NOT NULL,intent_id TEXT NOT NULL,created INTEGER NOT NULL,
        PRIMARY KEY(job_id,version));
CREATE TABLE chat_call_edits(
        scope TEXT PRIMARY KEY,job_id TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,
        binding TEXT NOT NULL,expires INTEGER NOT NULL,receipt TEXT,prompt_native TEXT,ready INTEGER NOT NULL DEFAULT 0);
CREATE TABLE chat_call_feed (
        link_id TEXT PRIMARY KEY,
        level TEXT NOT NULL DEFAULT 'every_call' CHECK(level IN ('every_call','missed_failed','digest_only')),
        started_at REAL NOT NULL,
        quiet_start TEXT,
        quiet_end TEXT,
        digest_at TEXT NOT NULL DEFAULT '18:00'
    , viewer_scope TEXT, welcomed INTEGER NOT NULL DEFAULT 0, last_turn_at INTEGER, announce_answered INTEGER NOT NULL DEFAULT 1, card_fields TEXT, separate_live_messages INTEGER NOT NULL DEFAULT 0);
CREATE TABLE chat_call_origins(
        job_id TEXT PRIMARY KEY,account_id TEXT NOT NULL,scope TEXT NOT NULL,room TEXT NOT NULL,
        link_id TEXT NOT NULL,channel TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,
        created INTEGER NOT NULL);
CREATE TABLE chat_call_page_reviews(
        id TEXT PRIMARY KEY,scope TEXT NOT NULL,link_id TEXT NOT NULL,job_id TEXT NOT NULL,
        version INTEGER NOT NULL,digest TEXT NOT NULL,refreshes INTEGER NOT NULL,boot_id TEXT NOT NULL,
        review_hash TEXT NOT NULL,quotes TEXT NOT NULL,total INTEGER NOT NULL,expires INTEGER NOT NULL,
        final_intent TEXT,confirmation_at INTEGER,UNIQUE(scope,job_id,version,digest,refreshes,boot_id));
CREATE TABLE chat_call_review_pages(
        review_id TEXT NOT NULL,number INTEGER NOT NULL,receipt TEXT,native TEXT,delivered INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(review_id,number));
CREATE TABLE chat_call_reviews(
        job_id TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,refreshes INTEGER NOT NULL,
        scope TEXT NOT NULL,intent_id TEXT NOT NULL,PRIMARY KEY(job_id,version,digest,refreshes,scope));
CREATE TABLE chat_card_origins(
        item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,generation INTEGER NOT NULL,
        binding TEXT NOT NULL,boot_id TEXT,PRIMARY KEY(item,scope));
CREATE TABLE chat_card_receipt_origins(
        receipt TEXT PRIMARY KEY,item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,
        generation INTEGER NOT NULL,binding TEXT NOT NULL,boot_id TEXT);
CREATE TABLE chat_channel_settings(
                channel TEXT PRIMARY KEY CHECK(channel IN ('slack','whatsapp')),
                enabled INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
                settings TEXT NOT NULL DEFAULT '{}', health TEXT, last_seen_at INTEGER,
                proactive INTEGER NOT NULL DEFAULT 0, template_verified INTEGER NOT NULL DEFAULT 0);
INSERT INTO "chat_channel_settings" VALUES('slack',0,0,'{}',NULL,NULL,0,0);
INSERT INTO "chat_channel_settings" VALUES('whatsapp',0,0,'{}',NULL,NULL,0,0);
CREATE TABLE chat_decision_cards(
        receipt TEXT PRIMARY KEY, scope TEXT NOT NULL, turn TEXT NOT NULL,
        action TEXT NOT NULL, item TEXT NOT NULL, version INTEGER NOT NULL,
        digest TEXT NOT NULL, expires INTEGER NOT NULL, native TEXT, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE chat_decision_turns(
        scope TEXT PRIMARY KEY, turn TEXT NOT NULL, expires INTEGER NOT NULL, link_id TEXT, threaded INTEGER NOT NULL DEFAULT 0);
CREATE TABLE chat_engine_backups(
        id INTEGER PRIMARY KEY CHECK(id=1), document TEXT NOT NULL, version INTEGER NOT NULL);
INSERT INTO "chat_engine_backups" VALUES(1,'{"default": null, "overrides": {}}',1);
CREATE TABLE chat_engine_health(
        engine TEXT PRIMARY KEY, proof TEXT NOT NULL, checked REAL NOT NULL,
        serviceable INTEGER NOT NULL CHECK(serviceable IN (0,1)));
CREATE TABLE chat_feed_attempts (
        link_id TEXT NOT NULL, channel TEXT NOT NULL, binding TEXT NOT NULL, at INTEGER NOT NULL,
        individual INTEGER NOT NULL);
CREATE TABLE chat_feed_batch_items(
        batch TEXT NOT NULL, position INTEGER NOT NULL, seq INTEGER NOT NULL, record_id TEXT NOT NULL,
        PRIMARY KEY(batch,position));
CREATE TABLE chat_feed_batches(
        batch TEXT PRIMARY KEY, link_id TEXT NOT NULL, base_cursor INTEGER NOT NULL,
        last_seq INTEGER NOT NULL, selection TEXT NOT NULL, scope TEXT NOT NULL, grouped INTEGER NOT NULL,
        receipt TEXT, uncertain INTEGER NOT NULL DEFAULT 0, visible INTEGER NOT NULL DEFAULT 0,
        created INTEGER NOT NULL, expires INTEGER NOT NULL, notice_receipt TEXT);
CREATE TABLE chat_feed_pages(
        handle TEXT PRIMARY KEY, batch TEXT NOT NULL, offset INTEGER NOT NULL, UNIQUE(batch,offset));
CREATE TABLE chat_groups(channel TEXT NOT NULL,group_id TEXT NOT NULL,
                audience TEXT NOT NULL,added_by TEXT NOT NULL, installation_binding TEXT NOT NULL DEFAULT '',PRIMARY KEY(channel,group_id));
CREATE TABLE chat_home_outbox(
        revision INTEGER PRIMARY KEY, channel TEXT NOT NULL, actor TEXT NOT NULL,
        action TEXT NOT NULL, occurred REAL NOT NULL, limit_reached INTEGER NOT NULL DEFAULT 0);
CREATE TABLE chat_installations(channel TEXT PRIMARY KEY,
                    identity TEXT NOT NULL, binding TEXT NOT NULL UNIQUE, generation INTEGER NOT NULL,
                    epoch INTEGER NOT NULL);
CREATE TABLE chat_link_codes(digest BLOB PRIMARY KEY,account_id TEXT NOT NULL,
                auth_version INTEGER NOT NULL,channel TEXT NOT NULL,expires REAL NOT NULL,consumed INTEGER NOT NULL DEFAULT 0, installation_binding TEXT NOT NULL DEFAULT '');
CREATE TABLE chat_links(id TEXT PRIMARY KEY,account_id TEXT NOT NULL,
                channel TEXT NOT NULL,external_id TEXT NOT NULL,linked_at REAL NOT NULL,last_used_at REAL, installation_binding TEXT NOT NULL DEFAULT '', last_customer_at INTEGER,
                UNIQUE(channel,external_id));
CREATE TABLE chat_memory_first_use(link_id TEXT PRIMARY KEY);
CREATE TABLE chat_memory_note_sequence(
        owner TEXT PRIMARY KEY, last_id INTEGER NOT NULL);
CREATE TABLE chat_memory_notes(
        owner TEXT NOT NULL, id INTEGER NOT NULL, text TEXT NOT NULL, PRIMARY KEY(owner,id), UNIQUE(owner,text));
CREATE TABLE chat_memory_participants(
        owner TEXT NOT NULL, epoch TEXT NOT NULL, PRIMARY KEY(owner,epoch));
CREATE TABLE chat_memory_pending(
        digest TEXT PRIMARY KEY, epoch TEXT NOT NULL, question TEXT, reply TEXT, refs TEXT);
CREATE TABLE chat_memory_rooms(
        epoch TEXT PRIMARY KEY, channel TEXT NOT NULL, binding TEXT NOT NULL, room TEXT NOT NULL,
        direct_owner TEXT NOT NULL, group_id TEXT NOT NULL, capability_scope TEXT NOT NULL, last_inbound REAL NOT NULL,
        UNIQUE(channel,binding,room,direct_owner,group_id,capability_scope));
CREATE TABLE chat_memory_turns(
        id INTEGER PRIMARY KEY, epoch TEXT NOT NULL, question TEXT NOT NULL, reply TEXT NOT NULL, refs TEXT NOT NULL, from_feed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE chat_operator_notice_cursor(
        link_id TEXT NOT NULL, kind TEXT NOT NULL, source_id TEXT,
        seq INTEGER NOT NULL DEFAULT 0, anchor TEXT, started REAL NOT NULL,
        muted INTEGER NOT NULL DEFAULT 0, previous_seq INTEGER NOT NULL DEFAULT 0, previous_anchor TEXT, PRIMARY KEY(link_id,kind));
CREATE TABLE chat_operator_notice_templates(link_id TEXT PRIMARY KEY,receipt TEXT NOT NULL,at INTEGER NOT NULL);
CREATE TABLE chat_privacy_notices(
       link_id TEXT NOT NULL REFERENCES chat_links(id) ON DELETE CASCADE,
       account_version INTEGER NOT NULL,generation INTEGER NOT NULL,PRIMARY KEY(link_id));
CREATE TABLE chat_request_usage(account_id TEXT NOT NULL,channel TEXT NOT NULL,at REAL NOT NULL);
CREATE TABLE chat_retired_boots(
        channel TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,boot_id TEXT NOT NULL,
        PRIMARY KEY(channel,generation,binding,boot_id));
CREATE TABLE chat_review_grants(
       item TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,link_id TEXT NOT NULL,
       account_version INTEGER NOT NULL,generation INTEGER NOT NULL,scope TEXT NOT NULL,
       expires INTEGER NOT NULL,PRIMARY KEY(item,version,digest,link_id,scope));
CREATE TABLE chat_subscriptions(
                handle TEXT PRIMARY KEY, owner TEXT NOT NULL, link_id TEXT NOT NULL,
                channel TEXT NOT NULL, binding TEXT NOT NULL, group_id TEXT,
                weekdays TEXT NOT NULL, local_time TEXT NOT NULL, created INTEGER NOT NULL,
                paused INTEGER NOT NULL DEFAULT 0, manual INTEGER,
                last_occurrence INTEGER NOT NULL DEFAULT 0, occurrence INTEGER,
                state TEXT NOT NULL DEFAULT 'scheduled', reason TEXT, receipt TEXT UNIQUE,
                lease_end INTEGER, updated INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 1, delivery_mode TEXT, notice_accepted INTEGER NOT NULL DEFAULT 0, receipt_generation INTEGER, event_spec TEXT NOT NULL DEFAULT '{}', window_start INTEGER, feed_batch TEXT);
CREATE TABLE chat_unlinked_counts(
                channel TEXT PRIMARY KEY CHECK(channel IN ('telegram','whatsapp','slack')),
                binding TEXT NOT NULL, day TEXT NOT NULL, requests INTEGER NOT NULL);
CREATE TABLE mcp_access(id INTEGER PRIMARY KEY CHECK(id=1),
                        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)));
CREATE TABLE optional_migrations(
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, direction TEXT NOT NULL
        CHECK(direction IN ('forward','back')), epoch INTEGER NOT NULL UNIQUE,
        source TEXT NOT NULL, destination TEXT NOT NULL, install_id TEXT NOT NULL,
        authoritative TEXT NOT NULL, manifest_sha256 TEXT, intent_json TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('started','publishing','completed','failed')),
        started_at REAL NOT NULL, completed_at REAL, displaced_path TEXT, removal_phase TEXT, erase_receipt_json TEXT);
CREATE TABLE pipeline_edits(name TEXT PRIMARY KEY, updated_at TEXT NOT NULL);
CREATE TABLE recovery_session_baselines(username TEXT PRIMARY KEY,fingerprint TEXT NOT NULL);
CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
INSERT INTO "schema_migrations" VALUES(1,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(2,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(3,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(4,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(5,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(6,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(7,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(8,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(9,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(10,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(11,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(12,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(13,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(14,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(15,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(16,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(17,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(18,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(19,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(20,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(21,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(22,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(23,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(24,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(25,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(26,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(27,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(28,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(29,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(30,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(31,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(32,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(33,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(34,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(35,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(36,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(37,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(38,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(39,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(40,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(41,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(42,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(43,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(44,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(45,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(46,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(47,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(48,'2026-01-01T00:00:00+00:00');
INSERT INTO "schema_migrations" VALUES(49,'2026-01-01T00:00:00+00:00');
CREATE TABLE token_read_outcomes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, token_id TEXT NOT NULL,
        tool TEXT NOT NULL, outcome TEXT NOT NULL, duration_ms INTEGER NOT NULL);
CREATE TABLE token_read_windows(
        bucket INTEGER NOT NULL, who TEXT NOT NULL, used INTEGER NOT NULL,
        PRIMARY KEY(bucket,who));
CREATE TABLE ui_preferences(account_id TEXT PRIMARY KEY,
        prefs TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TRIGGER account_insert_version AFTER INSERT ON accounts BEGIN
                UPDATE accounts SET edit_version=lower(hex(randomblob(16))) WHERE id=NEW.id; END;
CREATE TRIGGER account_update_version AFTER UPDATE OF
                role,extra_capabilities,disabled,password_hash,session_generation ON accounts BEGIN
                UPDATE accounts SET edit_version=lower(hex(randomblob(16))) WHERE id=NEW.id; END;
CREATE INDEX token_read_time ON token_read_outcomes(ts);
CREATE INDEX chat_codes_by_owner ON chat_link_codes(account_id);
CREATE TRIGGER chat_delete_account AFTER DELETE ON accounts BEGIN
                DELETE FROM chat_links WHERE account_id=OLD.id;
                DELETE FROM chat_link_codes WHERE account_id=OLD.id;
                END;
CREATE VIEW active_chat_installations AS
                SELECT i.* FROM chat_installations i JOIN bot_install b ON i.channel='telegram' AND b.id=1
                WHERE b.enabled=1 AND b.generation=i.generation
                UNION ALL
                SELECT i.* FROM chat_installations i JOIN chat_channel_settings c ON i.channel=c.channel
                WHERE c.enabled=1 AND c.generation=i.generation;
CREATE INDEX chat_subscription_channel ON chat_subscriptions(channel,binding);
CREATE INDEX chat_decision_scope ON chat_decision_cards(scope,native);
CREATE TRIGGER chat_review_account_change AFTER UPDATE OF
        role, extra_capabilities, disabled, token_version ON accounts
        WHEN OLD.role IS NOT NEW.role OR OLD.extra_capabilities IS NOT NEW.extra_capabilities
        OR OLD.disabled IS NOT NEW.disabled OR OLD.token_version IS NOT NEW.token_version BEGIN
        DELETE FROM chat_review_grants WHERE link_id IN (SELECT id FROM chat_links WHERE account_id=OLD.id);
        END;
CREATE TRIGGER chat_review_unlink AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_review_grants WHERE link_id=OLD.id;
        END;
CREATE TRIGGER chat_review_relink AFTER UPDATE OF
        account_id,channel,external_id,installation_binding ON chat_links
        WHEN OLD.account_id IS NOT NEW.account_id OR OLD.channel IS NOT NEW.channel
        OR OLD.external_id IS NOT NEW.external_id OR OLD.installation_binding IS NOT NEW.installation_binding BEGIN
        DELETE FROM chat_review_grants WHERE link_id=OLD.id;
        END;
CREATE TRIGGER chat_call_feed_remove_link AFTER DELETE ON chat_links
        BEGIN DELETE FROM chat_call_feed WHERE link_id=OLD.id; END;
CREATE TRIGGER chat_call_feed_remove_digest AFTER DELETE ON chat_links
        BEGIN
            DELETE FROM chat_subscriptions WHERE link_id=OLD.id AND json_extract(event_spec,'$.kind')='operator_digest';
        END;
CREATE TRIGGER chat_call_feed_remove_slot AFTER DELETE ON chat_links
        BEGIN
            DELETE FROM chat_subscriptions WHERE handle=OLD.id AND json_extract(event_spec,'$.kind')='operator_feed';
        END;
CREATE INDEX chat_feed_attempt_expiry ON chat_feed_attempts(at);
CREATE INDEX chat_feed_attempt_recipient ON chat_feed_attempts(link_id, at);
CREATE INDEX chat_feed_attempt_channel ON chat_feed_attempts(channel, binding, at);
CREATE INDEX chat_feed_batches_receipt ON chat_feed_batches(receipt);
CREATE INDEX chat_feed_batches_slot ON chat_feed_batches(link_id,base_cursor);
CREATE INDEX chat_feed_batches_expiry ON chat_feed_batches(expires);
CREATE TRIGGER chat_feed_batch_delete AFTER DELETE ON chat_feed_batches BEGIN
        DELETE FROM chat_feed_batch_items WHERE batch=OLD.batch;
        DELETE FROM chat_feed_pages WHERE batch=OLD.batch;
    END;
CREATE TRIGGER chat_feed_link_delete AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_feed_batches WHERE link_id=OLD.id;
    END;
CREATE INDEX call_feed_refs_link_expiry
        ON call_feed_references(link_id,expires);
CREATE TRIGGER call_feed_action_unlink
        AFTER DELETE ON chat_links BEGIN
          DELETE FROM call_feed_references WHERE link_id=OLD.id;
          DELETE FROM call_feed_disclosures WHERE link_id=OLD.id;
        END;
CREATE INDEX chat_feed_notice_receipt ON chat_feed_batches(notice_receipt);
CREATE TRIGGER chat_memory_remove_notice AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_memory_first_use WHERE link_id=OLD.id; END;
CREATE INDEX chat_memory_idle ON chat_memory_rooms(last_inbound);
CREATE INDEX chat_memory_order ON chat_memory_turns(epoch,id);
CREATE INDEX chat_memory_pending_room ON chat_memory_pending(epoch);
CREATE TRIGGER chat_memory_receipt_done AFTER DELETE ON bot_exchange_receipts
        BEGIN DELETE FROM chat_memory_pending WHERE digest=OLD.receipt; END;
CREATE TRIGGER chat_memory_retire AFTER DELETE ON chat_memory_rooms BEGIN
        UPDATE chat_memory_pending SET question=NULL,reply=NULL,refs=NULL WHERE epoch=OLD.epoch;
        DELETE FROM chat_memory_participants WHERE epoch=OLD.epoch;
        DELETE FROM chat_memory_turns WHERE epoch=OLD.epoch; END;
CREATE TRIGGER chat_memory_relink AFTER INSERT ON chat_links BEGIN
            DELETE FROM chat_memory_rooms WHERE direct_owner=NEW.account_id OR (channel,binding,group_id) IN
                (SELECT r.channel,r.binding,r.group_id FROM chat_memory_rooms r
                 JOIN chat_memory_participants p ON p.epoch=r.epoch WHERE p.owner=NEW.account_id AND r.group_id!='');
             END;
CREATE TRIGGER chat_memory_unlink AFTER DELETE ON chat_links BEGIN
            DELETE FROM chat_memory_rooms WHERE direct_owner=OLD.account_id OR (channel,binding,group_id) IN
                (SELECT r.channel,r.binding,r.group_id FROM chat_memory_rooms r
                 JOIN chat_memory_participants p ON p.epoch=r.epoch WHERE p.owner=OLD.account_id AND r.group_id!='');
            DELETE FROM chat_memory_notes WHERE owner=OLD.account_id
         AND NOT EXISTS (SELECT 1 FROM chat_links WHERE account_id=OLD.account_id); END;
CREATE TRIGGER chat_memory_account_delete AFTER DELETE ON accounts BEGIN
            DELETE FROM chat_memory_rooms WHERE direct_owner=OLD.id OR (channel,binding,group_id) IN
                (SELECT r.channel,r.binding,r.group_id FROM chat_memory_rooms r
                 JOIN chat_memory_participants p ON p.epoch=r.epoch WHERE p.owner=OLD.id AND r.group_id!='');
            DELETE FROM chat_memory_notes WHERE owner=OLD.id; DELETE FROM chat_memory_note_sequence WHERE owner=OLD.id; END;
CREATE TRIGGER chat_memory_access AFTER UPDATE OF role,extra_capabilities,disabled,password_hash,session_generation ON accounts
          WHEN OLD.role != NEW.role OR OLD.extra_capabilities != NEW.extra_capabilities OR OLD.disabled != NEW.disabled
          OR OLD.password_hash != NEW.password_hash OR OLD.session_generation != NEW.session_generation BEGIN
            DELETE FROM chat_memory_rooms WHERE direct_owner=OLD.id OR (channel,binding,group_id) IN
                (SELECT r.channel,r.binding,r.group_id FROM chat_memory_rooms r
                 JOIN chat_memory_participants p ON p.epoch=r.epoch WHERE p.owner=OLD.id AND r.group_id!='');
             END;
CREATE TRIGGER chat_memory_group_remove AFTER DELETE ON chat_groups BEGIN
            DELETE FROM chat_memory_rooms WHERE channel=OLD.channel AND binding=OLD.installation_binding
            AND group_id=OLD.group_id; END;
CREATE TRIGGER chat_memory_group_change AFTER UPDATE OF audience,installation_binding ON chat_groups
                            WHEN OLD.audience!=NEW.audience OR OLD.installation_binding!=NEW.installation_binding BEGIN
            DELETE FROM chat_memory_rooms WHERE channel=OLD.channel AND binding=OLD.installation_binding
            AND group_id=OLD.group_id; END;
CREATE INDEX chat_memory_origin_order ON chat_memory_turns(epoch,from_feed,id);
CREATE INDEX chat_action_due ON chat_action_intents(state,next_check);
CREATE INDEX chat_action_links ON chat_action_intents(link_id,created);
CREATE INDEX chat_action_notices ON chat_action_intents(channel,binding,notice);
CREATE UNIQUE INDEX chat_action_receipts ON chat_action_intents(receipt);
CREATE INDEX chat_call_page_receipt ON chat_call_review_pages(receipt);
CREATE TRIGGER chat_call_page_delete AFTER DELETE ON chat_call_page_reviews BEGIN
        DELETE FROM chat_call_review_pages WHERE review_id=OLD.id; END;
CREATE TRIGGER chat_call_page_unlink AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_call_page_reviews WHERE link_id=OLD.id; END;
CREATE INDEX chat_operator_notice_slots ON chat_subscriptions(link_id) WHERE json_extract(event_spec,'$.kind')='operator_notice';
CREATE TRIGGER chat_operator_notice_remove_link
        AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_operator_notice_cursor WHERE link_id=OLD.id;
        DELETE FROM chat_operator_notice_templates WHERE link_id=OLD.id;
        DELETE FROM chat_subscriptions WHERE link_id=OLD.id
          AND json_extract(event_spec,'$.kind')='operator_notice'; END;
CREATE TRIGGER ui_preferences_delete_account AFTER DELETE ON accounts BEGIN
        DELETE FROM ui_preferences WHERE account_id=OLD.id; END;
CREATE INDEX agent_investigations_conversation ON agent_investigations(conversation,state);
CREATE INDEX agent_turns_conversation ON agent_turns(conversation,state);
CREATE TRIGGER agent_audit_no_update BEFORE UPDATE ON agent_audit
        BEGIN SELECT RAISE(ABORT, 'agent_audit is append-only'); END;
CREATE TRIGGER agent_audit_no_delete BEFORE DELETE ON agent_audit
        WHEN NOT EXISTS (SELECT 1 FROM agent_audit_retention WHERE month=substr(OLD.at,1,7))
        BEGIN SELECT RAISE(ABORT, 'agent_audit is append-only'); END;
CREATE INDEX agent_eval_capture_expiry ON agent_eval_capture(expires_at);
CREATE INDEX agent_replies_due ON agent_replies(delivery,lease);
CREATE INDEX agent_queue_conversation ON agent_queue(conversation,id);
CREATE TRIGGER agent_room_retire AFTER DELETE ON chat_memory_rooms BEGIN
        INSERT OR IGNORE INTO agent_revocations(investigation, revoked_at)
            SELECT id, CAST(strftime('%s','now') AS REAL) FROM agent_investigations WHERE conversation=OLD.epoch AND state!='revoked';
        UPDATE agent_turns SET state='revoked', finished_at=coalesce(finished_at, CAST(strftime('%s','now') AS REAL)), question=NULL, late_card=NULL
            WHERE conversation=OLD.epoch AND state IN ('admitted','running','awaiting');
        UPDATE agent_investigations SET state='revoked', conversation_epoch=conversation_epoch+1,
            closed_at=coalesce(closed_at, CAST(strftime('%s','now') AS REAL)) WHERE conversation=OLD.epoch AND state!='revoked';
        DELETE FROM agent_queue WHERE conversation=OLD.epoch; END;
CREATE TRIGGER agent_action_outcome AFTER UPDATE OF state ON chat_action_intents
        WHEN OLD.state != NEW.state AND NEW.state IN ('done','refused','expired','unknown','deferred')
         AND EXISTS (SELECT 1 FROM agent_action_refs WHERE ref_id=NEW.id AND kind='action') BEGIN
        INSERT OR IGNORE INTO agent_resumes(resume_id, turn_id, kind, ref_id, outcome, outcome_seq)
            SELECT lower(hex(randomblob(16))), r.turn_id, 'action', NEW.id,
                   CASE NEW.state WHEN 'done' THEN 'executed' WHEN 'refused' THEN 'denied'
                        WHEN 'expired' THEN 'expired' WHEN 'deferred' THEN 'deferred' ELSE 'failed' END,
                   (SELECT count(*) + 1 FROM agent_resumes WHERE kind='action' AND ref_id=NEW.id)
            FROM agent_action_refs r WHERE r.ref_id=NEW.id; END;
CREATE TRIGGER agent_action_lapsed AFTER DELETE ON chat_action_intents
        WHEN OLD.state='draft' AND EXISTS (SELECT 1 FROM agent_action_refs WHERE ref_id=OLD.id AND kind='action') BEGIN
        INSERT OR IGNORE INTO agent_resumes(resume_id, turn_id, kind, ref_id, outcome, outcome_seq)
            SELECT lower(hex(randomblob(16))), r.turn_id, 'action', OLD.id, 'expired',
                   (SELECT count(*) + 1 FROM agent_resumes WHERE kind='action' AND ref_id=OLD.id)
            FROM agent_action_refs r WHERE r.ref_id=OLD.id; END;
CREATE UNIQUE INDEX optional_migrations_one_open
        ON optional_migrations((1)) WHERE state IN ('started','publishing');
CREATE TRIGGER optional_migrations_identity_immutable
        BEFORE UPDATE ON optional_migrations WHEN OLD.id IS NOT NEW.id OR OLD.kind IS NOT NEW.kind
        OR OLD.direction IS NOT NEW.direction OR OLD.epoch IS NOT NEW.epoch OR OLD.source IS NOT NEW.source
        OR OLD.destination IS NOT NEW.destination OR OLD.install_id IS NOT NEW.install_id
        BEGIN SELECT RAISE(ABORT,'optional operation identity is immutable'); END;
CREATE TRIGGER optional_migrations_hash_immutable
        BEFORE UPDATE ON optional_migrations WHEN
        (OLD.manifest_sha256 IS NOT NULL AND OLD.manifest_sha256 IS NOT NEW.manifest_sha256)
        OR (NEW.kind='initialize' AND NEW.manifest_sha256 IS NOT NULL)
        BEGIN SELECT RAISE(ABORT,'optional manifest binding is immutable'); END;
CREATE INDEX chat_card_receipt_origins_proof ON chat_card_receipt_origins(item,scope,channel,generation,binding,boot_id);
CREATE INDEX chat_card_origins_boot ON chat_card_origins(channel,generation,binding,boot_id);
DELETE FROM "sqlite_sequence";
COMMIT;
PRAGMA user_version=49;
