-- Supplier line-cost rate versions and per-Call current estimates.
-- Apply after fastcall_billing_connection_fee_upgrade.sql before enabling estimation.
SET NAMES utf8mb4;

ALTER TABLE `outbound_call`
  ADD COLUMN `line_attempt_at` datetime(6) DEFAULT NULL AFTER `communication_channel_uuid`,
  ADD COLUMN `unanswered_confirmed_at` datetime(6) DEFAULT NULL AFTER `line_attempt_at`;

ALTER TABLE `call_charge`
  ADD KEY `ix_call_charge_created` (`created_at`,`call_id`);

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
