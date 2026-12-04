-- One-shot upgrade for Console-managed SIP providers (development, no legacy compatibility).
SET NAMES utf8mb4;

ALTER TABLE `sip_trunk`
  ADD COLUMN `host` varchar(255) NOT NULL DEFAULT '' AFTER `calls_per_minute`,
  ADD COLUMN `port` int NOT NULL DEFAULT 5060 AFTER `host`,
  ADD COLUMN `transport` varchar(8) NOT NULL DEFAULT 'udp' AFTER `port`,
  ADD COLUMN `register` tinyint(1) NOT NULL DEFAULT 1 AFTER `transport`,
  ADD COLUMN `sip_username` varchar(255) NOT NULL DEFAULT '' AFTER `register`,
  ADD COLUMN `from_user` varchar(255) NOT NULL DEFAULT '' AFTER `sip_username`,
  ADD COLUMN `caller_id_in_from` tinyint(1) NOT NULL DEFAULT 0 AFTER `from_user`,
  ADD COLUMN `outbound_plus_replacement` varchar(4) NOT NULL DEFAULT '' AFTER `caller_id_in_from`,
  ADD COLUMN `config_revision` bigint NOT NULL DEFAULT 1 AFTER `outbound_plus_replacement`;

CREATE TABLE IF NOT EXISTS `sip_trunk_secret` (
  `trunk_id` varchar(40) NOT NULL,
  `password_ciphertext` blob NOT NULL,
  `password_key_version` varchar(64) NOT NULL,
  `password_set_at` datetime NOT NULL,
  PRIMARY KEY (`trunk_id`),
  CONSTRAINT `secret_trunk_fk` FOREIGN KEY (`trunk_id`) REFERENCES `sip_trunk` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

ALTER TABLE `sip_trunk_health`
  ADD COLUMN `apply_state` varchar(16) NOT NULL DEFAULT 'pending' AFTER `probe_lease_until`,
  ADD COLUMN `applied_config_revision` bigint DEFAULT NULL AFTER `apply_state`,
  ADD COLUMN `health_observed_config_revision` bigint DEFAULT NULL AFTER `applied_config_revision`,
  ADD COLUMN `apply_error` varchar(64) DEFAULT NULL AFTER `health_observed_config_revision`,
  ADD COLUMN `apply_failed_at` datetime DEFAULT NULL AFTER `apply_error`;
