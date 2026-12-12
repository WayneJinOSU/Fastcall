import asyncio
import json
import re
from urllib.parse import urlsplit, urlunsplit


class ESLError(RuntimeError):
    pass


class ESLConnection:
    def __init__(self, host, port, password, command_timeout=10):
        self.host = host
        self.port = port
        self.password = password
        self.command_timeout = command_timeout
        self.reader = None
        self.writer = None
        self.command_lock = asyncio.Lock()

    async def connect(self):
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        response = await self.read_message()
        if response.get("Content-Type") != "auth/request":
            raise ESLError("FreeSWITCH did not request authentication")
        self.writer.write(f"auth {self.password}\r\n\r\n".encode("utf-8"))
        await self.writer.drain()
        response = await self.read_message()
        if not response.get("Reply-Text", "").startswith("+OK"):
            raise ESLError("FreeSWITCH ESL authentication failed")

    async def close(self):
        writer = self.writer
        self.reader = self.writer = None
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1)
            except (asyncio.TimeoutError, OSError):
                pass

    async def read_message(self):
        headers = {}
        while True:
            line = await self.reader.readline()
            if not line:
                raise ESLError("FreeSWITCH ESL connection closed")
            if line in (b"\r\n", b"\n"):
                break
            key, separator, value = line.decode("utf-8", "replace").partition(":")
            if separator:
                headers[key.strip()] = value.strip()
        length = int(headers.get("Content-Length", "0"))
        if length:
            body = (await self.reader.readexactly(length)).decode("utf-8", "replace")
            headers["_body"] = body
            for line in body.splitlines():
                key, separator, value = line.partition(":")
                if separator:
                    headers.setdefault(key.strip(), value.strip())
        return headers

    async def command(self, command):
        async with self.command_lock:
            try:
                return await asyncio.wait_for(
                    self._command(command), timeout=self.command_timeout
                )
            except (
                asyncio.TimeoutError,
                asyncio.CancelledError,
                ESLError,
                OSError,
                EOFError,
                ValueError,
            ):
                await self.close()
                raise

    async def _command(self, command):
        if self.writer is None:
            await self.connect()
        self.writer.write(command.encode("utf-8") + b"\r\n\r\n")
        await self.writer.drain()
        response = await self.read_message()
        if "_body" in response and "Reply-Text" not in response:
            response["Reply-Text"] = response["_body"]
        return response


class FreeSwitchESL:
    def __init__(
        self, host, port, password, gateway, media_ws_url, dial_mode="gateway",
        media_token="", sip_register=True, production=False, echo_cancel_tail_samples=1600,
    ):
        self.commands = ESLConnection(host, port, password)
        self.gateway = gateway
        self.media_ws_url = media_ws_url
        self.dial_mode = dial_mode
        self.media_token = media_token
        self.sip_register = sip_register
        self.production = production
        self.echo_cancel_tail_samples = echo_cancel_tail_samples

    async def health_check(self, capability=None):
        response = await self.commands.command("api status")
        if "_body" not in response:
            raise ESLError("FreeSWITCH status response was empty")
        await self._require_module("mod_audio_stream")
        if capability == "sip":
            await self._sip_health()
        elif capability is not None:
            raise ValueError(f"Unknown FreeSWITCH capability: {capability}")
        return True

    async def _require_module(self, module):
        response = await self.commands.command(f"api module_exists {module}")
        if response.get("Reply-Text", "").strip().lower() != "true":
            raise ESLError(f"FreeSWITCH module is unavailable: {module}")

    async def _is_registered(self, callee):
        user = callee.lstrip("+")
        response = await self.commands.command(
            f"api sofia status profile external reg {user}"
        )
        reply = response.get("Reply-Text", "")
        return "Auth-User" in reply and user in reply

    async def _sip_health(self):
        await self._require_module("mod_sofia")
        if not self.gateway:
            return
        if not re.fullmatch(r"[A-Za-z0-9_-]+", self.gateway):
            raise ESLError("FreeSWITCH SIP gateway name is invalid")
        response = await self.commands.command(f"api sofia status gateway {self.gateway}")
        reply = response.get("Reply-Text", "")
        if "Proxy" not in reply:
            raise ESLError("FreeSWITCH SIP gateway is unavailable")
        if self.sip_register and not re.search(r"(?im)^\s*State(?:\s*:|\s)\s*REGED\s*$", reply):
            raise ESLError("FreeSWITCH SIP gateway is not registered")

    async def check_telephony_capability(self):
        connection = ESLConnection(
            self.commands.host, self.commands.port, self.commands.password,
            command_timeout=self.commands.command_timeout,
        )
        try:
            await connection.connect()
            for module in ("mod_audio_stream", "mod_sofia"):
                response = await connection.command(f"api module_exists {module}")
                if response.get("Reply-Text", "").strip().lower() != "true":
                    raise ESLError(f"FreeSWITCH module is unavailable: {module}")
            return True
        finally:
            await connection.close()

    async def probe_gateway(self, gateway, sip_register=True):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", gateway):
            raise ESLError("FreeSWITCH SIP gateway name is invalid")
        connection = ESLConnection(
            self.commands.host, self.commands.port, self.commands.password,
            command_timeout=self.commands.command_timeout,
        )
        try:
            await connection.connect()
            response = await connection.command(f"api sofia status gateway {gateway}")
            reply = response.get("Reply-Text", "")
            if "Proxy" not in reply:
                raise ESLError("FreeSWITCH SIP gateway is unavailable")
            registered = bool(re.search(r"(?im)^\s*State(?:\s*:|\s)\s*REGED\s*$", reply))
            if sip_register and not registered:
                raise ESLError("FreeSWITCH SIP gateway is not registered")
            return {
                "registration_state": (
                    "reged" if registered else "unregistered" if sip_register else "not_applicable"
                )
            }
        finally:
            await connection.close()

    async def kill_gateway(self, gateway):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", gateway):
            raise ESLError("FreeSWITCH SIP gateway name is invalid")
        response = await self.commands.command(
            f"api sofia profile external killgw {gateway}"
        )
        reply = response.get("Reply-Text", "")
        if not reply.startswith("+OK") and "no such gateway" not in reply.lower():
            raise ESLError(reply or "Unable to kill SIP gateway")

    async def rescan_external(self):
        response = await self.commands.command("api sofia profile external rescan")
        if "+OK" not in response.get("Reply-Text", ""):
            raise ESLError("Unable to rescan FreeSWITCH external profile")

    async def instance_id(self):
        response = await self.commands.command("api eval ${core_uuid}")
        value = response.get("Reply-Text", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            raise ESLError("FreeSWITCH Core-UUID is unavailable")
        return value

    async def originate(
        self, call_id, origination_uuid, callee, task_id, contact_id, gateway=None
    ):
        if self.dial_mode not in {"gateway", "user"}:
            raise ESLError(f"Unsupported FreeSWITCH dial mode: {self.dial_mode}")
        values = [
            f"origination_uuid={origination_uuid}",
            f"fastcall_call_id={call_id}",
            f"fastcall_task_id={task_id}",
            f"fastcall_contact_id={contact_id}",
            "STREAM_PLAYBACK=true",
            "STREAM_BUFFER_SIZE=20",
            "send_silence_when_idle=-1",
        ]
        selected_gateway = gateway or self.gateway
        if self.production:
            if self.dial_mode != "gateway":
                raise ESLError("Production FreeSWITCH dial mode must be gateway")
            if not selected_gateway:
                raise ESLError("Production FreeSWITCH gateway is required")
            destination = f"sofia/gateway/{selected_gateway}/{callee}"
        elif self.dial_mode == "user":
            destination = f"user/{callee.lstrip('+')}"
        elif not selected_gateway or await self._is_registered(callee):
            destination = f"user/{callee.lstrip('+')}"
        else:
            destination = f"sofia/gateway/{selected_gateway}/{callee}"
        command = f"bgapi originate {{{','.join(values)}}}{destination} &park()"
        response = await self.commands.command(command)
        reply = response.get("Reply-Text", "")
        if not reply.startswith("+OK"):
            raise ESLError(reply or "originate was rejected")
        job_uuid = reply.split(":", 1)[1].strip() if ":" in reply else None
        return {"uuid": origination_uuid, "job_uuid": job_uuid}

    async def record_call(self, channel_uuid, call_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", channel_uuid or ""):
            raise ESLError("Invalid channel UUID for call recording")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", call_id or ""):
            raise ESLError("Invalid Call ID for call recording")
        path = f"/var/log/freeswitch/fastcall-{call_id}.wav"
        response = await self.commands.command(
            f"api uuid_record {channel_uuid} start {path}"
        )
        if not response.get("Reply-Text", "").startswith("+OK"):
            raise ESLError("Unable to start FreeSWITCH call recording")
        return path

    async def start_media(self, channel_uuid, call_id, claim_generation):
        if not self.media_token or any(char.isspace() for char in self.media_token):
            raise ESLError("A valid FreeSWITCH media token is required")
        headers = json.dumps(
            {"Authorization": f"Bearer {self.media_token}"}, separators=(",", ":")
        )
        header_response = await self.commands.command(
            f"api uuid_setvar {channel_uuid} STREAM_EXTRA_HEADERS {headers}"
        )
        if not header_response.get("Reply-Text", "").startswith("+OK"):
            raise ESLError("Unable to set FreeSWITCH media authentication")
        if self.echo_cancel_tail_samples > 0:
            echo_response = await self.commands.command(
                f"api uuid_preprocess {channel_uuid} "
                f"r_echo_cancel={self.echo_cancel_tail_samples}"
            )
            if not echo_response.get("Reply-Text", "").startswith("+OK"):
                raise ESLError("Unable to enable FreeSWITCH echo cancellation")
        metadata = json.dumps({
            "call_id": call_id,
            "claim_generation": claim_generation,
            "direction": "caller",
        }, separators=(",", ":"))
        parsed = urlsplit(self.media_ws_url)
        url = urlunsplit((
            parsed.scheme, parsed.netloc, f"{parsed.path.rstrip('/')}/{call_id}",
            "", "",
        ))
        response = await self.commands.command(
            f"api uuid_audio_stream {channel_uuid} start {url} mono 8k {metadata}"
        )
        if not response.get("Reply-Text", "").startswith("+OK"):
            raise ESLError("Unable to start FreeSWITCH audio stream")

    async def stop_media(self, channel_uuid):
        response = await self.commands.command(f"api uuid_audio_stream {channel_uuid} stop")
        reply = response.get("Reply-Text", "")
        if not reply.startswith("+OK") and "not found" not in reply.lower():
            if not await self.channel_exists(channel_uuid):
                return
            raise ESLError("Unable to stop FreeSWITCH audio stream")

    async def listen_events(self, callback):
        events = ESLConnection(
            self.commands.host, self.commands.port, self.commands.password
        )
        try:
            await events.connect()
            await events.command(
                "event plain CHANNEL_CREATE CHANNEL_PROGRESS CHANNEL_PROGRESS_MEDIA CHANNEL_ANSWER "
                "CHANNEL_DESTROY CHANNEL_HANGUP_COMPLETE"
            )
            while True:
                message = await events.read_message()
                if "Event-Name" in message:
                    await callback(message)
        finally:
            await events.close()

    async def channel_exists(self, channel_uuid):
        if not channel_uuid:
            return False
        response = await self.commands.command(f"api uuid_exists {channel_uuid}")
        reply = response.get("Reply-Text", "").strip().lower()
        if reply in {"true", "+ok true"}:
            return True
        if reply in {"false", "+ok false"}:
            return False
        raise ESLError("Unable to verify FreeSWITCH channel state")

    async def kill_channel(self, channel_uuid, cause="NORMAL_CLEARING"):
        response = await self.commands.command(f"api uuid_kill {channel_uuid} {cause}")
        reply = response.get("Reply-Text", "")
        if not reply.startswith("+OK") and "no such channel" not in reply.lower():
            raise ESLError("Unable to kill FreeSWITCH channel")

    async def answer_channel(self, channel_uuid):
        response = await self.commands.command(f"api uuid_answer {channel_uuid}")
        if not response.get("Reply-Text", "").startswith("+OK"):
            raise ESLError("Unable to answer FreeSWITCH channel")
