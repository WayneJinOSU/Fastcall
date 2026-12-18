-- One-shot tenant sales-rate and customer-charge tables.
-- Apply after fastcall_communication_facts_upgrade.sql and before enabling billing.
SET NAMES utf8mb4;

ALTER TABLE `tenant`
  ADD COLUMN `billing_enabled_at` datetime(6) DEFAULT NULL AFTER `status`,
  ADD COLUMN `billing_policy_version` bigint NOT NULL DEFAULT 0 AFTER `billing_enabled_at`,
  ADD COLUMN `billing_currency` varchar(3) DEFAULT NULL AFTER `billing_policy_version`,
  ADD COLUMN `billing_timezone` varchar(64) DEFAULT NULL AFTER `billing_currency`;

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
