from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from fastcall_core.domain.errors import RobotConfigError


STATUS_BY_CODE = {
    "UNAUTHORIZED": 401,
    "CONSOLE_UNAUTHORIZED": 401,
    "CONSOLE_CSRF_FAILED": 403,
    "CONSOLE_FORBIDDEN": 403,
    "LAST_OWNER": 409,
    "LAST_ACTIVE_TENANT": 409,
    "TENANT_IDENTITY_CONFLICT": 409,
    "NO_ACTIVE_TENANT": 403,
    "TENANT_NOT_FOUND": 404,
    "INVALID_TENANT_STATUS": 422,
    "USER_EXISTS": 409,
    "USER_NOT_FOUND": 404,
    "TENANT_MEMBERSHIP_NOT_FOUND": 404,
    "ORGANIZATION_OWNER_NOT_FOUND": 404,
    "TRUNK_NOT_FOUND": 404,
    "TRUNK_GRANT_NOT_FOUND": 404,
    "TRUNK_GRANT_EXISTS": 409,
    "TRUNK_CAPACITY_OVERALLOCATED": 409,
    "TRUNK_DESTINATION_LOCKED": 409,
    "CREDENTIAL_NOT_FOUND": 404,
    "WEBHOOK_SECRET_NOT_FOUND": 404,
    "WEBHOOK_DELIVERY_NOT_FOUND": 404,
    "TENANT_EXISTS": 409,
    "TENANT_MEMBERSHIP_EXISTS": 409,
    "CREDENTIAL_NOT_ACTIVE": 409,
    "PRIMARY_CREDENTIAL_EXISTS": 409,
    "PRIMARY_CREDENTIAL_REQUIRED": 409,
    "TOKEN_ROTATION_REQUIRED": 409,
    "USER_DISABLED": 409,
    "INVALID_ROLE": 422,
    "INVALID_STATUS": 422,
    "INVALID_EMAIL": 422,
    "INVALID_DISPLAY_NAME": 422,
    "INVALID_PASSWORD": 422,
    "LOGIN_RATE_LIMITED": 429,
    "ACTOR_REQUIRED": 400,
    "ROBOT_APP_NOT_FOUND": 404,
    "ROBOT_VERSION_NOT_FOUND": 404,
    "RESOLVE_FAILED": 404,
    "ROBOT_APP_EXISTS": 409,
    "APP_QUOTA_VERSION_CONFLICT": 409,
    "INVALID_APP_QUOTA": 422,
    "APP_QUOTA_REQUIRED": 422,
    "APP_QUOTA_IN_USE": 409,
    "GLOBAL_QUOTA_VERSION_CONFLICT": 409,
    "INVALID_GLOBAL_QUOTA": 422,
    "GLOBAL_QUOTA_UNINITIALIZED": 503,
    "INVALID_TASK_QUOTA": 422,
    "DRAFT_REVISION_CONFLICT": 409,
    "CONFIG_HASH_MISMATCH": 409,
    "ROBOT_NOT_PUBLISHED": 409,
    "CONFIG_VALIDATION_FAILED": 422,
    "UNSUPPORTED_MODEL_RUNTIME": 422,
    "UNSUPPORTED_RUNTIME_ENGINE": 422,
    "RUNTIME_ADAPTER_UNAVAILABLE": 422,
    "ASR_LANGUAGE_UNSUPPORTED": 422,
    "TTS_VOICE_UNSUPPORTED": 422,
    "TTS_VOICE_LANGUAGE_MISMATCH": 422,
    "OUTBOUND_TASK_NOT_FOUND": 404,
    "OUTBOUND_TASK_EXISTS": 409,
    "CONTACT_ID_CONFLICT": 409,
    "INVALID_RETRY_POLICY": 422,
    "VARIABLE_VALIDATION_FAILED": 422,
    "INVALID_PHONE_NUMBER": 422,
    "INVALID_CALLING_WINDOW": 422,
    "INVALID_TASK_SCHEDULE": 422,
    "INVALID_TIME_RANGE": 422,
    "INVALID_TIMEZONE": 422,
    "INVALID_CALLBACK_URL": 422,
    "CONTACTS_REQUIRED": 422,
    "TASK_CONTACT_NOT_FOUND": 404,
    "OUTBOUND_CALL_NOT_FOUND": 404,
    "STATE_VERSION_CONFLICT": 409,
    "CONTACT_RESERVATION_CONFLICT": 409,
    "ACTIVE_CALL_MISMATCH": 409,
    "STALE_CLAIM_GENERATION": 409,
    "SESSION_FAILED": 409,
    "SESSION_NOT_RECOVERABLE": 409,
    "SESSION_NOT_CLAIMABLE": 409,
    "EVENT_ID_CONFLICT": 409,
    "EVENT_ID_MISMATCH": 400,
    "CONFIG_HASH_MISMATCH": 409,
    "ADMIN_REVIEW_UNAVAILABLE": 502,
    "ADMIN_REVIEW_TIMEOUT": 504,
    "AGENT_CALL_NOT_FOUND": 404,
    "AGENT_REPORT_UNAVAILABLE": 502,
    "AGENT_REPORT_TIMEOUT": 504,
    "SIP_NOT_CONFIGURED": 503,
    "IMPORT_FILE_TYPE": 415,
    "IMPORT_FILE_TOO_LARGE": 413,
    "IMPORT_FILE_ENCODING": 422,
    "IMPORT_FILE_FORMAT": 422,
    "IMPORT_FILE_EMPTY": 422,
    "IMPORT_TOO_LARGE": 422,
    "IMPORT_VALIDATION_FAILED": 422,
    "IMPORT_XLSX_UNAVAILABLE": 500,
    "CONTACTS_IMMUTABLE": 409,
}


def error_content(code, message, details=None):
    error = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"error": error}


def register_error_handlers(app: FastAPI):
    @app.exception_handler(RobotConfigError)
    async def handle_domain_error(request, exc: RobotConfigError):
        return JSONResponse(
            status_code=STATUS_BY_CODE.get(exc.code, 400),
            content=error_content(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_request_error(request, exc: RequestValidationError):
        details = [
            {"path": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_content("INVALID_REQUEST", "Request validation failed", details),
        )
