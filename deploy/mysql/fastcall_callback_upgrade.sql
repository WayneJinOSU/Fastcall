-- One-shot upgrade for tenant-managed callbacks (development, no legacy compatibility).
SET NAMES utf8mb4;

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

DROP TABLE IF EXISTS `webhook_credential`;
CREATE TABLE `webhook_credential` (
  `tenant_id` varchar(40) NOT NULL,
  `secret_ciphertext` blob NOT NULL,
  `key_version` varchar(64) NOT NULL,
  `secret_set_at` datetime NOT NULL,
  PRIMARY KEY (`tenant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `webhook_test_rate` (
  `tenant_id` varchar(40) NOT NULL,
  `window_started_at` datetime NOT NULL,
  `window_count` int NOT NULL,
  `last_test_at` datetime NOT NULL,
  PRIMARY KEY (`tenant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

DELETE FROM `webhook_delivery`;
ALTER TABLE `webhook_delivery`
  DROP INDEX `uq_webhook_event_id`,
  DROP INDEX `uq_webhook_aggregate_revision`,
  ADD COLUMN `endpoint_id` varchar(40) NOT NULL AFTER `event_type`,
  ADD COLUMN `waiting_analysis` tinyint(1) NOT NULL DEFAULT 0 AFTER `endpoint_url`,
  ADD COLUMN `analysis_wait_until` datetime DEFAULT NULL AFTER `waiting_analysis`,
  ADD COLUMN `analysis_ready_at` datetime DEFAULT NULL AFTER `analysis_wait_until`,
  ADD COLUMN `analysis_status` varchar(16) NOT NULL DEFAULT 'not_applicable' AFTER `analysis_ready_at`,
  ADD UNIQUE KEY `uq_webhook_endpoint_event` (`endpoint_id`,`event_id`),
  ADD UNIQUE KEY `uq_webhook_endpoint_aggregate` (`endpoint_id`,`event_type`,`aggregate_type`,`aggregate_id`,`aggregate_revision`),
  ADD CONSTRAINT `delivery_endpoint_fk` FOREIGN KEY (`endpoint_id`) REFERENCES `webhook_endpoint` (`id`);

ALTER TABLE `outbound_task`
  DROP COLUMN `callback_url`,
  DROP COLUMN `callback_secret_ref`;

ALTER TABLE `outbound_call_analysis`
  ADD COLUMN `analysis_id` varchar(64) NOT NULL DEFAULT '' AFTER `analysis_json`,
  ADD COLUMN `version` bigint NOT NULL DEFAULT 1 AFTER `analysis_id`,
  ADD COLUMN `claim_generation` bigint NOT NULL DEFAULT 0 AFTER `version`;
