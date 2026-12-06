"""催收纪要与通话收尾落库（开源版：全部本地处理，不外发任何回调）。

- 对话提取在 collection_agents.notes.transcripts
- 分析工作流（LangGraph / 本地引擎）在 collection_agents.notes.workflow
- 通话上下文落 call_transcript 表；分析结果落 call_analysis 表
"""

import asyncio
import datetime
import json
import logging
import os

from collection_agents.notes import OpenRouterOpenAIClient, analyze_collection_dialogs
from collection_agents.notes.transcripts import (
    build_context_messages_with_timestamps,
    extract_dialogs,
    strip_harness_prompt_system_messages,
)
from collection_agents.infra.env import mode
from collection_agents.storage.call_data import save_call_analysis, save_call_transcript


def _transcript_scope(call_data):
    if not isinstance(call_data, dict) or not isinstance(call_data.get("data"), dict):
        return {}
    data = call_data["data"]
    organization_id = data.get("organization_id") or data.get("organizationId")
    tenant_id = data.get("tenant_id") or data.get("tenantId")
    generation = data.get("claimGeneration") or data.get("claim_generation")
    return {
        "organization_id": organization_id,
        "tenant_id": tenant_id,
        "claim_generation": generation,
        "call_source": data.get("callSource") or data.get("call_source") or (
            "fastcall_outbound" if organization_id and tenant_id and generation else None
        ),
    }


def _extract_note_request_data(call_data):
    if not isinstance(call_data, dict):
        return {}, {}

    if isinstance(call_data.get("data"), dict):
        config_data = call_data.get("data", {}) or {}
        variables = config_data.get("variables", {})
        variables = variables if isinstance(variables, dict) else {}
        return config_data, variables

    if isinstance(call_data.get("session_create"), dict):
        session_create = call_data.get("session_create", {}) or {}
        config = session_create.get("config", {})
        config = config if isinstance(config, dict) else {}
        variables = config.get("variables", {}) or {}
        variables = variables if isinstance(variables, dict) else {}
        return session_create, variables

    return {}, {}


def _extract_note_request_meta(call_data):
    config_data, variables = _extract_note_request_data(call_data)

    is_copilot = isinstance(call_data, dict) and isinstance(call_data.get("session_create"), dict)
    tenant_id_default = "100035" if is_copilot else ""
    call_uuid = ""
    if is_copilot:
        session_create = call_data.get("session_create", {}) or {}
        call_uuid = str(
            call_data.get("call_uuid")
            or session_create.get("callUUID")
            or session_create.get("call_uuid")
            or ""
        ).strip()
    else:
        call_uuid = str(config_data.get("callUUID", "")).strip()

    return {
        "config_data": config_data,
        "variables": variables,
        "tenant_id": variables.get("tenant_id", tenant_id_default),
        "work_order_id": variables.get("work_order_id", ""),
        "country": variables.get("country", "mexico"),
        "contact_time": variables.get("contact_time", ""),
        "call_uuid": call_uuid,
        "touch_way": variables.get("touchWay", "ai_agent" if not is_copilot else "ai_cooperation_task_rotation"),
    }


def _resolve_collection_note_engine() -> str:
    engine = os.getenv("COLLECTION_NOTE_ENGINE", "post_process").strip().lower()
    if engine in {"post_process", "local", "langgraph_openai", "langgraph_openrouter"}:
        return "post_process"
    logging.warning(
        "COLLECTION_NOTE_ENGINE=%r is no longer used for post-processing; using post_process gateway",
        engine,
    )
    return "post_process"


def _save_analysis_result(call_uuid, analysis_type, result, success):
    if not call_uuid:
        logging.warning("Skipping call_analysis save because call_uuid is empty")
        return
    try:
        save_call_analysis(
            call_uuid=call_uuid,
            analysis_type=analysis_type,
            result=result,
            status="success" if success else "failed",
            schema_version="1",
            analyzer_version="local-v1",
            error_message=None if success else "analysis failed; fallback payload returned",
        )
    except Exception as exc:
        logging.exception("Failed to save call_analysis: %s", exc)


async def _apply_local_collection_analysis(dialogs, language, final_payload, country="mexico", engine=None):
    try:
        llm_client = OpenRouterOpenAIClient.from_env()
        logging.info(
            "phone call reminder local analysis start: engine=%s country=%s language=%s dialogs_count=%d",
            engine,
            country,
            language,
            len(dialogs) if isinstance(dialogs, list) else -1,
        )
        logging.info(
            "phone call reminder llm_client type: %s",
            type(llm_client).__name__ if llm_client else None,
        )
        result = await analyze_collection_dialogs(
            dialogs=dialogs,
            language=language,
            country=country,
            llm_client=llm_client,
        )
    except Exception as exc:
        logging.exception(f"phone call reminder analysis failed: {exc}")
        logging.exception("Local collection note analysis failed; keeping existing payload unchanged.")
        return False

    logging.info(f"collection note analysis result: {result}")
    final_payload.update(result)
    return True


async def _build_collection_note(
    context,
    call_data,
    language,
    default_payload,
    note_type,
    skip_prompt_prefix=False,
):
    """本地生成催收纪要（原 _send_intelligent_note，开源版去掉 HTTP 外发）。

    纪要结果写入独立的 call_analysis 表，不再混入通话指标。
    """
    request_meta = _extract_note_request_meta(call_data)

    dialogs = extract_dialogs(context, user_speaker="user", skip_prompt_prefix=skip_prompt_prefix)
    final_payload = {
        **default_payload,
        "workOrderId": request_meta["work_order_id"],
        "contactTime": request_meta["contact_time"],
        "externalCallUuid": request_meta["call_uuid"],
    }
    if "touchWay" in final_payload:
        final_payload["touchWay"] = request_meta["touch_way"]

    engine = _resolve_collection_note_engine()
    logging.info(f"{note_type} engine selected: {engine}")

    local_success = True
    if note_type == "collection_notes":
        local_success = await _apply_local_collection_analysis(
            dialogs=dialogs,
            language=language,
            final_payload=final_payload,
            country=request_meta["country"],
            engine=engine,
        )
        if not local_success:
            logging.warning("Local collection workflow failed; using default collection note payload.")

        _save_analysis_result(
            call_uuid=request_meta["call_uuid"],
            analysis_type=note_type,
            result=final_payload,
            success=local_success,
        )
        try:
            from collection_agents.services.analysis_push import push_analysis_to_fastcall
            await push_analysis_to_fastcall(call_data, final_payload)
        except Exception as exc:
            logging.exception("Analysis push to Fastcall failed: %s", exc)

    return final_payload


async def intelligent_notes_distribution(context, call_data, locale):
    language = locale.split("-")[0].lower()
    if language == "fil":
        language = "tl"
    if language == "en":
        language = "English"
    elif language == "es":
        language = "Spanish"
    elif language == "tl":
        language = "Tagalog"
    elif language == "vi":
        language = "Vietnamese"
    else:
        language = "Spanish"

    _, variables = _extract_note_request_data(call_data)
    if not isinstance(variables, dict):
        variables = {}
    task_type = variables.get("task_type")
    if task_type == "marketing":
        return None, task_type
    note_result = await intelligent_collection_notes(context, call_data, language=language)
    return note_result, task_type


async def intelligent_collection_notes(context, call_data, language="Spanish"):
    return await _build_collection_note(
        context=context,
        call_data=call_data,
        language=language,
        default_payload={
            "repaymentWish": "no",
            "collectionResult": "no_other",
            "promiseRepayment": False,
            "promiseRepaymentTime": "",
            "repeatBorrowingWish": "low",
            "remark": "",
            "contactTarget": 1,
            "contactWay": "phone",
            "contactSuccess": True,
            "touchWay": "ai_agent",
        },
        note_type="collection_notes",
        skip_prompt_prefix=True,
    )


async def save_conversation(
    context,
    call_uuid=None,
    session=None,
    conversation_meta=None,
    call_data=None,
    metrics_collector=None,
    intent_label_override=None,
):
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H:%M:%S")
    filename = f"conversation_{timestamp}.json"
    logging.info(f"writing conversation to {filename}")
    if conversation_meta:
        logging.info(f"conversation_meta: {conversation_meta}")

    context_messages_with_ts = strip_harness_prompt_system_messages(
        build_context_messages_with_timestamps(context),
        metrics_collector,
    )
    logging.info(f"conversation_context: {json.dumps(context_messages_with_ts, indent=4, ensure_ascii=False)}")

    if mode != "local":
        try:
            transcript_meta = conversation_meta if isinstance(conversation_meta, dict) else {}
            save_call_transcript(
                call_uuid=call_uuid or "",
                messages=context_messages_with_ts,
                language=transcript_meta.get("language") or transcript_meta.get("locale") or "",
                **_transcript_scope(call_data),
            )
        except Exception as exc:
            logging.exception("Failed to save call_transcript: %s", exc)
        return

    try:
        with open(filename, "w") as file:
            json.dump(context_messages_with_ts, file, indent=2, ensure_ascii=False)
    except Exception as exc:
        logging.error(f"Error in save_conversation: {exc}")


async def persist_call_artifacts(
    *,
    context,
    call_data,
    call_uuid,
    locale,
    conversation_meta=None,
    metrics_collector=None,
):
    """Persist transcript and post-call analysis independently after hangup."""
    if context is None:
        logging.warning("Skipping post-call persistence because context is unavailable")
        return

    meta = dict(conversation_meta or {})
    meta.setdefault("language", locale or "")

    try:
        await save_conversation(
            context=context,
            call_uuid=call_uuid,
            conversation_meta=meta,
            call_data=call_data,
            metrics_collector=metrics_collector,
        )
    except Exception as exc:
        logging.exception("Post-call transcript persistence failed: %s", exc)

    try:
        await intelligent_notes_distribution(
            context=context,
            call_data=call_data,
            locale=locale or "",
        )
    except Exception as exc:
        logging.exception("Post-call analysis failed: %s", exc)


async def _test_openrouter_langgraph_real_api_collection_analysis():
    client = OpenRouterOpenAIClient.from_env()
    result = await analyze_collection_dialogs(
        dialogs=[
            {
                "speaker": "bot",
                "content": "Hola, llamo sobre tu préstamo vencido. ¿Puedes pagar hoy?",
            },
            {
                "speaker": "user",
                "content": "this is 1, 4, 8 ,7",
            },
        ],
        language="Spanish",
        country="mexico",
        now=datetime.datetime(2026, 5, 19, 10, 0, 0),
        llm_client=client,
    )
    print(result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(_test_openrouter_langgraph_real_api_collection_analysis())
