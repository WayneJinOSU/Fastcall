#!/usr/bin/env bash
set -euo pipefail

mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" <<'SQL'
CREATE DATABASE IF NOT EXISTS fastcall;
CREATE DATABASE IF NOT EXISTS fastcall_agent;
SQL

mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" fastcall < /init-schemas/fastcall_current_schema.sql
mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" fastcall_agent < /init-schemas/agent_current_schema.sql
