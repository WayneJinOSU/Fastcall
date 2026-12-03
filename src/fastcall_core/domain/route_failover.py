from fastcall_core.domain.calls import CallStatus


TECHNICAL_HANGUP_CAUSES = frozenset({
    "NETWORK_OUT_OF_ORDER",
    "NORMAL_TEMPORARY_FAILURE",
    "SERVICE_UNAVAILABLE",
    "SWITCH_CONGESTION",
    "GATEWAY_DOWN",
})
TECHNICAL_SIP_STATUSES = frozenset({"502", "503", "504"})


def technical_failure_reason(raw_hangup_cause, raw_sip_status):
    if raw_hangup_cause in TECHNICAL_HANGUP_CAUSES:
        return raw_hangup_cause
    if raw_sip_status in TECHNICAL_SIP_STATUSES:
        return f"SIP_{raw_sip_status}"
    return None


def route_failover_reason(call, raw_hangup_cause, raw_sip_status):
    if (
        call.route_attempt_no != 1
        or call.answered_at is not None
        or call.status not in {CallStatus.DIALING.value, CallStatus.RINGING.value}
        or call.trunk_id is None
    ):
        return None
    return technical_failure_reason(raw_hangup_cause, raw_sip_status)
