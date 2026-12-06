-- Add explicit ownership to Agent transcripts and backfill only unambiguous history.
SET NAMES utf8mb4;

ALTER TABLE `call_transcript`
  ADD COLUMN `organization_id` varchar(40) DEFAULT NULL AFTER `messages_json`,
  ADD COLUMN `tenant_id` varchar(40) DEFAULT NULL AFTER `organization_id`,
  ADD COLUMN `claim_generation` bigint DEFAULT NULL AFTER `tenant_id`,
  ADD COLUMN `call_source` varchar(64) DEFAULT NULL AFTER `claim_generation`,
  ADD KEY `idx_call_transcript_scope` (`tenant_id`, `organization_id`, `call_uuid`);

UPDATE `call_transcript` AS t
JOIN (
  SELECT
    `call_uuid`,
    MAX(`organization_id`) AS `organization_id`,
    MAX(`tenant_id`) AS `tenant_id`,
    CASE
      WHEN COUNT(DISTINCT `claim_generation`) = 1
       AND COUNT(*) = COUNT(`claim_generation`)
      THEN MAX(`claim_generation`)
      ELSE NULL
    END AS `claim_generation`
  FROM `call_record`
  WHERE `attribution_status` = 'attributed'
    AND `call_source` = 'fastcall_outbound'
    AND `organization_id` IS NOT NULL
    AND `tenant_id` IS NOT NULL
  GROUP BY `call_uuid`
  HAVING COUNT(DISTINCT `organization_id`, `tenant_id`) = 1
) AS r ON r.`call_uuid` = t.`call_uuid`
SET
  t.`organization_id` = r.`organization_id`,
  t.`tenant_id` = r.`tenant_id`,
  t.`claim_generation` = r.`claim_generation`,
  t.`call_source` = 'fastcall_outbound'
WHERE t.`organization_id` IS NULL
  AND t.`tenant_id` IS NULL;
