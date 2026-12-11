from pathlib import Path
import tempfile
import unittest
import wave
from unittest.mock import patch

from scripts import sip_trunk_acceptance as acceptance


class SipTrunkAcceptanceParsingTests(unittest.TestCase):
    def test_gateway_requires_registered_state_only_for_register_auth(self):
        fixture = (
            Path(__file__).parents[1]
            / "unit/fastcall_adapter/fixtures/sofia_gateway_status.txt"
        ).read_text()
        status = acceptance.gateway_state(fixture.replace("NOREG", "REGED"))
        self.assertTrue(status["present"])
        self.assertTrue(status["registered"])
        self.assertEqual(status["state"], "REGED")

    def test_channel_snapshot_reads_rtp_and_codec_evidence(self):
        snapshot = acceptance.channel_snapshot(
            "\n".join([
                "Channel-Call-State: ACTIVE",
                "Answer-State: answered",
                "Caller-Channel-Answered-Time: 1796990134775629",
                "Channel-Read-Codec-Name: PCMU",
                "Channel-Write-Codec-Name: PCMA",
                "variable_rtp_audio_in_packet_count: 100",
                "variable_rtp_audio_out_packet_count: 120",
                "variable_remote_media_ip: 203.0.113.10",
                "variable_remote_media_port: 40000",
                "variable_local_media_ip: 172.29.0.3",
                r"variable_rtp_local_sdp_str: v%3D0%0D%0Ac%3DIN%20IP4%20198.51.100.9%0D%0A",
            ])
        )
        self.assertTrue(acceptance.answered(snapshot))
        self.assertEqual(snapshot["rtp_in_packets"], 100)
        self.assertEqual(snapshot["rtp_out_packets"], 120)
        self.assertEqual(snapshot["read_codec"], "PCMU")
        self.assertEqual(snapshot["write_codec"], "PCMA")
        self.assertEqual(snapshot["remote_media_ip"], "203.0.113.10")
        self.assertEqual(snapshot["remote_media_port"], 40000)
        self.assertEqual(snapshot["local_media_ip"], "172.29.0.3")
        self.assertGreater(snapshot["answered_epoch"], 0)
        self.assertEqual(snapshot["sdp_connection_ips"], ["198.51.100.9"])

    def test_answer_state_overrides_active_channel_compatibility_fields(self):
        ringing = acceptance.channel_snapshot("\n".join([
            "Channel-Call-State: ACTIVE",
            "Answer-State: ringing",
            "Caller-Channel-Answered-Time: 0",
        ]))
        self.assertFalse(acceptance.answered(ringing))
        answered = acceptance.channel_snapshot("Answer-State: answered")
        self.assertTrue(acceptance.answered(answered))

    def test_rtp_delta_requires_both_directions(self):
        before = {"rtp_in_packets": 100, "rtp_out_packets": 100}
        after = {"rtp_in_packets": 200, "rtp_out_packets": 200}
        self.assertEqual(
            acceptance.rtp_delta(before, after),
            {"in": 100, "out": 100},
        )

    def test_originate_forces_offer_side_codec_and_echo_application(self):
        command = acceptance.build_originate_command(
            gateway="carrier", target="+12025550101",
            channel_uuid="00000000-0000-0000-0000-000000000001",
            codec="PCMU", application="echo", caller_id="1000",
        )
        self.assertIn("absolute_codec_string=PCMU", command)
        self.assertTrue(command.startswith("originate {"))
        self.assertIn("origination_caller_id_name=Fastcall}", command)
        self.assertIn("send_silence_when_idle=-1", command)
        self.assertIn("sofia/gateway/carrier/+12025550101 &echo()", command)
        self.assertNotIn(" &park()", command)

    def test_g711_codec_aliases_accept_freeswitch_names(self):
        output = "\n".join([
            "codec,G.711 alaw,CORE_PCM_MODULE",
            "codec,G.711 ulaw,CORE_PCM_MODULE",
        ])
        self.assertTrue(acceptance.codec_available(output, "PCMU"))
        self.assertTrue(acceptance.codec_available(output, "PCMA"))
        self.assertFalse(acceptance.codec_available(output, "G722"))

    def test_baseline_waits_for_bgapi_channel_to_become_visible(self):
        class Runtime:
            def __init__(self):
                self.answer_polls = 0
                self.media_stats_calls = 0
                self.stopped = False

            def esl(self, commands):
                if "stats" in commands:
                    self.media_stats_calls += 1
                    self.assert_stats_before_dump(commands)
                if "originate" in commands:
                    return {"originate": {"reply": "+OK"}}
                if "dump" in commands and "exists" not in commands and "record" not in commands:
                    return {"dump": {"reply": self.snapshot(100, 100)}}
                if "record" in commands:
                    return {"record": {"reply": "+OK"}, "dump": {"reply": self.snapshot(100, 100)}}
                if "stop" in commands:
                    self.stopped = True
                    return {
                        "stop": {"reply": "+OK"}, "hangup": {"reply": "+OK"},
                    }
                if "exists" in commands and "dump" in commands:
                    return {
                        "exists": {"reply": "true"}, "stats": {"reply": "+OK"},
                        "dump": {"reply": self.snapshot(200, 200)},
                    }
                if "exists" in commands:
                    if self.stopped:
                        return {"exists": {"reply": "false"}}
                    self.answer_polls += 1
                    return {"exists": {"reply": "false" if self.answer_polls == 1 else "true"}}
                return {"exists": {"reply": "false"}}

            @staticmethod
            def assert_stats_before_dump(commands):
                assert list(commands).index("stats") < list(commands).index("dump")

            @staticmethod
            def snapshot(incoming, outgoing):
                return (
                    "Channel-Call-State: ACTIVE\n"
                    "Answer-State: answered\n"
                    "Caller-Channel-Answered-Time: 1796990134775629\n"
                    f"variable_rtp_audio_in_packet_count: {incoming}\n"
                    f"variable_rtp_audio_out_packet_count: {outgoing}\n"
                )

            @staticmethod
            def copy_from(source, destination):
                with wave.open(str(destination), "wb") as audio:
                    audio.setnchannels(1)
                    audio.setsampwidth(2)
                    audio.setframerate(8000)
                    audio.writeframes(b"\x01\x00" * 40000)

            @staticmethod
            def remove_container_file(path):
                return None

        runtime = Runtime()
        with tempfile.TemporaryDirectory() as directory, patch(
            "scripts.sip_trunk_acceptance.time.sleep", return_value=None
        ):
            result = acceptance.run_baseline(
                runtime,
                gateway="carrier", target="+12025550101",
                hold_seconds=1, codec="PCMU", application="echo", caller_id="1000",
                evidence_dir=Path(directory),
            )
        self.assertTrue(result["hangup_cleanup"])
        self.assertGreaterEqual(runtime.answer_polls, 2)
        self.assertGreaterEqual(runtime.media_stats_calls, 2)
        self.assertEqual(result["rtp_delta"], {"in": 100, "out": 100})

    def test_app_call_refreshes_stats_before_both_rtp_measurements(self):
        state = {"terminal": False}
        task = {
            "task_id": "task-app", "state_version": 1,
        }
        call = {
            "call_id": "call-app", "trunk_id": "trunk-a", "origination_uuid": "channel-app",
            "status": "talking", "answered_at": "2026-12-11T10:00:01Z",
            "session_ready_at": "2026-12-11T10:00:02Z", "result_code": None,
        }

        def api_request(base_url, token, method, path, payload=None, timeout=15):
            if method == "PUT":
                return task
            if path.endswith("/contacts"):
                return {"accepted_contacts": 1}
            if path.endswith("/start"):
                return {}
            if method == "GET" and path.endswith("/calls"):
                current = dict(call)
                if state["terminal"]:
                    current.update(status="succeeded", result_code="USER_HANGUP")
                return {"items": [current]}
            raise AssertionError(path)

        class Runtime:
            def __init__(self):
                self.stats_calls = 0

            def esl(self, commands):
                result = {}
                if "record" in commands:
                    result["record"] = {"reply": "+OK"}
                if "stats" in commands:
                    self.stats_calls += 1
                    assert list(commands).index("stats") < list(commands).index("dump")
                    result["stats"] = {"reply": "+OK"}
                    count = 100 if self.stats_calls == 1 else 250
                    result["dump"] = {"reply": (
                        "Answer-State: answered\n"
                        f"variable_rtp_audio_in_packet_count: {count}\n"
                        f"variable_rtp_audio_out_packet_count: {count}\n"
                    )}
                if "hangup" in commands:
                    state["terminal"] = True
                    result["hangup"] = {"reply": "+OK"}
                if "exists" in commands:
                    result["exists"] = {"reply": "false"}
                return result

            @staticmethod
            def copy_from(source, destination):
                with wave.open(str(destination), "wb") as audio:
                    audio.setnchannels(1)
                    audio.setsampwidth(2)
                    audio.setframerate(8000)
                    audio.writeframes(b"\x01\x01" * 8000)

            @staticmethod
            def remove_container_file(path):
                return None

        runtime = Runtime()
        with tempfile.TemporaryDirectory() as directory, patch(
            "scripts.sip_trunk_acceptance.api_request", side_effect=api_request
        ), patch("scripts.sip_trunk_acceptance.time.sleep", return_value=None):
            result = acceptance.run_app_call(
                runtime, base_url="http://localhost:8080", token="token",
                target="+12025550101", robot_code="robot", conversation_seconds=1,
                customer_task_id="acceptance-app", evidence_dir=Path(directory),
                expected_trunk_id="trunk-a",
            )
        self.assertEqual(runtime.stats_calls, 2)
        self.assertEqual(result["rtp_delta"], {"in": 150, "out": 150})
        self.assertEqual(result["final_status"], "succeeded")
        self.assertTrue(result["recording"]["non_silent"])

    def test_wav_inspection_marks_silence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "silence.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8000)
                audio.writeframes(b"\0\0" * 8000)
            result = acceptance.inspect_wav(path)
        self.assertEqual(result["duration_sec"], 1.0)
        self.assertFalse(result["non_silent"])


if __name__ == "__main__":
    unittest.main()
