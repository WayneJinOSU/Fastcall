UPDATE `sip_trunk_health`
SET `inventory_present` = FALSE,
    `health_state` = 'unknown',
    `registration_state` = 'unknown',
    `observed_at` = NULL,
    `last_success_at` = NULL,
    `last_failure_at` = NULL,
    `consecutive_failures` = 0,
    `consecutive_successes` = 0,
    `last_error_code` = NULL,
    `unhealthy_reason` = 'none',
    `recent_window_started_at` = NULL,
    `recent_technical_failure_count` = 0,
    `recent_distinct_failure_call_count` = 0,
    `recovering_probe_call_id` = NULL,
    `probe_lease_until` = NULL,
    `apply_state` = 'pending',
    `applied_config_revision` = NULL,
    `health_observed_config_revision` = NULL,
    `apply_error` = NULL,
    `apply_failed_at` = NULL;

INSERT INTO `adapter_cell` (
    `id`, `dispatch_url`, `admin_status`, `max_concurrent_calls`,
    `adapter_boot_id`, `registration_epoch`, `freeswitch_instance_id`,
    `previous_freeswitch_instance_id`, `last_heartbeat_at`, `created_at`, `updated_at`
)
SELECT 'cell-default', 'http://127.0.0.1:8767', 'disabled', 0,
       NULL, 0, NULL, NULL, NULL, UTC_TIMESTAMP(6), UTC_TIMESTAMP(6)
WHERE NOT EXISTS (SELECT 1 FROM `adapter_cell` WHERE `id` = 'cell-default');

ALTER TABLE `sip_trunk_health`
  ADD COLUMN `cell_id` varchar(64) NOT NULL DEFAULT 'cell-default' FIRST,
  ADD COLUMN `freeswitch_instance_id` varchar(64) DEFAULT NULL AFTER `cell_id`,
  ADD COLUMN `registration_epoch` bigint NOT NULL DEFAULT 0 AFTER `freeswitch_instance_id`,
  ADD KEY `ix_health_trunk` (`trunk_id`),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (`cell_id`,`trunk_id`),
  ADD KEY `ix_health_cell_writer` (`cell_id`,`freeswitch_instance_id`,`registration_epoch`),
  ADD CONSTRAINT `health_cell_fk` FOREIGN KEY (`cell_id`) REFERENCES `adapter_cell` (`id`);
