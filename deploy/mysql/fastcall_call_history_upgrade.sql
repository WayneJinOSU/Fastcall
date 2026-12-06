-- One-shot index for tenant-scoped Call history browsing.
SET NAMES utf8mb4;

ALTER TABLE `outbound_call`
  ADD KEY `ix_call_tenant_created_id` (`tenant_id`, `created_at`, `id`);
