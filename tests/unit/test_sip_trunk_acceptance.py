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
                "Callstate: ACTIVE",
                "variable_answered: 1760000000",
                "variable_read_codec: PCMU",
                "variable_write_codec: PCMA",
                "variable_rtp_audio_in_packet_count: 100",
                "variable_rtp_audio_out_packet_count: 120",
                "variable_sip_remote_media_ip: 203.0.113.10",
                "variable_sip_remote_media_port: 40000",
                r"variable_sip_outgoing_sdp: v=0\r\nc=IN IP4 198.51.100.9\r\n",
            ])
        )
        self.assertTrue(acceptance.answered(snapshot))
        self.assertEqual(snapshot["rtp_in_packets"], 100)
        self.assertEqual(snapshot["rtp_out_packets"], 120)
        self.assertEqual(snapshot["read_codec"], "PCMU")
        self.assertEqual(snapshot["write_codec"], "PCMA")
        self.assertEqual(snapshot["remote_media_ip"], "203.0.113.10")
        self.assertEqual(snapshot["sdp_connection_ips"], ["198.51.100.9"])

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

            def esl(self, commands):
                if "originate" in commands:
                    return {"originate": {"reply": "+OK"}}
                if "dump" in commands and "exists" not in commands and "record" not in commands:
                    return {"dump": {"reply": self.snapshot(100, 100)}}
                if "record" in commands:
                    return {"record": {"reply": "+OK"}, "dump": {"reply": self.snapshot(100, 100)}}
                if "stop" in commands:
                    return {
                        "stop": {"reply": "+OK"}, "hangup": {"reply": "+OK"},
                    }
                if "exists" in commands and "dump" in commands:
                    self.answer_polls += 1
                    if self.answer_polls == 1:
                        return {"exists": {"reply": "false"}, "dump": {"reply": ""}}
                    return {"exists": {"reply": "true"}, "dump": {"reply": self.snapshot(200, 200)}}
                return {"exists": {"reply": "false"}}

            @staticmethod
            def snapshot(incoming, outgoing):
                return (
                    "Callstate: ACTIVE\n"
                    "variable_answered: 1760000000\n"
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
