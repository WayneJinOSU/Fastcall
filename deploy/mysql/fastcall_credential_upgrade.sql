-- One-shot upgrade for a Tenant-aware schema before copyable primary Tokens.
-- Back up first and run before starting the new application.
SET NAMES utf8mb4;

ALTER TABLE `api_credential`
  ADD COLUMN `token_ciphertext` blob DEFAULT NULL AFTER `created_by`,
  ADD COLUMN `token_key_version` varchar(64) DEFAULT NULL AFTER `token_ciphertext`,
  ADD COLUMN `token_suffix` varchar(8) DEFAULT NULL AFTER `token_key_version`,
  ADD COLUMN `active_main_tenant_id` varchar(40)
    GENERATED ALWAYS AS (case when `kind` = 'tenant' and `status` = 'active' then `tenant_id` else NULL end) STORED,
  ADD UNIQUE KEY `uq_api_credential_active_main` (`active_main_tenant_id`);
