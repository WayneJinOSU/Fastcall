#!/usr/bin/env python3
"""Run an evidence-producing acceptance call through a real FreeSWITCH Trunk."""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import wave
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.openapi_token import resolve_openapi_token


DEFAULT_ENV_FILE = ROOT / "deploy/.env.compose"
DEFAULT_EVIDENCE_DIR = ROOT / "artifacts/sip-acceptance"
SAFE_GATEWAY = re.compile(r"[A-Za-z0-9_-]+")
SAFE_TARGET = re.compile(r"\+?[0-9]{5,20}")
SAFE_CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
TERMINAL_CALL_STATUSES = {"succeeded", "failed", "cancelled"}
TERMINAL_TASK_STATUSES = {"completed", "cancelled", "failed"}

ESL_PROBE = r"""
import asyncio
import json
import os

from fastcall_adapter.infrastructure.gateways.esl import ESLConnection


async def main():
    commands = json.loads(os.environ["FASTCALL_ACCEPTANCE_COMMANDS"])
    connection = ESLConnection(
        os.environ.get("FASTCALL_ESL_HOST", "freeswitch"),
        int(os.environ.get("FASTCALL_ESL_PORT", "8021")),
        os.environ["FREESWITCH_ESL_PASSWORD"],
        command_timeout=120,
    )
    output = {}
    try:
        await connection.connect()
        for name, command in commands.items():
            try:
                response = await connection.command(command)
                output[name] = {
                    "ok": True,
                    "reply": response.get("Reply-Text", ""),
                }
            except Exception as error:
                output[name] = {
                    "ok": False,
                    "error": type(error).__name__,
                }
    finally:
        await connection.close()
    print(json.dumps(output, ensure_ascii=False))


asyncio.run(main())
"""


class AcceptanceError(RuntimeError):
    pass


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip().replace("$$", "$")
    return values


def mask_number(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return f"***{digits[-4:]}" if digits else "***"


def parse_fields(text: str) -> dict[str, str]:
    result = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            result[parts[0].rstrip(":")] = parts[1].strip()
            continue
        colon = re.match(r"^\s*([^:]+?):\s*(.+)$", line)
        if colon:
            result[colon.group(1).strip()] = colon.group(2).strip()
    return result


def gateway_state(text: str) -> dict[str, object]:
    fields = parse_fields(text)
    state = fields.get("State", "").upper()
    status = fields.get("Status", "").upper()
    return {
        "present": bool(fields.get("Name") and fields.get("Proxy")),
        "state": state,
        "status": status,
        "registered": state == "REGED",
        "proxy": fields.get("Proxy", ""),
    }


def _integer(value, default=0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def channel_snapshot(text: str) -> dict[str, object]:
    text = unquote(text)
    fields = parse_fields(text)

    def value(name: str, default=""):
        return fields.get(f"variable_{name}", fields.get(name, default))

    return {
        "callstate": fields.get(
            "Channel-Call-State", fields.get("Callstate", "")
        ).upper(),
        "answer_state": fields.get("Answer-State", "").upper(),
        "answered_epoch": _integer(
            value("answered", fields.get("Caller-Channel-Answered-Time")), 0
        ),
        "read_codec": value("read_codec", fields.get("Channel-Read-Codec-Name", "")),
        "write_codec": value("write_codec", fields.get("Channel-Write-Codec-Name", "")),
        "rtp_in_packets": _integer(value("rtp_audio_in_packet_count"), -1),
        "rtp_out_packets": _integer(value("rtp_audio_out_packet_count"), -1),
        "rtp_in_skipped": _integer(value("rtp_audio_in_skip_packet_count"), -1),
        "rtp_in_jitter_max": _integer(value("rtp_audio_in_jitter_max"), -1),
        "remote_media_ip": value(
            "remote_media_ip",
            value(
                "sip_remote_media_ip",
                value("sip_audio_media_ip", value("rtp_audio_in_media_ip")),
            ),
        ),
        "remote_media_port": _integer(
            value("remote_media_port", value("sip_remote_media_port")), -1
        ),
        "local_media_ip": value(
            "local_media_ip",
            value(
                "sip_local_media_ip",
                value("sip_media_ip", value("rtp_audio_out_media_ip")),
            ),
        ),
        "sip_call_id": value("sip_call_id"),
        "remote_user_agent": value("sip_user_agent"),
        "sdp_connection_ips": sorted(set(re.findall(
            r"c=IN IP[46]\s+([^\s\\,\r\n]+)", text
        ))),
    }


def answered(snapshot: dict[str, object]) -> bool:
    if snapshot["answer_state"]:
        return snapshot["answer_state"] == "ANSWERED"
    return snapshot["answered_epoch"] > 0 or snapshot["callstate"] == "ACTIVE"


def codec_available(text: str, codec: str) -> bool:
    aliases = {"PCMU": "ulaw", "PCMA": "alaw"}
    needle = aliases.get(codec.upper(), codec.lower())
    return needle in text.lower()


def build_originate_command(
    *, gateway: str, target: str, channel_uuid: str, codec: str, application: str,
    caller_id: str,
) -> str:
    if not SAFE_GATEWAY.fullmatch(gateway):
        raise AcceptanceError("Trunk gateway name contains unsafe characters")
    if not SAFE_TARGET.fullmatch(target):
        raise AcceptanceError("Target must be a 5-20 digit E.164-like number")
    if application not in {"echo", "park"}:
        raise AcceptanceError("Application must be echo or park")
    values = {
        "origination_uuid": channel_uuid,
        "absolute_codec_string": codec.upper(),
        "send_silence_when_idle": "-1",
        "ignore_early_media": "true",
        "origination_caller_id_number": caller_id,
        "origination_caller_id_name": "Fastcall",
    }
    variables = ",".join(f"{key}={value}" for key, value in values.items())
    command = application if application == "park" else "echo"
    return (
        f"originate {{{variables}}}"
        f"sofia/gateway/{gateway}/{target} &{command}()"
    )


def public_ip(url: str, timeout=10) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "fastcall-sip-acceptance/1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            value = response.read().decode("utf-8", "replace").strip()
    except (OSError, urllib.error.URLError) as error:
        raise AcceptanceError(f"Unable to read public egress IP: {error}") from error
    try:
        import ipaddress
        return str(ipaddress.ip_address(value))
    except ValueError as error:
        raise AcceptanceError("Public IP endpoint returned an invalid address") from error


def rtp_delta(before: dict[str, object], after: dict[str, object]) -> dict[str, int]:
    return {
        direction: _integer(after.get(f"rtp_{direction}_packets"), 0)
        - _integer(before.get(f"rtp_{direction}_packets"), 0)
        for direction in ("in", "out")
    }


def inspect_wav(path: Path) -> dict[str, object]:
    with wave.open(str(path), "rb") as audio:
        frame_count = audio.getnframes()
        sample_rate = audio.getframerate()
        channels = audio.getnchannels()
        sample_width = audio.getsampwidth()
        raw = audio.readframes(frame_count)
    duration = frame_count / sample_rate if sample_rate else 0
    if sample_width == 2 and raw:
        samples = memoryview(raw).cast("h")
        peak = max(abs(sample) for sample in samples)
        rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
    else:
        peak = 0
        rms = 0.0
    return {
        "duration_sec": round(duration, 3),
        "sample_rate": sample_rate,
        "channels": channels,
        "sample_width_bytes": sample_width,
        "peak_amplitude": peak,
        "rms_amplitude": round(rms, 2),
        "non_silent": peak >= 100 and rms >= 20,
    }


class DockerRuntime:
    def __init__(
        self, *, env: dict[str, str], freeswitch_container: str,
        adapter_container: str,
    ):
        for name, value in (
            ("FreeSWITCH container", freeswitch_container),
            ("Adapter container", adapter_container),
        ):
            if not SAFE_CONTAINER.fullmatch(value):
                raise AcceptanceError(f"{name} name is invalid")
        if not env.get("FREESWITCH_ESL_PASSWORD"):
            raise AcceptanceError("FREESWITCH_ESL_PASSWORD is missing from the deployment env")
        self.env = env
        self.freeswitch = freeswitch_container
        self.adapter = adapter_container

    def _docker(self, *arguments: str, input_text: str | None = None) -> str:
        process_env = os.environ.copy()
        process_env["FREESWITCH_ESL_PASSWORD"] = self.env["FREESWITCH_ESL_PASSWORD"]
        command = ["docker", *arguments]
        try:
            completed = subprocess.run(
                command,
                input=input_text,
                text=True,
                capture_output=True,
                check=True,
                env=process_env,
            )
        except FileNotFoundError as error:
            raise AcceptanceError("Docker CLI is not installed") from error
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or "").strip()
            raise AcceptanceError(
                f"Docker command failed ({' '.join(arguments[:3])}): {detail[-1000:]}"
            ) from error
        return completed.stdout

    def esl(self, commands: dict[str, str]) -> dict[str, dict[str, object]]:
        command_env = json.dumps(commands, ensure_ascii=False, separators=(",", ":"))
        output = self._docker(
            "exec", "-i",
            "-e", "FREESWITCH_ESL_PASSWORD",
            "-e", f"FASTCALL_ACCEPTANCE_COMMANDS={command_env}",
            self.adapter, "python", "-",
            input_text=ESL_PROBE,
        )
        try:
            result = json.loads(output)
        except json.JSONDecodeError as error:
            raise AcceptanceError("Adapter returned invalid ESL evidence") from error
        for name, value in result.items():
            if not value.get("ok"):
                raise AcceptanceError(
                    f"ESL command {name} failed: {value.get('error', 'unknown error')}"
                )
        return result

    def copy_from(self, source: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._docker("cp", f"{self.freeswitch}:{source}", str(destination))

    def remove_container_file(self, path: str) -> None:
        self._docker("exec", self.freeswitch, "rm", "-f", path)


def api_request(
    base_url: str, token: str, method: str, path: str, payload=None, timeout=15,
):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        raise AcceptanceError(
            f"Open API {method} {path} returned {error.code}: {detail}"
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise AcceptanceError(f"Open API {method} {path} failed: {error}") from error


def write_reports(evidence_dir: Path, report: dict[str, object]) -> tuple[Path, Path]:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    json_path = evidence_dir / "report.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    lines = [
        "# SIP Trunk Acceptance",
        "",
        f"- Started: `{report['started_at']}`",
        f"- Verdict: **{report['verdict']}**",
        f"- Target: `{report['target_masked']}`",
        f"- Gateway: `{report['gateway']}`",
        f"- Expected public IP: `{report.get('expected_public_ip', '')}`",
        f"- Observed public IP: `{report.get('observed_public_ip', '')}`",
        "",
        "## Gates",
        "",
        "| Gate | Result |",
        "|---|---|",
    ]
    for name, passed in report.get("gates", {}).items():
        lines.append(f"| {name} | {'PASS' if passed else 'FAIL'} |")
    baseline = report.get("baseline", {})
    if baseline:
        metrics = baseline.get("after", {})
        deltas = baseline.get("rtp_delta", {})
        lines.extend([
            "",
            "## Baseline call",
            "",
            f"- Channel: `{baseline.get('channel_uuid', '')}`",
            f"- Codec: `{metrics.get('read_codec', '')}` / `{metrics.get('write_codec', '')}`",
            f"- RTP packets received: `{metrics.get('rtp_in_packets', '')}` "
            f"(delta `{deltas.get('in', '')}`)",
            f"- RTP packets sent: `{metrics.get('rtp_out_packets', '')}` "
            f"(delta `{deltas.get('out', '')}`)",
            f"- Remote media: `{metrics.get('remote_media_ip', '')}:"
            f"{metrics.get('remote_media_port', '')}`",
            f"- SDP connection IPs: `{', '.join(metrics.get('sdp_connection_ips', []))}`",
            f"- Recording: `{baseline.get('recording', {}).get('path', '')}`",
            f"- Recording duration: `{baseline.get('recording', {}).get('duration_sec', '')}` sec",
        ])
    app_call = report.get("app_call", {})
    if app_call:
        lines.extend([
            "",
            "## Adapter + Agent call",
            "",
            f"- Task: `{app_call.get('task_id', '')}`",
            f"- Call: `{app_call.get('call_id', '')}`",
            f"- Trunk ID: `{app_call.get('trunk_id', '')}`",
            f"- Session ready: `{app_call.get('session_ready_at', '')}`",
            f"- Final status: `{app_call.get('final_status', '')}`",
            f"- Result: `{app_call.get('result_code', '')}`",
        ])
    lines.extend([
        "",
        "## Boundary",
        "",
        "A pass requires the real provider Gateway, a call to the provider test",
        "destination, ingress and egress RTP, audible recording, successful BYE",
        "cleanup, and an operator confirmation of two-way audio. Packet counters",
        "alone do not prove that the parties can understand each other.",
        "",
    ])
    markdown_path = evidence_dir / "report.md"
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, markdown_path


def run_baseline(
    runtime: DockerRuntime,
    *,
    gateway: str,
    target: str,
    hold_seconds: int,
    codec: str,
    application: str,
    caller_id: str,
    evidence_dir: Path,
) -> dict[str, object]:
    channel_uuid = str(uuid.uuid4())
    record_path = f"/tmp/fastcall-acceptance-{channel_uuid}.wav"
    local_record_path = evidence_dir / "baseline-audio.wav"
    started = False
    recording = False
    try:
        command = build_originate_command(
            gateway=gateway,
            target=target,
            channel_uuid=channel_uuid,
            codec=codec,
            application=application,
            caller_id=caller_id,
        )
        result = runtime.esl({"originate": f"api {command}"})["originate"]["reply"]
        if not str(result).startswith("+OK"):
            raise AcceptanceError(f"FreeSWITCH rejected originate: {result}")
        started = True

        answer_deadline = time.monotonic() + 90
        channel_seen = False
        after = {}
        while time.monotonic() < answer_deadline:
            response = runtime.esl({
                "exists": f"api uuid_exists {channel_uuid}",
            })
            if response["exists"]["reply"].strip().lower() != "true":
                if channel_seen:
                    raise AcceptanceError(
                        "Channel ended before it was answered; inspect FreeSWITCH log and CDR"
                    )
                time.sleep(1)
                continue
            channel_seen = True
            response = runtime.esl({"dump": f"api uuid_dump {channel_uuid}"})
            after = channel_snapshot(str(response["dump"]["reply"]))
            if answered(after):
                break
            time.sleep(1)
        else:
            raise AcceptanceError("Provider did not answer within 90 seconds")

        record = runtime.esl({
            "record": f"api uuid_record {channel_uuid} start {record_path}",
        })["record"]["reply"]
        if not str(record).startswith("+OK"):
            raise AcceptanceError(f"FreeSWITCH could not start recording: {record}")
        recording = True
        before = channel_snapshot(str(runtime.esl({
            "stats": f"api uuid_set_media_stats {channel_uuid}",
            "dump": f"api uuid_dump {channel_uuid}",
        })["dump"]["reply"]))

        print(
            "Baseline call is active. Keep it connected for "
            f"{hold_seconds} seconds and verify both parties hear each other.",
            flush=True,
        )
        time.sleep(hold_seconds)
        after = channel_snapshot(str(runtime.esl({
            "exists": f"api uuid_exists {channel_uuid}",
            "stats": f"api uuid_set_media_stats {channel_uuid}",
            "dump": f"api uuid_dump {channel_uuid}",
        })["dump"]["reply"]))
        deltas = rtp_delta(before, after)
        if deltas["in"] < 50 or deltas["out"] < 50:
            raise AcceptanceError(
                "RTP did not flow in both directions during the hold window "
                f"(in={deltas['in']}, out={deltas['out']})"
            )

        stop = runtime.esl({
            "stop": f"api uuid_record {channel_uuid} stop {record_path}",
            "hangup": f"api uuid_kill {channel_uuid} NORMAL_CLEARING",
        })
        recording = False
        if not str(stop["hangup"]["reply"]).startswith("+OK"):
            raise AcceptanceError(f"FreeSWITCH failed to hang up: {stop['hangup']['reply']}")

        cleanup_deadline = time.monotonic() + 15
        while time.monotonic() < cleanup_deadline:
            exists = runtime.esl({
                "exists": f"api uuid_exists {channel_uuid}",
            })["exists"]["reply"]
            if str(exists).strip().lower() != "true":
                break
            time.sleep(1)
        else:
            raise AcceptanceError("Channel remained active after the BYE/cleanup deadline")

        runtime.copy_from(record_path, local_record_path)
        recording_result = inspect_wav(local_record_path)
        if recording_result["duration_sec"] < max(5, hold_seconds - 10):
            raise AcceptanceError("Recorded audio is shorter than the active hold window")
        return {
            "channel_uuid": channel_uuid,
            "before": before,
            "after": after,
            "rtp_delta": deltas,
            "recording": {
                "path": str(local_record_path),
                **recording_result,
            },
            "hangup_cleanup": True,
        }
    finally:
        if started:
            try:
                if recording:
                    runtime.esl({
                        "stop": f"api uuid_record {channel_uuid} stop {record_path}",
                    })
                exists = runtime.esl({
                    "exists": f"api uuid_exists {channel_uuid}",
                })["exists"]["reply"]
                if str(exists).strip().lower() == "true":
                    runtime.esl({
                        "hangup": f"api uuid_kill {channel_uuid} NORMAL_CLEARING",
                    })
            except Exception:
                pass
        try:
            runtime.remove_container_file(record_path)
        except Exception:
            pass


def run_app_call(
    runtime: DockerRuntime,
    *,
    base_url: str,
    token: str,
    target: str,
    robot_code: str,
    conversation_seconds: int,
    customer_task_id: str | None,
    evidence_dir: Path,
    expected_trunk_id: str | None,
) -> dict[str, object]:
    unique = uuid.uuid4().hex[:16]
    customer_task_id = customer_task_id or f"sip-acceptance-{unique}"
    task = api_request(
        base_url, token, "PUT", f"/openapi/v1/outbound-tasks/{customer_task_id}",
        {
            "name": "SIP Trunk Acceptance",
            "robot_code": robot_code,
            "timezone": "Asia/Shanghai",
            "default_country_code": "1",
            "max_concurrent_calls": 1,
            "calls_per_minute": 1,
            "retry_policy": {
                "max_retries": 0,
                "retry_intervals_sec": [],
                "retry_on": [],
            },
        },
    )
    task_id = task["task_id"]
    final = None
    imported = api_request(
        base_url, token, "POST", f"/openapi/v1/outbound-tasks/{task_id}/contacts",
        {
            "contacts": [{
                "customer_contact_id": f"acceptance-{unique}",
                "phone": target,
                "variables": {},
            }],
        },
    )
    if not imported.get("accepted_contacts"):
        raise AcceptanceError(f"Acceptance contact was not accepted: {imported}")
    api_request(
        base_url, token, "POST", f"/openapi/v1/outbound-tasks/{task_id}/start",
        {"expected_state_version": task["state_version"]},
    )

    call = None
    channel_uuid = None
    record_path = None
    local_record_path = evidence_dir / "app-audio.wav"
    recording = False
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            calls = api_request(
                base_url, token, "GET", f"/openapi/v1/outbound-tasks/{task_id}/calls"
            ).get("items", [])
            if calls:
                call = calls[0]
                if call.get("answered_at"):
                    break
                if call.get("status") in TERMINAL_CALL_STATUSES:
                    raise AcceptanceError(
                        f"Application call ended before answer: {call.get('status')} "
                        f"{call.get('result_code') or ''}".rstrip()
                    )
            time.sleep(1)
        else:
            raise AcceptanceError("Application call was not answered within 90 seconds")

        if expected_trunk_id and call.get("trunk_id") != expected_trunk_id:
            raise AcceptanceError(
                f"Application call used trunk {call.get('trunk_id')}, "
                f"expected {expected_trunk_id}"
            )
        channel_uuid = call.get("freeswitch_uuid") or call.get("origination_uuid")
        if not channel_uuid:
            raise AcceptanceError("Answered application call has no FreeSWITCH channel UUID")
        record_path = f"/tmp/fastcall-acceptance-app-{channel_uuid}.wav"
        ready_deadline = time.monotonic() + 30
        while not call.get("session_ready_at") and time.monotonic() < ready_deadline:
            if call.get("status") in TERMINAL_CALL_STATUSES:
                raise AcceptanceError(
                    "Application call ended before Agent Session became ready: "
                    f"{call.get('result_code') or call.get('status')}"
                )
            time.sleep(1)
            calls = api_request(
                base_url, token, "GET", f"/openapi/v1/outbound-tasks/{task_id}/calls"
            ).get("items", [])
            if calls:
                call = calls[0]
        if not call.get("session_ready_at"):
            raise AcceptanceError("Agent Session did not become ready within 30 seconds")
        response = runtime.esl({
            "record": f"api uuid_record {channel_uuid} start {record_path}",
            "stats": f"api uuid_set_media_stats {channel_uuid}",
            "dump": f"api uuid_dump {channel_uuid}",
        })
        if not str(response["record"]["reply"]).startswith("+OK"):
            raise AcceptanceError("FreeSWITCH could not record the application call")
        recording = True
        before = channel_snapshot(str(response["dump"]["reply"]))
        print(
            "Application call is active. Speak with the Agent and verify two-way audio.",
            flush=True,
        )
        end = time.monotonic() + conversation_seconds
        while time.monotonic() < end:
            time.sleep(min(2, max(0, end - time.monotonic())))
        response = runtime.esl({
            "record": f"api uuid_record {channel_uuid} stop {record_path}",
            "stats": f"api uuid_set_media_stats {channel_uuid}",
            "dump": f"api uuid_dump {channel_uuid}",
        })
        recording = False
        after = channel_snapshot(str(response["dump"]["reply"]))
        runtime.esl({
            "hangup": f"api uuid_kill {channel_uuid} NORMAL_CLEARING",
        })
        runtime.copy_from(record_path, local_record_path)
        audio = inspect_wav(local_record_path)

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            calls = api_request(
                base_url, token, "GET", f"/openapi/v1/outbound-tasks/{task_id}/calls"
            ).get("items", [])
            if calls:
                final = calls[0]
                if final.get("status") in TERMINAL_CALL_STATUSES:
                    break
            time.sleep(1)
        if final is None:
            raise AcceptanceError("Application call disappeared from the Open API")
        return {
            "task_id": task_id,
            "call_id": final.get("call_id"),
            "trunk_id": final.get("trunk_id"),
            "before": before,
            "after": after,
            "rtp_delta": rtp_delta(before, after),
            "session_ready_at": final.get("session_ready_at"),
            "final_status": final.get("status"),
            "result_code": final.get("result_code"),
            "recording": {
                "path": str(local_record_path),
                **audio,
            },
        }
    finally:
        try:
            if recording:
                runtime.esl({
                    "stop": f"api uuid_record {channel_uuid} stop {record_path}",
                })
            if channel_uuid:
                exists = runtime.esl({
                    "exists": f"api uuid_exists {channel_uuid}",
                })["exists"]["reply"]
                if str(exists).strip().lower() == "true":
                    runtime.esl({
                        "hangup": f"api uuid_kill {channel_uuid} NORMAL_CLEARING",
                    })
        except Exception:
            pass
        try:
            if record_path:
                runtime.remove_container_file(record_path)
        except Exception:
            pass
        try:
            if final is None or final.get("status") not in TERMINAL_CALL_STATUSES:
                current_task = api_request(
                    base_url, token, "GET", f"/openapi/v1/outbound-tasks/{task_id}"
                )
                if current_task.get("status") not in TERMINAL_TASK_STATUSES:
                    api_request(
                        base_url, token, "POST",
                        f"/openapi/v1/outbound-tasks/{task_id}/cancel",
                        {
                            "expected_state_version": current_task["state_version"],
                            "hangup_active": True,
                        },
                    )
        except Exception:
            pass


def parse_arguments():
    parser = argparse.ArgumentParser(
        description=(
            "Execute a real-provider SIP Trunk acceptance call through the "
            "Fastcall FreeSWITCH deployment."
        )
    )
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    parser.add_argument("--gateway", required=True, help="FreeSWITCH Gateway name")
    parser.add_argument("--target", required=True, help="Provider test number in E.164 form")
    parser.add_argument(
        "--auth-mode", choices=("register", "ip"), required=True,
        help="Whether the provider Gateway must be in REGED state",
    )
    parser.add_argument("--codec", choices=("PCMU", "PCMA"), default="PCMU")
    parser.add_argument("--application", choices=("echo", "park"), default="echo")
    parser.add_argument("--caller-id", default="1000")
    parser.add_argument("--hold-seconds", type=int, default=300)
    parser.add_argument("--robot-code", help="Optional published Robot for Adapter + Agent E2E")
    parser.add_argument("--app-conversation-seconds", type=int, default=30)
    parser.add_argument("--expected-trunk-id", help="Optional Open API Call trunk_id assertion")
    parser.add_argument("--customer-task-id")
    parser.add_argument("--freeswitch-container", default="fastcall-freeswitch-1")
    parser.add_argument("--adapter-container", default="fastcall-adapter-1")
    parser.add_argument("--evidence-dir", type=Path, default=DEFAULT_EVIDENCE_DIR)
    parser.add_argument(
        "--public-ip-url", default="https://api.ipify.org",
        help="Endpoint used to determine the host's public egress IP",
    )
    parser.add_argument(
        "--operator-confirmed-two-way-audio", action="store_true",
        help="Set only after the operator actually hears both parties during the call",
    )
    parser.add_argument(
        "--execute", action="store_true",
        help="Place the real outbound call; without this flag the script only preflights",
    )
    arguments = parser.parse_args()
    if not SAFE_TARGET.fullmatch(arguments.target):
        parser.error("--target must contain 5-20 digits with an optional leading +")
    if not SAFE_GATEWAY.fullmatch(arguments.gateway):
        parser.error("--gateway contains unsafe characters")
    if arguments.hold_seconds <= 0:
        parser.error("--hold-seconds must be positive")
    if arguments.app_conversation_seconds <= 0:
        parser.error("--app-conversation-seconds must be positive")
    return arguments


def main():
    arguments = parse_arguments()
    if not arguments.env_file.is_file():
        raise AcceptanceError(f"Deployment env file is missing: {arguments.env_file}")
    env = read_env(arguments.env_file)
    runtime = DockerRuntime(
        env=env,
        freeswitch_container=arguments.freeswitch_container,
        adapter_container=arguments.adapter_container,
    )
    started_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    report: dict[str, object] = {
        "started_at": started_at,
        "target_masked": mask_number(arguments.target),
        "gateway": arguments.gateway,
        "auth_mode": arguments.auth_mode,
        "gates": {},
        "verdict": "PREFLIGHT_FAILED",
    }
    arguments.evidence_dir.mkdir(parents=True, exist_ok=True)

    try:
        responses = runtime.esl({
            "status": "api status",
            "gateway": f"api sofia status gateway {arguments.gateway}",
            "codecs": "api show codec",
        })
        status = responses["status"]
        gateway = responses["gateway"]
        codecs = responses["codecs"]
    except AcceptanceError as error:
        report["error"] = str(error)
        write_reports(arguments.evidence_dir, report)
        raise

    failures = []
    freeswitch_ready = "FreeSWITCH" in str(status["reply"])
    report["gates"]["freeswitch"] = freeswitch_ready
    if not freeswitch_ready:
        failures.append("FreeSWITCH status is not ready")

    gateway_evidence = gateway_state(str(gateway["reply"]))
    report["gateway_evidence"] = gateway_evidence
    gateway_ready = bool(gateway_evidence["present"])
    if arguments.auth_mode == "register":
        gateway_ready = gateway_ready and bool(gateway_evidence["registered"])
    report["gates"]["gateway"] = gateway_ready
    if not gateway_evidence["present"]:
        failures.append("Configured Gateway is not present in Sofia")
    elif arguments.auth_mode == "register" and not gateway_evidence["registered"]:
        failures.append(
            f"Gateway is not registered (state={gateway_evidence['state']})"
        )

    codec_text = str(codecs["reply"])
    g711_ready = all(
        codec_available(codec_text, codec) for codec in ("PCMU", "PCMA")
    )
    report["gates"]["g711"] = g711_ready
    if not g711_ready:
        failures.append("Required G.711 PCMU/PCMA codecs are unavailable")

    expected_ip = env.get("FREESWITCH_EXTERNAL_IP", "").strip()
    report["expected_public_ip"] = expected_ip
    try:
        observed_ip = public_ip(arguments.public_ip_url)
    except AcceptanceError as error:
        observed_ip = ""
        report["public_ip_error"] = str(error)
        failures.append(str(error))
    report["observed_public_ip"] = observed_ip
    public_ip_ready = bool(expected_ip and observed_ip and expected_ip == observed_ip)
    report["gates"]["public_ip"] = public_ip_ready
    if not expected_ip:
        failures.append("FREESWITCH_EXTERNAL_IP is not configured")
    elif observed_ip and expected_ip != observed_ip:
        failures.append(
            "FreeSWITCH external IP does not match the actual public egress IP: "
            f"{expected_ip} != {observed_ip}. NAT/SDP would advertise an unreachable address."
        )

    if failures:
        report["error"] = "; ".join(failures)
        write_reports(arguments.evidence_dir, report)
        raise AcceptanceError(report["error"])

    print(
        "Preflight passed: gateway, G.711 and public IP are consistent.",
        flush=True,
    )
    if not arguments.execute:
        report["verdict"] = "PREFLIGHT_ONLY"
        json_path, markdown_path = write_reports(arguments.evidence_dir, report)
        print(f"Preflight only. Evidence: {json_path} {markdown_path}")
        return 0

    try:
        baseline = run_baseline(
            runtime,
            gateway=arguments.gateway,
            target=arguments.target,
            hold_seconds=arguments.hold_seconds,
            codec=arguments.codec,
            application=arguments.application,
            caller_id=arguments.caller_id,
            evidence_dir=arguments.evidence_dir,
        )
        report["baseline"] = baseline
        report["gates"]["invite_answered"] = True
        report["gates"]["rtp_bidirectional"] = True
        report["gates"]["sdp_public_ip"] = (
            report["expected_public_ip"] in baseline["after"]["sdp_connection_ips"]
        )
        if not report["gates"]["sdp_public_ip"]:
            raise AcceptanceError(
                "No negotiated SDP connection address matches FREESWITCH_EXTERNAL_IP"
            )
        report["gates"]["recording_non_silent"] = baseline["recording"]["non_silent"]
        report["gates"]["bye_cleanup"] = True
        if not baseline["recording"]["non_silent"]:
            raise AcceptanceError(
                "Baseline recording is silent; speak during the call and rerun"
            )

        if arguments.robot_code:
            try:
                token = resolve_openapi_token(env)
            except RuntimeError as error:
                raise AcceptanceError(str(error)) from error
            base_url = f"http://localhost:{env.get('FASTCALL_HTTP_PORT', '8080')}"
            app_call = run_app_call(
                runtime,
                base_url=base_url,
                token=token,
                target=arguments.target,
                robot_code=arguments.robot_code,
                conversation_seconds=arguments.app_conversation_seconds,
                customer_task_id=arguments.customer_task_id,
                evidence_dir=arguments.evidence_dir,
                expected_trunk_id=arguments.expected_trunk_id,
            )
            report["app_call"] = app_call
            report["gates"]["adapter_agent_session"] = bool(app_call["session_ready_at"])
            report["gates"]["app_rtp_bidirectional"] = (
                app_call["rtp_delta"]["in"] >= 50
                and app_call["rtp_delta"]["out"] >= 50
            )
            report["gates"]["app_call_succeeded"] = app_call["final_status"] == "succeeded"
            report["gates"]["app_recording_non_silent"] = app_call["recording"]["non_silent"]

        technical_pass = all(report["gates"].values())
        complete = (
            arguments.hold_seconds >= 300
            and arguments.operator_confirmed_two_way_audio
            and bool(arguments.robot_code)
            and technical_pass
        )
        report["verdict"] = (
            "ACCEPTED" if complete else "PRELIMINARY_PASS" if technical_pass else "FAILED"
        )
        report["acceptance_boundary"] = {
            "hold_seconds_at_least_300": arguments.hold_seconds >= 300,
            "operator_confirmed_two_way_audio": arguments.operator_confirmed_two_way_audio,
            "adapter_agent_call_ran": bool(arguments.robot_code),
        }
        json_path, markdown_path = write_reports(arguments.evidence_dir, report)
        print(f"Verdict: {report['verdict']}")
        print(f"Evidence: {json_path} {markdown_path}")
        return 0 if technical_pass else 1
    except Exception:
        report["verdict"] = "FAILED"
        write_reports(arguments.evidence_dir, report)
        raise


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AcceptanceError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
