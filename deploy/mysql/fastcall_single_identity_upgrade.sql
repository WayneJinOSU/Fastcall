-- Required one-shot upgrade for an existing Tenant-aware schema.
-- Stop all Console writes and old application instances before running this file.
SET NAMES utf8mb4;

DROP PROCEDURE IF EXISTS `fastcall_acquire_single_identity_lock`;
DELIMITER $$
CREATE PROCEDURE `fastcall_acquire_single_identity_lock`()
BEGIN
  IF GET_LOCK('fastcall_single_identity_upgrade', 0) = 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Another single identity upgrade is running';
  END IF;
END$$
DELIMITER ;
CALL `fastcall_acquire_single_identity_lock`();
DROP PROCEDURE `fastcall_acquire_single_identity_lock`;

DROP PROCEDURE IF EXISTS `fastcall_assert_single_identity`;
DELIMITER $$
CREATE PROCEDURE `fastcall_assert_single_identity`()
BEGIN
  IF EXISTS (
    SELECT `user_id` FROM `tenant_membership`
    WHERE `status` = 'active' GROUP BY `user_id` HAVING COUNT(*) > 1
  ) THEN
    SELECT `user_id`, `tenant_id`, `role`, `status`
    FROM `tenant_membership` WHERE `status` = 'active'
    ORDER BY `user_id`, `tenant_id`;
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Multiple active Tenant memberships require manual review';
  END IF;
  IF EXISTS (
    SELECT 1
    FROM `organization_membership` AS o
    JOIN `tenant_membership` AS t ON t.`user_id` = o.`user_id`
    WHERE o.`status` = 'active' AND o.`role` = 'owner' AND t.`status` = 'active'
  ) THEN
    SELECT o.`user_id`, o.`organization_id`, t.`tenant_id`, t.`role`, t.`status`
    FROM `organization_membership` AS o
    JOIN `tenant_membership` AS t ON t.`user_id` = o.`user_id`
    WHERE o.`status` = 'active' AND o.`role` = 'owner' AND t.`status` = 'active';
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Organization owner and Tenant member conflict requires manual review';
  END IF;
END$$
DELIMITER ;

CALL `fastcall_assert_single_identity`();

DROP PROCEDURE IF EXISTS `fastcall_apply_single_identity`;
DELIMITER $$
CREATE PROCEDURE `fastcall_apply_single_identity`()
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tenant_membership'
      AND COLUMN_NAME = 'active_user_id'
  ) THEN
    ALTER TABLE `tenant_membership`
      ADD COLUMN `active_user_id` varchar(40)
      GENERATED ALWAYS AS (case when `status` = 'active' then `user_id` else NULL end) STORED;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tenant_membership'
      AND INDEX_NAME = 'uq_tenant_membership_active_user'
  ) THEN
    ALTER TABLE `tenant_membership`
      ADD UNIQUE KEY `uq_tenant_membership_active_user` (`active_user_id`);
  END IF;
END$$
DELIMITER ;
CALL `fastcall_apply_single_identity`();
DROP PROCEDURE `fastcall_apply_single_identity`;

CALL `fastcall_assert_single_identity`();
DROP PROCEDURE `fastcall_assert_single_identity`;
SELECT RELEASE_LOCK('fastcall_single_identity_upgrade');
