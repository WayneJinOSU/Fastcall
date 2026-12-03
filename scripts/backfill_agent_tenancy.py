import argparse
import os

from sqlalchemy import create_engine, text


def backfill_agent_tenancy(fastcall_engine, agent_engine, apply=False, batch_size=1000):
    scanned = 0
    matched = 0
    last_call_id = ""
    while True:
        with fastcall_engine.connect() as connection:
            calls = connection.execute(text("""
                SELECT c.id, c.organization_id, c.tenant_id, c.robot_version_id, t.robot_app_id
                FROM outbound_call AS c
                JOIN outbound_task AS t ON t.id = c.task_id
                WHERE c.id > :last_call_id
                ORDER BY c.id
                LIMIT :batch_size
            """), {"last_call_id": last_call_id, "batch_size": batch_size}).mappings().all()
        if not calls:
            break
        for call in calls:
            scanned += 1
            last_call_id = call["id"]
            if not call["robot_app_id"]:
                continue
            statement = text("""
                UPDATE call_record
                SET organization_id = :organization_id,
                    tenant_id = :tenant_id,
                    robot_app_id = :robot_app_id,
                    attribution_status = 'attributed'
                WHERE call_uuid = :call_id
                  AND call_source = 'fastcall_outbound'
                  AND attribution_status = 'legacy_unassigned'
                  AND organization_id IS NULL
                  AND tenant_id IS NULL
                  AND robot_app_id IS NULL
                  AND (robot_version_id IS NULL OR robot_version_id = :robot_version_id)
            """)
            params = dict(call)
            params["call_id"] = call["id"]
            if apply:
                with agent_engine.begin() as connection:
                    result = connection.execute(statement, params)
                    matched += max(result.rowcount or 0, 0)
            else:
                with agent_engine.connect() as connection:
                    count = connection.execute(text("""
                        SELECT COUNT(*) FROM call_record
                        WHERE call_uuid = :call_id
                          AND call_source = 'fastcall_outbound'
                          AND attribution_status = 'legacy_unassigned'
                          AND organization_id IS NULL
                          AND tenant_id IS NULL
                          AND robot_app_id IS NULL
                          AND (robot_version_id IS NULL OR robot_version_id = :robot_version_id)
                    """), params).scalar_one()
                    matched += count
    return {"scanned_calls": scanned, "matched_records": matched, "applied": apply}


def main():
    parser = argparse.ArgumentParser(description="Backfill Agent Tenant ownership from Fast-Call facts")
    parser.add_argument("--apply", action="store_true", help="Commit changes; default is dry-run")
    args = parser.parse_args()
    fastcall_url = os.environ["FASTCALL_DATABASE_URL"]
    agent_url = os.environ["AGENT_DATABASE_URL"]
    fastcall_engine = create_engine(fastcall_url)
    agent_engine = create_engine(agent_url)
    try:
        print(backfill_agent_tenancy(fastcall_engine, agent_engine, apply=args.apply))
    finally:
        fastcall_engine.dispose()
        agent_engine.dispose()


if __name__ == "__main__":
    main()
