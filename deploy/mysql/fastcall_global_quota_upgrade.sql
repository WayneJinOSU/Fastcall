-- One-shot upgrade for deployment-global online dial quota.
-- Initialize through the new Scheduler before upgrading all Adapter Cells.
SET NAMES utf8mb4;

ALTER TABLE `scheduler_state`
  MODIFY COLUMN `next_dial_at` datetime(6) DEFAULT NULL,
  ADD COLUMN `max_concurrent_calls` int DEFAULT NULL AFTER `next_dial_at`,
  ADD COLUMN `calls_per_minute` int DEFAULT NULL AFTER `max_concurrent_calls`,
  ADD COLUMN `quota_version` bigint NOT NULL DEFAULT 0 AFTER `calls_per_minute`,
  ADD COLUMN `updated_at` datetime(6) DEFAULT NULL AFTER `quota_version`;

ALTER TABLE `scheduler_state`
  ADD CONSTRAINT `ck_scheduler_state_quota` CHECK (
    (`max_concurrent_calls` IS NULL AND `calls_per_minute` IS NULL AND `quota_version` = 0)
    OR (
      `max_concurrent_calls` IS NOT NULL
      AND `calls_per_minute` IS NOT NULL
      AND `max_concurrent_calls` BETWEEN 1 AND 10000
      AND `calls_per_minute` BETWEEN 1 AND 10000
      AND `quota_version` >= 1
    )
  );
