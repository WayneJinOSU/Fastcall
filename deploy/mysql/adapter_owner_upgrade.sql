ALTER TABLE `outbound_call`
  ADD COLUMN `adapter_owner_epoch` bigint NOT NULL DEFAULT 0 AFTER `adapter_boot_id`,
  ADD COLUMN `adapter_owner_lease_until` datetime(6) DEFAULT NULL AFTER `adapter_owner_epoch`,
  ADD COLUMN `originate_deadline_at` datetime(6) DEFAULT NULL AFTER `adapter_owner_lease_until`,
  ADD KEY `ix_call_owner_renew` (`adapter_boot_id`,`adapter_owner_epoch`,`adapter_owner_lease_until`),
  ADD KEY `ix_call_owner_expiry` (`adapter_owner_lease_until`,`status`,`id`);
