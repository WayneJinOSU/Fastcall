-- Fast-Call current schema for a new MySQL database.
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `organization` (
  `id` varchar(40) NOT NULL,
  `code` varchar(128) NOT NULL,
  `name` varchar(255) NOT NULL,
  `status` varchar(16) NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_organization_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `tenant` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `code` varchar(128) NOT NULL,
  `name` varchar(255) NOT NULL,
  `status` varchar(16) NOT NULL,
  `billing_enabled_at` datetime(6) DEFAULT NULL,
  `billing_policy_version` bigint NOT NULL DEFAULT 0,
  `billing_currency` varchar(3) DEFAULT NULL,
  `billing_timezone` varchar(64) DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_tenant_org_code` (`organization_id`,`code`),
  KEY `ix_tenant_org_status` (`organization_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `organization_membership` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `user_id` varchar(40) NOT NULL,
  `role` varchar(16) NOT NULL,
  `status` varchar(16) NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_org_membership_user` (`organization_id`,`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `tenant_membership` (
  `id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `user_id` varchar(40) NOT NULL,
  `role` varchar(16) NOT NULL,
  `status` varchar(16) NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `active_user_id` varchar(40) GENERATED ALWAYS AS (case when `status` = 'active' then `user_id` else NULL end) STORED,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_tenant_membership_user` (`tenant_id`,`user_id`),
  UNIQUE KEY `uq_tenant_membership_active_user` (`active_user_id`),
  KEY `ix_tenant_membership_user` (`user_id`,`status`,`tenant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `api_credential` (
  `id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `kind` varchar(32) NOT NULL,
  `name` varchar(255) NOT NULL,
  `token_hash` varchar(64) NOT NULL,
  `lookup_prefix` varchar(32) NOT NULL,
  `status` varchar(16) NOT NULL,
  `created_at` datetime NOT NULL,
  `expires_at` datetime DEFAULT NULL,
  `last_used_at` datetime DEFAULT NULL,
  `created_by` varchar(128) NOT NULL,
  `token_ciphertext` blob DEFAULT NULL,
  `token_key_version` varchar(64) DEFAULT NULL,
  `token_suffix` varchar(8) DEFAULT NULL,
  `active_main_tenant_id` varchar(40) GENERATED ALWAYS AS (case when `kind` = 'tenant' and `status` = 'active' then `tenant_id` else NULL end) STORED,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_api_credential_hash` (`token_hash`),
  UNIQUE KEY `uq_api_credential_active_main` (`active_main_tenant_id`),
  KEY `ix_api_credential_tenant` (`tenant_id`,`kind`,`status`),
  KEY `ix_api_credential_lookup` (`lookup_prefix`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `webhook_credential` (
  `tenant_id` varchar(40) NOT NULL,
  `secret_ciphertext` blob NOT NULL,
  `key_version` varchar(64) NOT NULL,
  `secret_set_at` datetime NOT NULL,
  PRIMARY KEY (`tenant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `webhook_endpoint` (
  `id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `url` varchar(2048) NOT NULL,
  `status` varchar(16) NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_webhook_endpoint_tenant` (`tenant_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `webhook_test_rate` (
  `tenant_id` varchar(40) NOT NULL,
  `window_started_at` datetime NOT NULL,
  `window_count` int NOT NULL,
  `last_test_at` datetime NOT NULL,
  PRIMARY KEY (`tenant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `robot_app` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL DEFAULT 'org_default',
  `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default',
  `app_code` varchar(128) NOT NULL,
  `name` varchar(255) NOT NULL,
  `enabled` tinyint(1) NOT NULL,
  `draft_json` json NOT NULL,
  `draft_revision` bigint NOT NULL,
  `max_concurrent_calls` int DEFAULT NULL,
  `calls_per_minute` int DEFAULT NULL,
  `next_dial_at` datetime(6) DEFAULT NULL,
  `quota_version` bigint NOT NULL DEFAULT 1,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_robot_app_tenant_code` (`tenant_id`,`app_code`),
  CONSTRAINT `ck_robot_app_quota` CHECK (
    (`max_concurrent_calls` IS NULL AND `calls_per_minute` IS NULL)
    OR (
      `max_concurrent_calls` IS NOT NULL AND `calls_per_minute` IS NOT NULL
      AND `max_concurrent_calls` BETWEEN 1 AND 10000
      AND `calls_per_minute` BETWEEN 1 AND 10000
    )
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `robot_app_version` (
  `id` varchar(40) NOT NULL,
  `app_id` varchar(40) NOT NULL,
  `version_no` bigint NOT NULL,
  `source_draft_revision` bigint NOT NULL,
  `content_json` json NOT NULL,
  `config_hash` varchar(71) NOT NULL,
  `schema_version` varchar(32) NOT NULL,
  `runtime_engine` varchar(32) NOT NULL,
  `runtime_adapter` varchar(64) NOT NULL,
  `runtime_catalog_version` varchar(32) NOT NULL,
  `validation_report_json` json NOT NULL,
  `validated_at` datetime NOT NULL,
  `created_by` varchar(128) NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_robot_version_no` (`app_id`,`version_no`),
  UNIQUE KEY `uq_robot_version_hash` (`app_id`,`config_hash`),
  KEY `ix_robot_version_draft` (`app_id`,`source_draft_revision`),
  KEY `ix_robot_version_config_hash` (`config_hash`),
  CONSTRAINT `robot_app_version_ibfk_1` FOREIGN KEY (`app_id`) REFERENCES `robot_app` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `robot_release` (
  `id` varchar(40) NOT NULL,
  `app_id` varchar(40) NOT NULL,
  `robot_app_version_id` varchar(40) NOT NULL,
  `updated_by` varchar(128) NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `app_id` (`app_id`),
  KEY `robot_app_version_id` (`robot_app_version_id`),
  CONSTRAINT `robot_release_ibfk_1` FOREIGN KEY (`app_id`) REFERENCES `robot_app` (`id`),
  CONSTRAINT `robot_release_ibfk_2` FOREIGN KEY (`robot_app_version_id`) REFERENCES `robot_app_version` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `robot_config_audit_log` (
  `id` varchar(40) NOT NULL,
  `actor` varchar(128) NOT NULL,
  `action` varchar(64) NOT NULL,
  `object_type` varchar(64) NOT NULL,
  `object_id` varchar(40) NOT NULL,
  `app_version_id` varchar(40) DEFAULT NULL,
  `config_hash` varchar(71) DEFAULT NULL,
  `detail_json` json NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `outbound_task` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL DEFAULT 'org_default',
  `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default',
  `customer_task_id` varchar(128) NOT NULL,
  `name` varchar(255) NOT NULL,
  `robot_app_id` varchar(40) DEFAULT NULL,
  `robot_version_id` varchar(40) DEFAULT NULL,
  `config_hash` varchar(71) DEFAULT NULL,
  `status` varchar(32) NOT NULL,
  `health_status` varchar(32) NOT NULL,
  `timezone` varchar(64) NOT NULL,
  `default_country_code` varchar(8) NOT NULL,
  `scheduled_start_at` datetime DEFAULT NULL,
  `scheduled_end_at` datetime DEFAULT NULL,
  `calling_windows_json` json NOT NULL,
  `excluded_dates_json` json NOT NULL,
  `max_concurrent_calls` int DEFAULT NULL,
  `calls_per_minute` int DEFAULT NULL,
  `quota_mode` varchar(16) NOT NULL DEFAULT 'task',
  `next_dial_at` datetime DEFAULT NULL,
  `last_dispatched_at` datetime DEFAULT NULL,
  `retry_policy_json` json NOT NULL,
  `state_version` bigint NOT NULL,
  `result_revision` bigint NOT NULL,
  `last_error_code` varchar(64) DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `started_at` datetime DEFAULT NULL,
  `completed_at` datetime DEFAULT NULL,
  `created_by` varchar(128) NOT NULL,
  `origin` varchar(32) NOT NULL DEFAULT 'outbound',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_task_tenant_customer_id` (`tenant_id`,`customer_task_id`),
  KEY `ix_task_tenant_status` (`tenant_id`,`status`,`created_at`),
  KEY `robot_app_id` (`robot_app_id`),
  KEY `robot_version_id` (`robot_version_id`),
  CONSTRAINT `ck_outbound_task_quota` CHECK (
    (`quota_mode` = 'task' AND `max_concurrent_calls` IS NOT NULL
      AND `calls_per_minute` IS NOT NULL AND `max_concurrent_calls` BETWEEN 1 AND 10000
      AND `calls_per_minute` BETWEEN 1 AND 10000)
    OR (`quota_mode` = 'app' AND `max_concurrent_calls` IS NULL AND `calls_per_minute` IS NULL)
  ),
  CONSTRAINT `outbound_task_ibfk_1` FOREIGN KEY (`robot_app_id`) REFERENCES `robot_app` (`id`),
  CONSTRAINT `outbound_task_ibfk_2` FOREIGN KEY (`robot_version_id`) REFERENCES `robot_app_version` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `task_contact` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL DEFAULT 'org_default',
  `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default',
  `task_id` varchar(40) NOT NULL,
  `customer_contact_id` varchar(128) NOT NULL,
  `import_seq` bigint NOT NULL,
  `phone_ciphertext` blob NOT NULL,
  `phone_last4` varchar(4) NOT NULL,
  `phone_hmac` varchar(64) NOT NULL,
  `hmac_key_version` varchar(64) NOT NULL,
  `variables_ciphertext` blob NOT NULL,
  `encryption_key_version` varchar(64) NOT NULL,
  `status` varchar(32) NOT NULL,
  `retry_count` int NOT NULL,
  `active_call_id` varchar(40) DEFAULT NULL,
  `pending_failover_from_call_id` varchar(40) DEFAULT NULL,
  `next_call_at` datetime DEFAULT NULL,
  `final_result_code` varchar(64) DEFAULT NULL,
  `last_error_code` varchar(64) DEFAULT NULL,
  `result_revision` bigint NOT NULL,
  `state_version` bigint NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `finished_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_contact_customer_id` (`task_id`,`customer_contact_id`),
  UNIQUE KEY `uq_contact_phone_hmac` (`task_id`,`phone_hmac`),
  UNIQUE KEY `uq_contact_import_seq` (`task_id`,`import_seq`),
  KEY `ix_contact_task_dial` (`task_id`,`status`,`next_call_at`,`import_seq`,`id`),
  KEY `ix_contact_status_dial` (`status`,`next_call_at`),
  KEY `ix_contact_task_active_call` (`task_id`,`active_call_id`),
  CONSTRAINT `task_contact_ibfk_1` FOREIGN KEY (`task_id`) REFERENCES `outbound_task` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `adapter_cell` (
  `id` varchar(64) NOT NULL,
  `dispatch_url` varchar(255) NOT NULL,
  `admin_status` varchar(16) NOT NULL DEFAULT 'enabled',
  `max_concurrent_calls` int NOT NULL,
  `adapter_boot_id` varchar(40) DEFAULT NULL,
  `registration_epoch` bigint NOT NULL DEFAULT 0,
  `freeswitch_instance_id` varchar(64) DEFAULT NULL,
  `previous_freeswitch_instance_id` varchar(64) DEFAULT NULL,
  `lifecycle_drain_epoch` bigint DEFAULT NULL,
  `lifecycle_drain_boot_id` varchar(40) DEFAULT NULL,
  `last_heartbeat_at` datetime(6) DEFAULT NULL,
  `created_at` datetime(6) NOT NULL,
  `updated_at` datetime(6) NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `outbound_call` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL DEFAULT 'org_default',
  `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default',
  `task_id` varchar(40) NOT NULL,
  `contact_id` varchar(40) NOT NULL,
  `trunk_id` varchar(40) DEFAULT NULL,
  `failover_from_call_id` varchar(40) DEFAULT NULL,
  `route_attempt_no` int NOT NULL DEFAULT 1,
  `failover_reason` varchar(64) DEFAULT NULL,
  `call_no` int NOT NULL,
  `status` varchar(32) NOT NULL,
  `result_code` varchar(64) DEFAULT NULL,
  `retryable` tinyint(1) DEFAULT NULL,
  `robot_version_id` varchar(40) NOT NULL,
  `config_hash` varchar(71) NOT NULL,
  `cell_id` varchar(64) DEFAULT NULL,
  `freeswitch_instance_id` varchar(64) DEFAULT NULL,
  `adapter_boot_id` varchar(40) DEFAULT NULL,
  `adapter_owner_epoch` bigint NOT NULL DEFAULT 0,
  `adapter_owner_lease_until` datetime(6) DEFAULT NULL,
  `originate_deadline_at` datetime(6) DEFAULT NULL,
  `reserved_until` datetime DEFAULT NULL,
  `origination_uuid` varchar(40) NOT NULL,
  `freeswitch_uuid` varchar(40) DEFAULT NULL,
  `claim_generation` int NOT NULL,
  `session_state` varchar(32) NOT NULL,
  `session_ready_at` datetime DEFAULT NULL,
  `dial_phase` varchar(32) NOT NULL,
  `dial_requested_at` datetime DEFAULT NULL,
  `dial_acknowledged_at` datetime DEFAULT NULL,
  `check_deadline_at` datetime DEFAULT NULL,
  `answered_by_human` tinyint(1) DEFAULT NULL,
  `raw_hangup_cause` varchar(64) DEFAULT NULL,
  `raw_sip_status` varchar(3) DEFAULT NULL,
  `hangup_source` varchar(64) DEFAULT NULL,
  `failure_code` varchar(64) DEFAULT NULL,
  `failure_message` varchar(1024) DEFAULT NULL,
  `termination_reason` varchar(64) DEFAULT NULL,
  `reviewed_by` varchar(128) DEFAULT NULL,
  `reviewed_at` datetime DEFAULT NULL,
  `review_evidence_ref` varchar(255) DEFAULT NULL,
  `review_note` text,
  `state_version` bigint NOT NULL,
  `created_at` datetime NOT NULL,
  `dialing_at` datetime DEFAULT NULL,
  `ringing_at` datetime DEFAULT NULL,
  `answered_at` datetime DEFAULT NULL,
  `conversation_started_at` datetime DEFAULT NULL,
  `ended_at` datetime DEFAULT NULL,
  `duration_sec` int DEFAULT NULL,
  `communication_started_at` datetime(6) DEFAULT NULL,
  `communication_ended_at` datetime(6) DEFAULT NULL,
  `communication_channel_uuid` varchar(64) DEFAULT NULL,
  `line_attempt_at` datetime(6) DEFAULT NULL,
  `unanswered_confirmed_at` datetime(6) DEFAULT NULL,
  `communication_fact_status` varchar(16) DEFAULT NULL,
  `communication_fact_version` bigint NOT NULL DEFAULT 0,
  `mock_browser_uuid` varchar(40) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_call_contact_no` (`contact_id`,`call_no`),
  UNIQUE KEY `uq_call_origination_uuid` (`origination_uuid`),
  UNIQUE KEY `uq_call_freeswitch_uuid` (`freeswitch_uuid`),
  UNIQUE KEY `uq_call_failover_parent` (`failover_from_call_id`),
  CONSTRAINT `ck_call_route_attempt` CHECK ((`route_attempt_no` IN (1,2))),
  KEY `robot_version_id` (`robot_version_id`),
  KEY `ix_call_status` (`status`),
  KEY `ix_call_task_status` (`task_id`,`status`),
  KEY `ix_call_contact_no` (`contact_id`,`call_no`),
  KEY `ix_call_tenant_trunk_status` (`tenant_id`,`trunk_id`,`status`,`created_at`),
  KEY `ix_call_trunk_status` (`trunk_id`,`status`,`created_at`),
  KEY `ix_call_tenant_status` (`tenant_id`,`status`,`created_at`),
  KEY `ix_call_tenant_created_id` (`tenant_id`,`created_at`,`id`),
  KEY `ix_call_owner_renew` (`adapter_boot_id`,`adapter_owner_epoch`,`adapter_owner_lease_until`),
  KEY `ix_call_owner_expiry` (`adapter_owner_lease_until`,`status`,`id`),
  KEY `ix_call_cell_status` (`cell_id`,`status`,`id`),
  KEY `ix_call_communication_fact` (`communication_fact_status`,`answered_at`,`id`),
  CONSTRAINT `outbound_call_ibfk_1` FOREIGN KEY (`task_id`) REFERENCES `outbound_task` (`id`),
  CONSTRAINT `outbound_call_ibfk_2` FOREIGN KEY (`contact_id`) REFERENCES `task_contact` (`id`),
  CONSTRAINT `outbound_call_ibfk_3` FOREIGN KEY (`robot_version_id`) REFERENCES `robot_app_version` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `call_event` (
  `id` varchar(40) NOT NULL,
  `source` varchar(32) NOT NULL,
  `event_id` varchar(255) NOT NULL,
  `event_type` varchar(64) NOT NULL,
  `task_id` varchar(40) NOT NULL,
  `contact_id` varchar(40) NOT NULL,
  `call_id` varchar(40) NOT NULL,
  `occurred_at` datetime NOT NULL,
  `received_at` datetime NOT NULL,
  `payload_json` json NOT NULL,
  `payload_hash` varchar(64) NOT NULL,
  `process_status` varchar(32) NOT NULL,
  `process_owner` varchar(64) DEFAULT NULL,
  `process_lease_until` datetime DEFAULT NULL,
  `process_attempts` int NOT NULL,
  `next_process_at` datetime DEFAULT NULL,
  `processed_at` datetime DEFAULT NULL,
  `last_error` varchar(1024) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_call_event_source_id` (`source`,`event_id`),
  KEY `task_id` (`task_id`),
  KEY `contact_id` (`contact_id`),
  KEY `ix_call_event_process` (`process_status`,`next_process_at`),
  KEY `ix_call_event_call` (`call_id`,`event_type`),
  KEY `ix_call_event_lease` (`process_owner`,`process_lease_until`),
  CONSTRAINT `call_event_ibfk_1` FOREIGN KEY (`task_id`) REFERENCES `outbound_task` (`id`),
  CONSTRAINT `call_event_ibfk_2` FOREIGN KEY (`contact_id`) REFERENCES `task_contact` (`id`),
  CONSTRAINT `call_event_ibfk_3` FOREIGN KEY (`call_id`) REFERENCES `outbound_call` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `call_blacklist` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL DEFAULT 'org_default',
  `tenant_id` varchar(40) DEFAULT NULL,
  `phone_ciphertext` blob NOT NULL,
  `encryption_key_version` varchar(64) NOT NULL,
  `phone_hmac` varchar(64) NOT NULL,
  `hmac_key_version` varchar(64) NOT NULL,
  `source` varchar(64) NOT NULL,
  `reason` varchar(1024) DEFAULT NULL,
  `effective_at` datetime NOT NULL,
  `expires_at` datetime DEFAULT NULL,
  `created_by` varchar(128) NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_blacklist_hmac` (`phone_hmac`,`hmac_key_version`),
  KEY `ix_blacklist_expiry` (`expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `webhook_delivery` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL DEFAULT 'org_default',
  `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default',
  `event_id` varchar(255) NOT NULL,
  `aggregate_type` varchar(32) NOT NULL,
  `aggregate_id` varchar(40) NOT NULL,
  `aggregate_revision` bigint NOT NULL,
  `task_id` varchar(40) NOT NULL,
  `contact_id` varchar(40) DEFAULT NULL,
  `call_id` varchar(40) DEFAULT NULL,
  `event_type` varchar(64) NOT NULL,
  `endpoint_id` varchar(40) NOT NULL,
  `endpoint_url` varchar(2048) NOT NULL,
  `waiting_analysis` tinyint(1) NOT NULL DEFAULT 0,
  `analysis_wait_until` datetime DEFAULT NULL,
  `analysis_ready_at` datetime DEFAULT NULL,
  `analysis_status` varchar(16) NOT NULL DEFAULT 'not_applicable',
  `payload_json` json NOT NULL,
  `status` varchar(32) NOT NULL,
  `delivery_owner` varchar(64) DEFAULT NULL,
  `delivery_lease_until` datetime DEFAULT NULL,
  `attempt_count` int NOT NULL,
  `next_delivery_at` datetime DEFAULT NULL,
  `last_http_status` int DEFAULT NULL,
  `last_error` varchar(1024) DEFAULT NULL,
  `delivered_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_webhook_endpoint_event` (`endpoint_id`,`event_id`),
  UNIQUE KEY `uq_webhook_endpoint_aggregate` (`endpoint_id`,`event_type`,`aggregate_type`,`aggregate_id`,`aggregate_revision`),
  KEY `contact_id` (`contact_id`),
  KEY `call_id` (`call_id`),
  KEY `ix_webhook_delivery_due` (`status`,`next_delivery_at`),
  KEY `ix_webhook_delivery_lease` (`delivery_owner`,`delivery_lease_until`),
  KEY `ix_webhook_delivery_task` (`task_id`,`created_at`),
  CONSTRAINT `webhook_delivery_ibfk_1` FOREIGN KEY (`task_id`) REFERENCES `outbound_task` (`id`),
  CONSTRAINT `webhook_delivery_ibfk_2` FOREIGN KEY (`contact_id`) REFERENCES `task_contact` (`id`),
  CONSTRAINT `webhook_delivery_ibfk_3` FOREIGN KEY (`call_id`) REFERENCES `outbound_call` (`id`),
  CONSTRAINT `delivery_endpoint_fk` FOREIGN KEY (`endpoint_id`) REFERENCES `webhook_endpoint` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `sip_trunk` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `code` varchar(128) NOT NULL,
  `display_name` varchar(255) NOT NULL,
  `provider` varchar(128) NOT NULL,
  `destination_prefix` varchar(32) NOT NULL,
  `admin_status` varchar(16) NOT NULL,
  `max_concurrent_calls` int NOT NULL,
  `calls_per_minute` int NOT NULL,
  `host` varchar(255) NOT NULL DEFAULT '',
  `port` int NOT NULL DEFAULT 5060,
  `transport` varchar(8) NOT NULL DEFAULT 'udp',
  `outbound_proxy` varchar(255) DEFAULT NULL,
  `auth_realm` varchar(255) DEFAULT NULL,
  `from_domain` varchar(255) DEFAULT NULL,
  `register` tinyint(1) NOT NULL DEFAULT 1,
  `sip_username` varchar(255) NOT NULL DEFAULT '',
  `from_user` varchar(255) NOT NULL DEFAULT '',
  `caller_id_in_from` tinyint(1) NOT NULL DEFAULT 0,
  `outbound_plus_replacement` varchar(4) NOT NULL DEFAULT '',
  `config_revision` bigint NOT NULL DEFAULT 1,
  `next_dial_at` datetime DEFAULT NULL,
  `last_dispatched_at` datetime DEFAULT NULL,
  `state_version` bigint NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_sip_trunk_code` (`code`),
  KEY `ix_sip_trunk_org_status` (`organization_id`,`admin_status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `sip_trunk_secret` (
  `trunk_id` varchar(40) NOT NULL,
  `password_ciphertext` blob NOT NULL,
  `password_key_version` varchar(64) NOT NULL,
  `password_set_at` datetime NOT NULL,
  PRIMARY KEY (`trunk_id`),
  CONSTRAINT `secret_trunk_fk` FOREIGN KEY (`trunk_id`) REFERENCES `sip_trunk` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `tenant_trunk_grant` (
  `id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `trunk_id` varchar(40) NOT NULL,
  `status` varchar(16) NOT NULL,
  `max_concurrent_calls` int NOT NULL,
  `calls_per_minute` int NOT NULL,
  `next_dial_at` datetime DEFAULT NULL,
  `last_dispatched_at` datetime DEFAULT NULL,
  `state_version` bigint NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `created_by` varchar(128) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_grant_trunk_tenant` (`trunk_id`,`tenant_id`),
  KEY `ix_grant_tenant_status` (`tenant_id`,`status`,`trunk_id`),
  CONSTRAINT `grant_trunk_fk` FOREIGN KEY (`trunk_id`) REFERENCES `sip_trunk` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `sip_trunk_health` (
  `cell_id` varchar(64) NOT NULL DEFAULT 'cell-default',
  `trunk_id` varchar(40) NOT NULL,
  `freeswitch_instance_id` varchar(64) DEFAULT NULL,
  `registration_epoch` bigint NOT NULL DEFAULT 0,
  `inventory_present` tinyint(1) NOT NULL,
  `health_state` varchar(16) NOT NULL,
  `registration_state` varchar(32) NOT NULL,
  `observed_at` datetime DEFAULT NULL,
  `last_success_at` datetime DEFAULT NULL,
  `last_failure_at` datetime DEFAULT NULL,
  `consecutive_failures` int NOT NULL,
  `consecutive_successes` int NOT NULL,
  `last_error_code` varchar(64) DEFAULT NULL,
  `unhealthy_reason` varchar(32) NOT NULL,
  `recent_window_started_at` datetime DEFAULT NULL,
  `recent_technical_failure_count` int NOT NULL,
  `recent_distinct_failure_call_count` int NOT NULL,
  `recovering_probe_call_id` varchar(40) DEFAULT NULL,
  `probe_lease_until` datetime DEFAULT NULL,
  `apply_state` varchar(16) NOT NULL DEFAULT 'pending',
  `applied_config_revision` bigint DEFAULT NULL,
  `health_observed_config_revision` bigint DEFAULT NULL,
  `apply_error` varchar(64) DEFAULT NULL,
  `apply_failed_at` datetime DEFAULT NULL,
  KEY `ix_health_trunk` (`trunk_id`),
  KEY `ix_health_probe_call` (`recovering_probe_call_id`),
  KEY `ix_health_cell_writer` (`cell_id`,`freeswitch_instance_id`,`registration_epoch`),
  PRIMARY KEY (`cell_id`,`trunk_id`),
  CONSTRAINT `health_trunk_fk` FOREIGN KEY (`trunk_id`) REFERENCES `sip_trunk` (`id`),
  CONSTRAINT `health_cell_fk` FOREIGN KEY (`cell_id`) REFERENCES `adapter_cell` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `scheduler_state` (
  `id` int NOT NULL,
  `next_dial_at` datetime(6) DEFAULT NULL,
  `max_concurrent_calls` int DEFAULT NULL,
  `calls_per_minute` int DEFAULT NULL,
  `quota_version` bigint NOT NULL DEFAULT 0,
  `updated_at` datetime(6) DEFAULT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `ck_scheduler_state_singleton` CHECK ((`id` = 1)),
  CONSTRAINT `ck_scheduler_state_quota` CHECK (
    (`max_concurrent_calls` IS NULL AND `calls_per_minute` IS NULL AND `quota_version` = 0)
    OR (
      `max_concurrent_calls` IS NOT NULL
      AND `calls_per_minute` IS NOT NULL
      AND `max_concurrent_calls` BETWEEN 1 AND 10000
      AND `calls_per_minute` BETWEEN 1 AND 10000
      AND `quota_version` >= 1
    )
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO `scheduler_state`
  (`id`, `next_dial_at`, `max_concurrent_calls`, `calls_per_minute`, `quota_version`, `updated_at`)
VALUES (1, NULL, NULL, NULL, 0, NULL)
ON DUPLICATE KEY UPDATE `id` = `id`;

CREATE TABLE IF NOT EXISTS `outbound_call_analysis` (
  `id` varchar(40) NOT NULL,
  `call_id` varchar(40) NOT NULL,
  `business_result` varchar(255) DEFAULT NULL,
  `analysis_json` json NOT NULL,
  `analysis_id` varchar(64) NOT NULL DEFAULT '',
  `version` bigint NOT NULL DEFAULT 1,
  `claim_generation` bigint NOT NULL DEFAULT 0,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `call_id` (`call_id`),
  CONSTRAINT `outbound_call_analysis_ibfk_1` FOREIGN KEY (`call_id`) REFERENCES `outbound_call` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

DELIMITER //
CREATE TRIGGER `robot_app_version_no_update` BEFORE UPDATE ON `robot_app_version` FOR EACH ROW SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Fast-Call records are immutable'//
DELIMITER ;

DELIMITER //
CREATE TRIGGER `robot_app_version_no_delete` BEFORE DELETE ON `robot_app_version` FOR EACH ROW SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Fast-Call records are immutable'//
DELIMITER ;

DELIMITER //
CREATE TRIGGER `robot_config_audit_log_no_update` BEFORE UPDATE ON `robot_config_audit_log` FOR EACH ROW SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Fast-Call records are immutable'//
DELIMITER ;

DELIMITER //
CREATE TRIGGER `robot_config_audit_log_no_delete` BEFORE DELETE ON `robot_config_audit_log` FOR EACH ROW SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Fast-Call records are immutable'//
DELIMITER ;

CREATE TABLE IF NOT EXISTS `console_user` (
  `id` varchar(40) NOT NULL,
  `email` varchar(255) NOT NULL,
  `password_hash` varchar(255) NOT NULL,
  `display_name` varchar(255) NOT NULL,
  `role` varchar(16) NOT NULL,
  `status` varchar(16) NOT NULL,
  `auth_version` bigint NOT NULL,
  `created_at` datetime(6) NOT NULL,
  `updated_at` datetime(6) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `email` (`email`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


CREATE TABLE IF NOT EXISTS `billing_rate` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `country_code` varchar(2) NOT NULL,
  `number_type` varchar(16) NOT NULL,
  `destination_prefix` varchar(32) NOT NULL,
  `currency` varchar(3) NOT NULL,
  `unit_price_per_minute` decimal(18,6) NOT NULL,
  `connection_fee` decimal(18,6) NOT NULL DEFAULT 0,
  `effective_from` datetime(6) NOT NULL,
  `effective_to` datetime(6) DEFAULT NULL,
  `created_by` varchar(128) NOT NULL,
  `created_at` datetime(6) NOT NULL,
  `revision` bigint NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_billing_rate_version` (`tenant_id`,`destination_prefix`,`number_type`,`effective_from`),
  KEY `ix_billing_rate_scope` (`organization_id`,`tenant_id`,`effective_from`),
  KEY `ix_billing_rate_match` (`tenant_id`,`number_type`,`destination_prefix`),
  CONSTRAINT `billing_rate_ibfk_1` FOREIGN KEY (`tenant_id`) REFERENCES `tenant` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `call_charge` (
  `call_id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `billing_period` varchar(7) DEFAULT NULL,
  `billing_eligible` tinyint(1) NOT NULL,
  `billing_policy_version` bigint NOT NULL DEFAULT 0,
  `eligibility_source` varchar(32) NOT NULL,
  `destination_ciphertext` varbinary(4096) NOT NULL,
  `destination_key_version` varchar(64) NOT NULL,
  `status` varchar(16) NOT NULL,
  `reason_code` varchar(64) DEFAULT NULL,
  `communication_started_at` datetime(6) DEFAULT NULL,
  `communication_ended_at` datetime(6) DEFAULT NULL,
  `communication_channel_uuid` varchar(64) DEFAULT NULL,
  `billable_seconds` bigint DEFAULT NULL,
  `source_fact_version` bigint NOT NULL DEFAULT 0,
  `rate_id` varchar(40) DEFAULT NULL,
  `country_code` varchar(2) DEFAULT NULL,
  `number_type` varchar(16) DEFAULT NULL,
  `matched_prefix` varchar(32) DEFAULT NULL,
  `unit_price_per_minute` decimal(18,6) DEFAULT NULL,
  `connection_fee` decimal(18,6) DEFAULT NULL,
  `currency` varchar(3) DEFAULT NULL,
  `rounding_mode` varchar(32) DEFAULT NULL,
  `amount_minor` bigint DEFAULT NULL,
  `reporting_amount` decimal(18,6) DEFAULT NULL,
  `reporting_currency` varchar(3) DEFAULT NULL,
  `fx_rate_id` varchar(40) DEFAULT NULL,
  `charge_revision` bigint NOT NULL DEFAULT 1,
  `calculated_at` datetime(6) DEFAULT NULL,
  `created_at` datetime(6) NOT NULL,
  `updated_at` datetime(6) NOT NULL,
  PRIMARY KEY (`call_id`),
  KEY `ix_call_charge_scope` (`organization_id`,`tenant_id`,`billing_period`,`call_id`),
  KEY `ix_call_charge_status` (`status`,`call_id`),
  KEY `ix_call_charge_created` (`created_at`,`call_id`),
  CONSTRAINT `call_charge_ibfk_1` FOREIGN KEY (`call_id`) REFERENCES `outbound_call` (`id`),
  CONSTRAINT `ck_call_charge_status` CHECK (`status` IN ('in_progress','fact_pending','rate_required','priced','exception','not_billable'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


CREATE TABLE IF NOT EXISTS `billing_cost_entry` (
  `id` varchar(40) NOT NULL,
  `entry_key` varchar(255) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) DEFAULT NULL,
  `scope_type` varchar(16) NOT NULL,
  `call_id` varchar(40) DEFAULT NULL,
  `trunk_id` varchar(40) DEFAULT NULL,
  `billing_period` varchar(7) DEFAULT NULL,
  `component` varchar(16) NOT NULL,
  `basis` varchar(16) NOT NULL,
  `amount` decimal(18,6) NOT NULL,
  `currency` varchar(3) NOT NULL,
  `reporting_amount` decimal(18,6) DEFAULT NULL,
  `reporting_currency` varchar(3) DEFAULT NULL,
  `fx_rate_id` varchar(40) DEFAULT NULL,
  `source` varchar(64) NOT NULL,
  `source_ref` varchar(255) NOT NULL,
  `source_hash` varchar(64) NOT NULL,
  `coverage_start_at` datetime(6) DEFAULT NULL,
  `coverage_end_at` datetime(6) DEFAULT NULL,
  `is_complete` tinyint(1) DEFAULT NULL,
  `source_call_count` bigint DEFAULT NULL,
  `coverage_hash` varchar(64) DEFAULT NULL,
  `revision` bigint NOT NULL DEFAULT 1,
  `recorded_by` varchar(128) NOT NULL,
  `recorded_at` datetime(6) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `entry_key` (`entry_key`),
  UNIQUE KEY `uq_cost_source` (`organization_id`,`source`,`source_ref`),
  KEY `ix_cost_scope` (`organization_id`,`tenant_id`,`billing_period`,`component`),
  KEY `ix_cost_trunk_period` (`trunk_id`,`billing_period`,`basis`),
  CONSTRAINT `billing_cost_entry_ibfk_1` FOREIGN KEY (`call_id`) REFERENCES `outbound_call` (`id`),
  CONSTRAINT `ck_cost_scope` CHECK (`scope_type` IN ('call','trunk_period')),
  CONSTRAINT `ck_cost_scope_fields` CHECK (
    (`scope_type` = 'call' AND `call_id` IS NOT NULL AND `trunk_id` IS NULL AND `billing_period` IS NOT NULL)
    OR (`scope_type` = 'trunk_period' AND `call_id` IS NULL AND `trunk_id` IS NOT NULL AND `billing_period` IS NOT NULL)
  ),
  CONSTRAINT `ck_cost_component` CHECK (`component` IN ('line','ai')),
  CONSTRAINT `ck_cost_basis` CHECK (`basis` IN ('estimated','reconciled'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `billing_fx_rate` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `billing_period` varchar(7) NOT NULL,
  `base_currency` varchar(3) NOT NULL,
  `quote_currency` varchar(3) NOT NULL,
  `version` bigint NOT NULL,
  `rate` decimal(18,8) NOT NULL,
  `source` varchar(128) NOT NULL,
  `created_by` varchar(128) NOT NULL,
  `created_at` datetime(6) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_billing_fx_version` (`organization_id`,`billing_period`,`base_currency`,`quote_currency`,`version`),
  KEY `ix_billing_fx_scope` (`organization_id`,`billing_period`,`base_currency`,`quote_currency`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


CREATE TABLE IF NOT EXISTS `supplier_cost_rate_version` (
  `id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `trunk_id` varchar(40) NOT NULL,
  `country_code` varchar(2) NOT NULL,
  `number_type` varchar(16) NOT NULL,
  `destination_prefix` varchar(32) NOT NULL,
  `currency` varchar(3) NOT NULL,
  `unit_cost_per_minute` decimal(18,6) NOT NULL,
  `connection_fee` decimal(18,6) NOT NULL DEFAULT 0,
  `minimum_billable_seconds` bigint NOT NULL DEFAULT 0,
  `billing_increment_seconds` bigint NOT NULL DEFAULT 1,
  `effective_from` datetime(6) NOT NULL,
  `effective_to` datetime(6) DEFAULT NULL,
  `created_by` varchar(128) NOT NULL,
  `created_at` datetime(6) NOT NULL,
  `revision` bigint NOT NULL DEFAULT 1,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_supplier_cost_rate_version` (`trunk_id`,`destination_prefix`,`number_type`,`effective_from`),
  KEY `ix_supplier_cost_rate_scope` (`organization_id`,`trunk_id`,`effective_from`),
  CONSTRAINT `supplier_cost_rate_version_ibfk_1` FOREIGN KEY (`trunk_id`) REFERENCES `sip_trunk` (`id`),
  CONSTRAINT `ck_supplier_cost_increment` CHECK (`billing_increment_seconds` > 0),
  CONSTRAINT `ck_supplier_cost_minimum` CHECK (`minimum_billable_seconds` >= 0),
  CONSTRAINT `ck_supplier_cost_minimum_grid` CHECK (`minimum_billable_seconds` % `billing_increment_seconds` = 0),
  CONSTRAINT `ck_supplier_cost_unit_nonnegative` CHECK (`unit_cost_per_minute` >= 0),
  CONSTRAINT `ck_supplier_cost_connection_nonnegative` CHECK (`connection_fee` >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `call_line_cost_estimate` (
  `call_id` varchar(40) NOT NULL,
  `organization_id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `billing_period` varchar(7) DEFAULT NULL,
  `trunk_id` varchar(40) DEFAULT NULL,
  `status` varchar(16) NOT NULL,
  `reason_code` varchar(64) DEFAULT NULL,
  `retry_count` bigint NOT NULL DEFAULT 0,
  `next_attempt_at` datetime(6) DEFAULT NULL,
  `state_version` bigint NOT NULL DEFAULT 1,
  `source_fact_version` bigint NOT NULL DEFAULT 0,
  `fact_hash` varchar(64) DEFAULT NULL,
  `input_hash` varchar(64) DEFAULT NULL,
  `rate_version_id` varchar(40) DEFAULT NULL,
  `rate_revision` bigint DEFAULT NULL,
  `rate_effective_from` datetime(6) DEFAULT NULL,
  `rate_effective_to` datetime(6) DEFAULT NULL,
  `country_code` varchar(2) DEFAULT NULL,
  `number_type` varchar(16) DEFAULT NULL,
  `matched_prefix` varchar(32) DEFAULT NULL,
  `duration_microseconds` bigint DEFAULT NULL,
  `actual_seconds` bigint DEFAULT NULL,
  `charged_seconds` bigint DEFAULT NULL,
  `unit_cost_per_minute` decimal(18,6) DEFAULT NULL,
  `connection_fee` decimal(18,6) DEFAULT NULL,
  `minimum_billable_seconds` bigint DEFAULT NULL,
  `billing_increment_seconds` bigint DEFAULT NULL,
  `currency` varchar(3) DEFAULT NULL,
  `unrounded_amount` decimal(18,12) DEFAULT NULL,
  `amount` decimal(18,6) DEFAULT NULL,
  `formula_version` varchar(32) DEFAULT NULL,
  `matcher_version` varchar(32) DEFAULT NULL,
  `reporting_amount` decimal(18,6) DEFAULT NULL,
  `reporting_currency` varchar(3) DEFAULT NULL,
  `fx_rate_id` varchar(40) DEFAULT NULL,
  `revision` bigint NOT NULL DEFAULT 0,
  `calculation_source` varchar(16) DEFAULT NULL,
  `calculated_at` datetime(6) DEFAULT NULL,
  `created_at` datetime(6) NOT NULL,
  `updated_at` datetime(6) NOT NULL,
  PRIMARY KEY (`call_id`),
  KEY `ix_line_cost_estimate_period` (`organization_id`,`tenant_id`,`billing_period`,`call_id`),
  KEY `ix_line_cost_estimate_retry` (`status`,`next_attempt_at`,`call_id`),
  CONSTRAINT `call_line_cost_estimate_ibfk_1` FOREIGN KEY (`call_id`) REFERENCES `outbound_call` (`id`),
  CONSTRAINT `ck_line_cost_estimate_status` CHECK (`status` IN ('not_applicable','fact_pending','rate_required','estimated','stale','exception'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


CREATE TABLE IF NOT EXISTS `line_cost_estimation_state` (
  `id` bigint NOT NULL,
  `enabled_at` datetime(6) NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
