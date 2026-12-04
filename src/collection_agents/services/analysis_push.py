import asyncio
import logging
import os

import aiohttp


PUSH_ATTEMPTS = 3
SUMMARY_KEYS = ("summary", "tags", "intent", "label", "businessResult", "business_result")
MAX_FIELD_CHARS = 2000


def public_analysis(payload):
    result = {}
    for key in SUMMARY_KEYS:
        value = payload.get(key)
        if value is None:
            continue
        text = str(value)
        result["tags" if key in ("intent", "label") else key] = text[:MAX_FIELD_CHARS]
    return result


async def push_analysis_to_fastcall(call_data, payload):
    data = call_data.get("data", {})
    call_id = str(data.get("callUUID", "")).strip()
    generation = data.get("claimGeneration")
    token = os.getenv("FASTCALL_AGENT_TOKEN", "")
    if not call_id or generation is None or not token:
        return
    base = os.getenv("FASTCALL_ADAPTER_INTERNAL_URL", "http://adapter:8767").rstrip("/")
    body = {
        "business_result": payload.get("businessResult") or payload.get("business_result"),
        "analysis": public_analysis(payload),
        "claim_generation": generation,
        "analysis_id": f"analysis:{call_id}:{generation}",
        "version": 1,
        "has_valid_dialogue": bool(payload.get("has_valid_dialogue", True)),
    }
    for attempt in range(PUSH_ATTEMPTS):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{base}/internal/v1/calls/{call_id}/analysis",
                    json=body,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as response:
                    if 200 <= response.status < 300:
                        return
                    logging.warning(
                        "Analysis push to Fastcall returned HTTP %s (attempt %s)",
                        response.status, attempt + 1,
                    )
        except Exception as exc:
            logging.warning(
                "Analysis push to Fastcall failed (attempt %s): %s", attempt + 1, exc
            )
        await asyncio.sleep(2 ** attempt)
    logging.error("Analysis push to Fastcall exhausted retries for call %s", call_id)
