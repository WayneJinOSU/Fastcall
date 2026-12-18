from fastapi import FastAPI

from fastcall.api import health, management, resolve
from fastcall.api.console import agent_reports as console_agent_reports
from fastcall.api.console import billing as console_billing
from fastcall.api.console import billing_costs as console_billing_costs
from fastcall.api.console import line_costs as console_line_costs
from fastcall.api.console import callbacks as console_callbacks
from fastcall.api.console import credentials as console_credentials
from fastcall.api.console import trunks as console_trunks
from fastcall.api.console import outbound as console_outbound
from fastcall.api.console import routes as console
from fastcall.api.console import users as console_users
from fastcall.api.console import voice_test
from fastcall.api.openapi import outbound
from fastcall.api.adminapi import calls, dial_quota


def register_routes(app: FastAPI):
    app.include_router(health.router)
    app.include_router(management.router)
    app.include_router(resolve.router)
    app.include_router(console.router)
    app.include_router(console_users.router)
    app.include_router(console_credentials.router)
    app.include_router(console_callbacks.router)
    app.include_router(console_trunks.router)
    app.include_router(voice_test.router)
    app.include_router(console_outbound.router)
    app.include_router(console_agent_reports.router)
    app.include_router(console_billing.router)
    app.include_router(console_billing_costs.router)
    app.include_router(console_line_costs.router)
    app.include_router(outbound.router)
    app.include_router(calls.router)
    app.include_router(dial_quota.router)
