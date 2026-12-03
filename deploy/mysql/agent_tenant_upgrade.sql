-- One-shot Agent schema upgrade. Back up the database first; never auto-run at startup.
ALTER TABLE `call_record`
  ADD COLUMN `organization_id` varchar(40) DEFAULT NULL AFTER `claim_generation`,
  ADD COLUMN `tenant_id` varchar(40) DEFAULT NULL AFTER `organization_id`,
  ADD COLUMN `robot_app_id` varchar(40) DEFAULT NULL AFTER `tenant_id`,
  ADD COLUMN `attribution_status` varchar(32) NOT NULL DEFAULT 'legacy_unassigned' AFTER `robot_app_id`,
  ADD KEY `idx_call_record_tenant_start` (`organization_id`,`tenant_id`,`task_start_time`,`id`),
  ADD KEY `idx_call_record_robot_app` (`tenant_id`,`robot_app_id`),
  ADD CONSTRAINT `ck_call_record_attribution` CHECK (
    (`attribution_status` = 'attributed'
      AND `organization_id` IS NOT NULL AND `tenant_id` IS NOT NULL AND `robot_app_id` IS NOT NULL)
    OR (`attribution_status` IN ('unassigned', 'legacy_unassigned')
      AND `organization_id` IS NULL AND `tenant_id` IS NULL AND `robot_app_id` IS NULL)
  );
