import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, text

from collection_agents.infra.paths import DATA_DIR
from collection_agents.metrics.collector import CallMetricsCollector
from tests.unit.agent_test_schema import TEST_SCHEMA_DDL


class TechnicalMetricsTests(unittest.TestCase):
    def test_record_contains_only_technical_fields_and_no_secrets(self):
        collector = CallMetricsCollector(
            call_uuid="call-1",
            robot_code="robot-1",
            robot_version_id=None,
            bot_mode="standard",
            task_start_time=datetime.datetime.now(),
            asr_info={"provider": "deepgram", "model": "nova-2", "api_key": "secret"},
            llm_info={
                "provider": "deepseek",
                "model": "deepseek-flash",
                "api_key": "secret",
                "prompt": "customer data",
            },
            tts_info={"provider": "cartesia", "model": "sonic-2", "api_key": "secret"},
        )

        record = collector.to_dict()
        self.assertEqual(record["llm_model_name"], "deepseek-flash")
        self.assertIsNone(record["robot_version_id"])
        self.assertNotIn("business_id", record)
        self.assertNotIn("work_order_id", record)
        self.assertNotIn("llm_param", record)
        self.assertNotIn("llm_prompt", record)
        self.assertNotIn("secret", str(record))
        self.assertNotIn("customer data", str(record))

    def test_collector_inserts_technical_record(self):
        collector = CallMetricsCollector(
            call_uuid="call-insert",
            robot_code="robot-1",
            bot_mode="standard",
            task_start_time=datetime.datetime.now(),
            asr_info={"provider": "deepgram", "model": "nova-2"},
            llm_info={"provider": "deepseek", "model": "deepseek-flash"},
            tts_info={"provider": "cartesia", "model": "sonic-2"},
        )
        collector.finalize(datetime.datetime.now())

        with tempfile.TemporaryDirectory(dir=DATA_DIR) as directory:
            engine = create_engine(f"sqlite:///{Path(directory) / 'insert.db'}")
            with engine.begin() as conn:
                for ddl in TEST_SCHEMA_DDL:
                    conn.execute(text(ddl))
                with patch("collection_agents.metrics.collector.MysqlClient.execute") as execute:
                    collector.save_to_db()
                sql, params = execute.call_args.args
                conn.execute(sql, params)

                record = conn.execute(text(
                    "SELECT call_uuid, bot_mode, llm_model_name, created_at FROM call_record"
                )).one()
                self.assertEqual(record.call_uuid, "call-insert")
                self.assertEqual(record.bot_mode, "standard")
                self.assertEqual(record.llm_model_name, "deepseek-flash")
                self.assertIsNotNone(record.created_at)


if __name__ == "__main__":
    unittest.main()
