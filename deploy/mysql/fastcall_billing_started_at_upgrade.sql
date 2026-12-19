-- Replace manual billing enablement and unused policy versions with a single start time.
SET NAMES utf8mb4;

ALTER TABLE `tenant`
  CHANGE COLUMN `billing_enabled_at` `billing_started_at` datetime(6) DEFAULT NULL;

UPDATE `tenant` AS t
JOIN (
  SELECT ranked.tenant_id, ranked.organization_id, ranked.effective_from, ranked.created_at
  FROM (
    SELECT
      r.tenant_id,
      r.organization_id,
      r.effective_from,
      r.created_at,
      ROW_NUMBER() OVER (
        PARTITION BY r.organization_id, r.tenant_id
        ORDER BY r.created_at, r.id
      ) AS rn
    FROM `billing_rate` AS r
  ) AS ranked
  WHERE ranked.rn = 1
) AS first_rate
  ON first_rate.organization_id = t.organization_id
 AND first_rate.tenant_id = t.id
SET t.billing_started_at = GREATEST(first_rate.effective_from, first_rate.created_at);

UPDATE `tenant` AS t
SET t.billing_started_at = (
  SELECT MIN(c.created_at)
  FROM `call_charge` AS c
  WHERE c.organization_id = t.organization_id
    AND c.tenant_id = t.id
)
WHERE t.billing_started_at IS NULL
  AND NOT EXISTS (
    SELECT 1
    FROM `billing_rate` AS r
    WHERE r.organization_id = t.organization_id
      AND r.tenant_id = t.id
  )
  AND EXISTS (
    SELECT 1
    FROM `call_charge` AS c
    WHERE c.organization_id = t.organization_id
      AND c.tenant_id = t.id
  );

ALTER TABLE `tenant`
  DROP COLUMN `billing_policy_version`;

ALTER TABLE `call_charge`
  DROP COLUMN `billing_policy_version`;
