from pathlib import Path
import tempfile
import unittest
import wave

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
