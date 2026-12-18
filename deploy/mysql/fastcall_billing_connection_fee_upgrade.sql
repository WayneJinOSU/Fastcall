-- Add optional per-call connection fees to sales rates and charge snapshots.
SET NAMES utf8mb4;

ALTER TABLE `billing_rate`
  ADD COLUMN `connection_fee` decimal(18,6) NOT NULL DEFAULT 0 AFTER `unit_price_per_minute`;

ALTER TABLE `call_charge`
  ADD COLUMN `connection_fee` decimal(18,6) DEFAULT NULL AFTER `unit_price_per_minute`;
