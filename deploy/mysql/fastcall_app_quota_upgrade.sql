-- One-shot upgrade for optional Robot App shared call quota.
SET NAMES utf8mb4;

ALTER TABLE `robot_app`
  ADD COLUMN `max_concurrent_calls` int DEFAULT NULL AFTER `draft_revision`,
  ADD COLUMN `calls_per_minute` int DEFAULT NULL AFTER `max_concurrent_calls`,
  ADD COLUMN `next_dial_at` datetime(6) DEFAULT NULL AFTER `calls_per_minute`,
  ADD COLUMN `quota_version` bigint NOT NULL DEFAULT 1 AFTER `next_dial_at`;

ALTER TABLE `robot_app`
  ADD CONSTRAINT `ck_robot_app_quota` CHECK (
    (`max_concurrent_calls` IS NULL AND `calls_per_minute` IS NULL)
    OR (
      `max_concurrent_calls` IS NOT NULL AND `calls_per_minute` IS NOT NULL
      AND `max_concurrent_calls` BETWEEN 1 AND 10000
      AND `calls_per_minute` BETWEEN 1 AND 10000
    )
  );
