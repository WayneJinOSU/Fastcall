ALTER TABLE `adapter_cell`
  ADD COLUMN `lifecycle_drain_epoch` bigint DEFAULT NULL AFTER `previous_freeswitch_instance_id`,
  ADD COLUMN `lifecycle_drain_boot_id` varchar(40) DEFAULT NULL AFTER `lifecycle_drain_epoch`;
