import datetime

from fastcall_core.domain.errors import RobotConfigError


_TERMINAL_EVENTS = {"CHANNEL_HANGUP_COMPLETE", "CHANNEL_DESTROY"}


def _source_time(event):
    try:
        timestamp = int(event.payload_json["source_timestamp"])
        return datetime.datetime.fromtimestamp(
            timestamp / 1_000_000, datetime.timezone.utc
        ).replace(tzinfo=None)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


class CommunicationFactProjector:
    def __init__(self, uow):
        self.uow = uow

    def execute(self, event_id, commit=True):
        event = self.uow.communication_facts.get_event("freeswitch", event_id)
        if event is None:
            return False
        return self._rebuild(event.call_id, current_event_id=event.id, commit=commit)

    def rebuild(self, call_id, commit=True):
        return self._rebuild(call_id, current_event_id=None, commit=commit)

    def mark_exception(self, call_id, commit=True):
        call = self.uow.calls.get_for_update(call_id)
        if call is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        if call.communication_fact_status == "exception":
            return False
        self.uow.communication_facts.update_projection(
            call.id, call.communication_fact_version,
            {"communication_fact_status": "exception"},
        )
        if commit:
            self.uow.commit()
        return True

    def _rebuild(self, call_id, current_event_id, commit):
        call = self.uow.calls.get_for_update(call_id)
        if call is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        if call.communication_fact_status == "exception":
            return False
        events = self.uow.communication_facts.list_channel_events(
            call_id, current_event_id=current_event_id
        )
        values = self._projection(call, events)
        values = {
            key: value for key, value in values.items()
            if getattr(call, key) != value
        }
        if values:
            self.uow.communication_facts.update_projection(
                call.id, call.communication_fact_version, values
            )
        if commit:
            self.uow.commit()
        return bool(values)

    @staticmethod
    def _projection(call, events):
        if not events:
            return {}
        started_at = None
        hangup_complete_at = None
        destroy_at = None
        channel_uuid = None
        line_attempt_at = None
        answer_observed = False
        missing_source_time = False
        for event in events:
            event_channel = event.payload_json.get("channel_uuid")
            if (
                not event_channel
                or event.payload_json.get("origination_uuid") != call.origination_uuid
                or (call.freeswitch_uuid and call.freeswitch_uuid != event_channel)
                or (channel_uuid and channel_uuid != event_channel)
                or (call.communication_channel_uuid
                    and call.communication_channel_uuid != event_channel)
            ):
                return {"communication_fact_status": "exception"}
            channel_uuid = event_channel
            if event.event_type == "CHANNEL_ANSWER":
                answer_observed = True
            occurred_at = _source_time(event)
            if occurred_at is None:
                missing_source_time = True
                continue
            if event.event_type in {
                "CHANNEL_CREATE", "CHANNEL_PROGRESS", "CHANNEL_PROGRESS_MEDIA",
                "CHANNEL_ANSWER", "CHANNEL_HANGUP_COMPLETE", "CHANNEL_DESTROY",
            }:
                line_attempt_at = min(line_attempt_at or occurred_at, occurred_at)
            if event.event_type == "CHANNEL_ANSWER":
                started_at = min(started_at or occurred_at, occurred_at)
            elif event.event_type == "CHANNEL_HANGUP_COMPLETE":
                hangup_complete_at = min(hangup_complete_at or occurred_at, occurred_at)
            elif event.event_type == "CHANNEL_DESTROY":
                destroy_at = min(destroy_at or occurred_at, occurred_at)

        ended_at = hangup_complete_at or destroy_at
        status = "partial"
        if started_at is not None and ended_at is not None:
            status = "ready" if ended_at >= started_at else "exception"
        if status != "ready" and missing_source_time:
            status = "fact_pending"
        return {
            "communication_started_at": started_at,
            "communication_ended_at": ended_at,
            "communication_channel_uuid": channel_uuid,
            "line_attempt_at": line_attempt_at,
            "unanswered_confirmed_at": ended_at if not answer_observed else None,
            "communication_fact_status": status,
        }
