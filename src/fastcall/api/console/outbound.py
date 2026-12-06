from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import Field

import datetime
import json
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastcall.api.console.auth import (
    ConsoleSession, console_admin_write_session, console_session,
    console_operator_write_session,
)
from fastcall.api.dependencies import get_secret_codec, get_uow
from fastcall.api.requests import RequestModel
from fastcall.application.call_transcripts import CallTranscriptUseCase
from fastcall.application.contact_import import parse_contact_file, validate_contact_rows
from fastcall.application.outbound_queries import OutboundQueryUseCase
from fastcall.application.outbound_tasks import OutboundTasksUseCase
from fastcall.application.task_control import CancelTaskUseCase
from fastcall.application.webhook_delivery import ResetWebhookDeliveryUseCase
from fastcall_core.domain.errors import RobotConfigError


router = APIRouter(prefix="/console/api/v1")


class StateVersionRequest(RequestModel):
    expected_state_version: int = Field(ge=1)


class CancelRequest(StateVersionRequest):
    hangup_active: bool = True


def _tasks(uow, codec, request, scope):
    return OutboundTasksUseCase(
        uow, codec, request.app.state.phone_hmac,
        sip_enabled=request.app.state.settings.sip_enabled,
        scope=scope,
        require_webhook_credentials=request.app.state.settings.tenant_rbac_enabled,
    )


MAX_UPLOAD_BYTES = 5 * 1024 * 1024


async def _read_upload(file: UploadFile) -> bytes:
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise RobotConfigError("IMPORT_FILE_TOO_LARGE", "文件超过 5MB 上限")
    return content


def _published_app(uow, robot_code, tenant_id):
    app = uow.apps.get_by_code(robot_code, tenant_id)
    if app is None or not app.enabled:
        raise RobotConfigError("ROBOT_APP_NOT_FOUND", "Robot application not found or disabled")
    release = uow.releases.get(app.id)
    if release is None:
        raise RobotConfigError("ROBOT_NOT_PUBLISHED", "机器人尚未发布，不能创建外呼任务")
    version = uow.versions.get_by_id(release.robot_app_version_id)
    config = version.content_json if version else {}
    variables = [
        item for item in config.get("variables") or []
        if isinstance(item, dict) and item.get("key")
    ]
    return app, variables


def _parse_schedule(value, timezone):
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        raise RobotConfigError("INVALID_TASK_SCHEDULE", "时间格式无效，请使用带时区的 ISO 时间")
    if parsed.tzinfo is None:
        try:
            parsed = parsed.replace(tzinfo=ZoneInfo(timezone))
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            raise RobotConfigError("INVALID_TIMEZONE", "无效时区")
    return parsed


@router.post("/outbound-tasks/import-preview")
async def import_preview(
    request: Request,
    robot_code: str = Form(...),
    default_country_code: str = Form("86", pattern=r"^[0-9]{1,4}$"),
    file: UploadFile = File(...),
    uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_operator_write_session),
):
    _, variables = _published_app(uow, robot_code, session.tenant_id)
    content = await _read_upload(file)
    rows = parse_contact_file(file.filename, content)
    preview = validate_contact_rows(rows, variables, default_country_code)
    result = preview.as_dict()
    result["sample"] = [
        {
            "row": contact["row"],
            "phone_last4": contact["phone"][-4:],
            "customer_contact_id": contact["customer_contact_id"],
        }
        for contact in preview.contacts[:5]
    ]
    return result


@router.post("/outbound-tasks", status_code=201)
async def create_task(
    request: Request,
    name: str = Form(..., min_length=1, max_length=255),
    robot_code: str = Form(..., min_length=1, max_length=128),
    timezone: str = Form("Asia/Shanghai"),
    default_country_code: str = Form("86", pattern=r"^[0-9]{1,4}$"),
    scheduled_start_at: str | None = Form(None),
    scheduled_end_at: str | None = Form(None),
    retry_policy: str = Form('{"max_retries": 0, "retry_intervals_sec": [], "retry_on": []}'),
    file: UploadFile = File(...),
    uow=Depends(get_uow),
    codec=Depends(get_secret_codec),
    session: ConsoleSession = Depends(console_operator_write_session),
):
    app, variables = _published_app(uow, robot_code, session.tenant_id)
    name = name.strip()
    if not name:
        raise RobotConfigError("CONFIG_VALIDATION_FAILED", "任务名称不能为空")
    content = await _read_upload(file)
    rows = parse_contact_file(file.filename, content)
    preview = validate_contact_rows(rows, variables, default_country_code)
    if preview.errors:
        details = preview.as_dict()
        details["sample"] = [
            {
                "row": contact["row"],
                "phone_last4": contact["phone"][-4:],
                "customer_contact_id": contact["customer_contact_id"],
            }
            for contact in preview.contacts[:5]
        ]
        raise RobotConfigError("IMPORT_VALIDATION_FAILED", "导入校验失败", details=details)
    if not preview.contacts:
        raise RobotConfigError("IMPORT_FILE_EMPTY", "没有可导入的联系人")
    try:
        retry = json.loads(retry_policy)
    except json.JSONDecodeError:
        raise RobotConfigError("INVALID_RETRY_POLICY", "retry_policy 必须是 JSON 对象")
    if not isinstance(retry, dict):
        raise RobotConfigError("INVALID_RETRY_POLICY", "retry_policy 必须是 JSON 对象")
    data = {
        "name": name,
        "robot_code": robot_code,
        "timezone": timezone,
        "default_country_code": default_country_code,
        "scheduled_start_at": _parse_schedule(scheduled_start_at, timezone),
        "scheduled_end_at": _parse_schedule(scheduled_end_at, timezone),
        "calling_windows": [],
        "excluded_dates": [],
        "max_concurrent_calls": None,
        "calls_per_minute": None,
        "quota_mode": "app",
        "retry_policy": retry,
    }
    tasks = _tasks(uow, codec, request, session.scope)
    customer_task_id = f"console-{uuid.uuid4().hex}"
    items = [
        {
            "customer_contact_id": contact["customer_contact_id"] or f"row-{contact['row']}-{uuid.uuid4().hex[:8]}",
            "phone": contact["phone"],
            "variables": contact["variables"],
        }
        for contact in preview.contacts
    ]
    task, result = tasks.create_with_contacts(
        customer_task_id, data, items, created_by=session.actor, variable_definitions=variables
    )
    view = dict(task)
    view["imported_contacts"] = len(result["accepted_contacts"])
    view["duplicate_contacts"] = result["duplicate_contacts"]
    return view


@router.get("/outbound-tasks")
def list_tasks(
    status: str | None = None,
    robot_app_id: str | None = None,
    search: str | None = Query(default=None, max_length=255),
    cursor: str | None = None,
    limit: int = Query(20, ge=1, le=200),
    uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_session),
):
    return OutboundQueryUseCase(uow, session.scope).list_tasks(
        status, robot_app_id, search, cursor, limit
    )


@router.get("/outbound-tasks/{task_id}")
def get_task(task_id: str, uow=Depends(get_uow), session=Depends(console_session)):
    return OutboundQueryUseCase(uow, session.scope).get_console_task(task_id)


@router.get("/outbound-tasks/{task_id}/contacts")
def list_contacts(
    task_id: str,
    status: str | None = None,
    result_code: str | None = None,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    uow=Depends(get_uow),
    session=Depends(console_session),
):
    return OutboundQueryUseCase(uow, session.scope).list_contacts(
        task_id, status, result_code, cursor, limit
    )


@router.get("/outbound-tasks/{task_id}/calls")
def list_calls(
    task_id: str,
    status: str | None = None,
    result_code: str | None = None,
    contact_id: str | None = None,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    uow=Depends(get_uow),
    session=Depends(console_session),
):
    return OutboundQueryUseCase(uow, session.scope).list_console_calls(
        task_id, status, result_code, contact_id, cursor, limit
    )


@router.post("/outbound-tasks/{task_id}/start")
def start_task(
    task_id: str,
    data: StateVersionRequest,
    request: Request,
    uow=Depends(get_uow),
    codec=Depends(get_secret_codec),
    session=Depends(console_operator_write_session),
):
    task = _tasks(uow, codec, request, session.scope).start(task_id, data.expected_state_version)
    return OutboundQueryUseCase(uow, session.scope).get_console_task(task["task_id"])


@router.post("/outbound-tasks/{task_id}/pause")
def pause_task(
    task_id: str,
    data: StateVersionRequest,
    request: Request,
    uow=Depends(get_uow),
    codec=Depends(get_secret_codec),
    session=Depends(console_operator_write_session),
):
    task = _tasks(uow, codec, request, session.scope).pause(task_id, data.expected_state_version)
    return OutboundQueryUseCase(uow, session.scope).get_console_task(task["task_id"])


@router.post("/outbound-tasks/{task_id}/resume")
def resume_task(
    task_id: str,
    data: StateVersionRequest,
    request: Request,
    uow=Depends(get_uow),
    codec=Depends(get_secret_codec),
    session=Depends(console_operator_write_session),
):
    task = _tasks(uow, codec, request, session.scope).resume(task_id, data.expected_state_version)
    return OutboundQueryUseCase(uow, session.scope).get_console_task(task["task_id"])


@router.post("/outbound-tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    data: CancelRequest,
    request: Request,
    uow=Depends(get_uow),
    session=Depends(console_operator_write_session),
):
    task = await CancelTaskUseCase(
        uow, request.app.state.hangup_client, scope=session.scope
    ).execute(
        task_id, data.expected_state_version, data.hangup_active
    )
    return OutboundQueryUseCase(uow, session.scope).get_console_task(task["task_id"])


@router.get("/calls")
def browse_calls(
    call_id: str | None = Query(None, max_length=128),
    task_id: str | None = Query(None, max_length=40),
    status: str | None = Query(None, max_length=32),
    result_code: str | None = Query(None, max_length=64),
    start_at: str | None = None,
    end_at: str | None = None,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    uow=Depends(get_uow), session=Depends(console_session),
):
    return OutboundQueryUseCase(uow, session.scope).browse_calls(
        call_id, task_id, status, result_code, start_at, end_at, cursor, limit
    )


@router.get("/calls/{call_id}/transcripts")
async def get_call_transcripts(
    call_id: str, request: Request, uow=Depends(get_uow), session=Depends(console_session)
):
    result = await CallTranscriptUseCase(
        uow, request.app.state.agent_report_client, session.scope
    ).execute(call_id, session.actor, session.role)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/calls/{call_id}")
def get_call(call_id: str, uow=Depends(get_uow), session=Depends(console_session)):
    return OutboundQueryUseCase(uow, session.scope).get_console_call(call_id)


@router.post("/webhook-deliveries/{delivery_id}:reset")
def reset_webhook(
    delivery_id: str, uow=Depends(get_uow),
    session=Depends(console_admin_write_session),
):
    return ResetWebhookDeliveryUseCase(uow, scope=session.scope).execute(delivery_id)
