ALTER TABLE `sip_trunk`
  ADD COLUMN `outbound_proxy` varchar(255) DEFAULT NULL AFTER `transport`,
  ADD COLUMN `auth_realm` varchar(255) DEFAULT NULL AFTER `outbound_proxy`,
  ADD COLUMN `from_domain` varchar(255) DEFAULT NULL AFTER `auth_realm`;
