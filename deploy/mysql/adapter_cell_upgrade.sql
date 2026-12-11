CREATE TABLE IF NOT EXISTS `adapter_cell` (
  `id` varchar(64) NOT NULL,
  `dispatch_url` varchar(255) NOT NULL,
  `admin_status` varchar(16) NOT NULL DEFAULT 'enabled',
  `max_concurrent_calls` int NOT NULL,
  `adapter_boot_id` varchar(40) DEFAULT NULL,
  `registration_epoch` bigint NOT NULL DEFAULT 0,
  `freeswitch_instance_id` varchar(64) DEFAULT NULL,
  `previous_freeswitch_instance_id` varchar(64) DEFAULT NULL,
  `last_heartbeat_at` datetime(6) DEFAULT NULL,
  `created_at` datetime(6) NOT NULL,
  `updated_at` datetime(6) NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

ALTER TABLE `outbound_call`
  ADD COLUMN `cell_id` varchar(64) DEFAULT NULL AFTER `trunk_id`,
  ADD COLUMN `freeswitch_instance_id` varchar(64) DEFAULT NULL AFTER `cell_id`,
  ADD KEY `ix_call_cell_status` (`cell_id`,`status`,`id`);
