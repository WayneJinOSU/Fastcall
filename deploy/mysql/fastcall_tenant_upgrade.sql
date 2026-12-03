-- One-shot upgrade from the pre-Tenant Fast-Call schema. Back up the database first.
-- The application never executes this file automatically.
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
  `id` varchar(40) NOT NULL,
  `tenant_id` varchar(40) NOT NULL,
  `secret_ref` varchar(255) NOT NULL,
  `status` varchar(16) NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_webhook_credential_ref` (`secret_ref`)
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
  `next_dial_at` datetime DEFAULT NULL,
  `last_dispatched_at` datetime DEFAULT NULL,
  `state_version` bigint NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_sip_trunk_code` (`code`),
  KEY `ix_sip_trunk_org_status` (`organization_id`,`admin_status`)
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
  `trunk_id` varchar(40) NOT NULL,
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
  KEY `ix_health_probe_call` (`recovering_probe_call_id`),
  PRIMARY KEY (`trunk_id`),
  CONSTRAINT `health_trunk_fk` FOREIGN KEY (`trunk_id`) REFERENCES `sip_trunk` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

ALTER TABLE `robot_app`
  ADD COLUMN `organization_id` varchar(40) NOT NULL DEFAULT 'org_default' AFTER `id`,
  ADD COLUMN `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default' AFTER `organization_id`,
  DROP INDEX `app_code`,
  ADD UNIQUE KEY `uq_robot_app_tenant_code` (`tenant_id`,`app_code`);

ALTER TABLE `outbound_task`
  ADD COLUMN `organization_id` varchar(40) NOT NULL DEFAULT 'org_default' AFTER `id`,
  ADD COLUMN `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default' AFTER `organization_id`,
  DROP INDEX `customer_task_id`,
  ADD UNIQUE KEY `uq_task_tenant_customer_id` (`tenant_id`,`customer_task_id`),
  ADD KEY `ix_task_tenant_status` (`tenant_id`,`status`,`created_at`);

ALTER TABLE `task_contact`
  ADD COLUMN `organization_id` varchar(40) NOT NULL DEFAULT 'org_default' AFTER `id`,
  ADD COLUMN `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default' AFTER `organization_id`,
  ADD COLUMN `pending_failover_from_call_id` varchar(40) DEFAULT NULL AFTER `active_call_id`;

ALTER TABLE `outbound_call`
  ADD COLUMN `organization_id` varchar(40) NOT NULL DEFAULT 'org_default' AFTER `id`,
  ADD COLUMN `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default' AFTER `organization_id`,
  ADD COLUMN `trunk_id` varchar(40) DEFAULT NULL AFTER `contact_id`,
  ADD COLUMN `failover_from_call_id` varchar(40) DEFAULT NULL AFTER `trunk_id`,
  ADD COLUMN `route_attempt_no` int NOT NULL DEFAULT 1 AFTER `failover_from_call_id`,
  ADD COLUMN `failover_reason` varchar(64) DEFAULT NULL AFTER `route_attempt_no`,
  ADD COLUMN `raw_sip_status` varchar(3) DEFAULT NULL AFTER `raw_hangup_cause`,
  ADD UNIQUE KEY `uq_call_failover_parent` (`failover_from_call_id`),
  ADD CONSTRAINT `ck_call_route_attempt` CHECK ((`route_attempt_no` IN (1,2))),
  ADD KEY `ix_call_tenant_trunk_status` (`tenant_id`,`trunk_id`,`status`,`created_at`),
  ADD KEY `ix_call_trunk_status` (`trunk_id`,`status`,`created_at`),
  ADD KEY `ix_call_tenant_status` (`tenant_id`,`status`,`created_at`);

ALTER TABLE `call_blacklist`
  ADD COLUMN `organization_id` varchar(40) NOT NULL DEFAULT 'org_default' AFTER `id`,
  ADD COLUMN `tenant_id` varchar(40) DEFAULT NULL AFTER `organization_id`;

ALTER TABLE `webhook_delivery`
  ADD COLUMN `organization_id` varchar(40) NOT NULL DEFAULT 'org_default' AFTER `id`,
  ADD COLUMN `tenant_id` varchar(40) NOT NULL DEFAULT 'tenant_default' AFTER `organization_id`;

INSERT INTO `scheduler_state` (`id`, `next_dial_at`) VALUES (1, NULL)
ON DUPLICATE KEY UPDATE `id` = `id`;
