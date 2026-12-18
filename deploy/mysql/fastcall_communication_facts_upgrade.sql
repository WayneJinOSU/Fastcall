-- One-shot communication-time projection fields for tenant billing.
-- Apply before deploying the event projector and all Adapter Cells.
SET NAMES utf8mb4;

ALTER TABLE `outbound_call`
  ADD COLUMN `communication_started_at` datetime(6) DEFAULT NULL AFTER `duration_sec`,
  ADD COLUMN `communication_ended_at` datetime(6) DEFAULT NULL AFTER `communication_started_at`,
  ADD COLUMN `communication_channel_uuid` varchar(64) DEFAULT NULL AFTER `communication_ended_at`,
  ADD COLUMN `communication_fact_status` varchar(16) DEFAULT NULL AFTER `communication_channel_uuid`,
  ADD COLUMN `communication_fact_version` bigint NOT NULL DEFAULT 0 AFTER `communication_fact_status`,
  ADD KEY `ix_call_communication_fact` (`communication_fact_status`, `answered_at`, `id`);
