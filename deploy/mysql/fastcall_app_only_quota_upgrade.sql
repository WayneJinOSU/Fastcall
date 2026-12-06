-- One-shot upgrade for application-only Task quota mode.
-- Existing tasks remain in task mode with their current limits.
SET NAMES utf8mb4;

ALTER TABLE `outbound_task`
  MODIFY COLUMN `max_concurrent_calls` int DEFAULT NULL,
  MODIFY COLUMN `calls_per_minute` int DEFAULT NULL,
  ADD COLUMN `quota_mode` varchar(16) NOT NULL DEFAULT 'task' AFTER `calls_per_minute`;

ALTER TABLE `outbound_task`
  ADD CONSTRAINT `ck_outbound_task_quota` CHECK (
    (`quota_mode` = 'task' AND `max_concurrent_calls` IS NOT NULL
      AND `calls_per_minute` IS NOT NULL AND `max_concurrent_calls` BETWEEN 1 AND 10000
      AND `calls_per_minute` BETWEEN 1 AND 10000)
    OR (`quota_mode` = 'app' AND `max_concurrent_calls` IS NULL AND `calls_per_minute` IS NULL)
  );
