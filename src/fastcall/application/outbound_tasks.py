import datetime
from urllib.parse import urlsplit

from fastcall_core.application.call_results import CompleteTaskUseCase
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.outbound_ports import OutboundTaskRecord, TaskContactRecord
from fastcall_core.application.views import contact_view, task_view
from fastcall.application.resolve import ResolveUseCase
from fastcall_core.domain.calling_windows import validate_calling_windows
from fastcall.domain.contact_variables import validate_contact_variables
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.outbound_tasks import TaskStatus
from fastcall.domain.phone_numbers import normalize_e164
from fastcall_core.domain.retry_policy import RetryPolicy
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE


def _utc(value):
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise RobotConfigError("INVALID_TASK_SCHEDULE", "Task schedule must include an offset")
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _validate_callback(url):
    if url is None:
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise RobotConfigError("INVALID_CALLBACK_URL", "Callback URL must be HTTPS without user info")
    return url


class OutboundTasksUseCase:
    def __init__(
        self, uow, secret_codec, phone_hmac, clock=utcnow, sip_enabled=True,
        scope=DEFAULT_TENANT_SCOPE, require_webhook_credentials=False,
        require_destination_coverage=False,
    ):
        self.uow = uow
        self.secret_codec = secret_codec
        self.phone_hmac = phone_hmac
        self.clock = clock
        self.sip_enabled = sip_enabled
        self.scope = scope
        self.require_webhook_credentials = require_webhook_credentials
        self.require_destination_coverage = require_destination_coverage

    def _view(self, task, status_counts=None):
        app = (
            self.uow.apps.get(task.robot_app_id, task.tenant_id)
            if task.robot_app_id else None
        )
        return task_view(task, status_counts, app=app)

    def create(self, customer_task_id, data, created_by="openapi", commit=True):
        now = self.clock()
        app = self.uow.apps.get_by_code_for_update(data["robot_code"], self.scope.tenant_id)
        if app is None:
            raise RobotConfigError("ROBOT_APP_NOT_FOUND", "Robot application not found")
        start = _utc(data.get("scheduled_start_at"))
        end = _utc(data.get("scheduled_end_at"))
        if start and end and start >= end:
            raise RobotConfigError("INVALID_TASK_SCHEDULE", "Task start must be before its end")
        windows = data.get("calling_windows", [])
        excluded = data.get("excluded_dates", [])
        validate_calling_windows(windows, excluded, data["timezone"])
        retry = RetryPolicy.from_dict(data["retry_policy"]).as_dict()
        quota_mode = data.get("quota_mode", "task")
        if quota_mode == "app":
            max_concurrent_calls = None
            calls_per_minute = None
        elif quota_mode == "task":
            max_concurrent_calls = data.get("max_concurrent_calls")
            calls_per_minute = data.get("calls_per_minute")
            if max_concurrent_calls is None or calls_per_minute is None:
                raise RobotConfigError(
                    "INVALID_TASK_QUOTA", "Task quota fields must be configured together"
                )
        else:
            raise RobotConfigError("INVALID_TASK_QUOTA", "Task quota mode is invalid")
        values = {
            "customer_task_id": customer_task_id,
            "name": data["name"],
            "robot_app_id": app.id,
            "timezone": data["timezone"],
            "default_country_code": data["default_country_code"],
            "scheduled_start_at": start,
            "scheduled_end_at": end,
            "calling_windows_json": windows,
            "excluded_dates_json": excluded,
            "max_concurrent_calls": max_concurrent_calls,
            "calls_per_minute": calls_per_minute,
            "quota_mode": quota_mode,
            "retry_policy_json": retry,
        }
        existing = self.uow.tasks.get_by_customer_id(
            customer_task_id, self.scope.tenant_id
        )
        if existing:
            if all(getattr(existing, key) == value for key, value in values.items()):
                return self._view(existing)
            raise RobotConfigError("OUTBOUND_TASK_EXISTS", "customer_task_id has different content")
        if quota_mode == "app" and (
            app.max_concurrent_calls is None or app.calls_per_minute is None
        ):
            raise RobotConfigError(
                "APP_QUOTA_REQUIRED", "App quota must be configured before creating a task"
            )
        if end and end <= now:
            raise RobotConfigError("INVALID_TASK_SCHEDULE", "Task end must be in the future")
        task = OutboundTaskRecord(
            id=new_id("task"),
            organization_id=app.organization_id, tenant_id=app.tenant_id,
            robot_version_id=None, config_hash=None,
            status=TaskStatus.DRAFT.value, health_status="healthy",
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            result_revision=0, last_error_code=None, created_at=now,
            started_at=None, completed_at=None, created_by=created_by,
            **values,
        )
        self.uow.tasks.add(task)
        if commit:
            self.uow.commit()
        return self._view(task)

    def create_with_contacts(self, customer_task_id, data, items, created_by="console", variable_definitions=None):
        task = self.create(customer_task_id, data, created_by=created_by, commit=False)
        try:
            result = self.import_contacts(
                task["task_id"], items, commit=False, variable_definitions=variable_definitions
            )
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return task, result

    def get(self, task_id):
        task = self.uow.tasks.get(task_id, self.scope.tenant_id)
        if task is None:
            raise RobotConfigError("OUTBOUND_TASK_NOT_FOUND", "Outbound task not found")
        return self._view(task, self.uow.results.contact_status_counts(task_id))

    def _validate_destination(self, task, phone):
        if self.require_destination_coverage and not self.uow.routing.has_destination_coverage(
            task.tenant_id, phone
        ):
            raise RobotConfigError(
                "DESTINATION_NOT_COVERED", "No provisioned Trunk covers destination"
            )

    def import_contacts(self, task_id, items, commit=True, variable_definitions=None):
        task = self.uow.tasks.get_for_update(task_id, self.scope.tenant_id)
        if task is None:
            raise RobotConfigError("OUTBOUND_TASK_NOT_FOUND", "Outbound task not found")
        if task.status not in (TaskStatus.DRAFT.value, TaskStatus.SCHEDULED.value):
            raise RobotConfigError("CONTACTS_IMMUTABLE", "Contacts cannot change after task start")
        app = self.uow.apps.get(task.robot_app_id, task.tenant_id)
        if variable_definitions is None:
            variable_definitions = app.draft_json.get("variables")
        accepted = []
        duplicates = []
        batch_phones = set()
        next_seq = self.uow.queries.next_import_seq(task_id, self.scope.tenant_id)
        now = self.clock()
        for item in items:
            phone = normalize_e164(item["phone"], task.default_country_code)
            self._validate_destination(task, phone)
            variables = validate_contact_variables(variable_definitions, item.get("variables"))
            hmacs = self.phone_hmac.all_versions(phone)
            active_hmac = self.phone_hmac.sign(phone)
            existing = self.uow.contacts.get_by_customer_id(task_id, item["customer_contact_id"])
            if existing:
                old_phone = self.secret_codec.decrypt(
                    existing.phone_ciphertext, existing.encryption_key_version
                )
                old_variables = self.secret_codec.decrypt_json(
                    existing.variables_ciphertext, existing.encryption_key_version
                )
                if old_phone != phone or old_variables != variables:
                    raise RobotConfigError(
                        "CONTACT_ID_CONFLICT", "customer_contact_id has different content"
                    )
                continue
            existing = self.uow.contacts.find_by_phone_hmacs(task_id, [value[0] for value in hmacs])
            if existing or active_hmac in batch_phones:
                duplicates.append({
                    "customer_contact_id": item["customer_contact_id"],
                    "phone_last4": phone[-4:],
                    "error_code": "DUPLICATE_PHONE",
                })
                continue
            contact = TaskContactRecord(
                id=new_id("contact"),
                organization_id=task.organization_id, tenant_id=task.tenant_id,
                task_id=task_id,
                customer_contact_id=item["customer_contact_id"], import_seq=next_seq,
                phone_ciphertext=self.secret_codec.encrypt(phone), phone_last4=phone[-4:],
                phone_hmac=active_hmac, hmac_key_version=self.phone_hmac.active_version,
                variables_ciphertext=self.secret_codec.encrypt_json(variables),
                encryption_key_version=self.secret_codec.active_version,
                status="pending", retry_count=0, active_call_id=None, next_call_at=None,
                final_result_code=None, last_error_code=None, result_revision=0,
                state_version=1, created_at=now, updated_at=now, finished_at=None,
            )
            self.uow.contacts.add(contact)
            batch_phones.add(active_hmac)
            accepted.append(contact_view(contact, {"call_count": 0, "last_call_id": None}))
            next_seq += 1
        if commit:
            self.uow.commit()
        return {"accepted_contacts": accepted, "duplicate_contacts": duplicates}

    def _contacts_in_batches(self, task):
        after = None
        while True:
            contacts = self.uow.queries.list_contacts(
                task.id, after=after, limit=500, tenant_id=self.scope.tenant_id
            )
            if not contacts:
                return
            yield from contacts
            after = [contacts[-1].import_seq, contacts[-1].id]
            if len(contacts) < 500:
                return

    def start(self, task_id, expected_state_version):
        if not self.sip_enabled:
            raise RobotConfigError("SIP_NOT_CONFIGURED", "SIP is not configured")
        task = self.uow.tasks.get_for_update(task_id, self.scope.tenant_id)
        if task is None:
            raise RobotConfigError("OUTBOUND_TASK_NOT_FOUND", "Outbound task not found")
        if task.scheduled_end_at and task.scheduled_end_at <= self.clock():
            raise RobotConfigError("INVALID_TASK_SCHEDULE", "Task end time has already passed")
        if self.uow.queries.next_import_seq(task_id, self.scope.tenant_id) == 1:
            raise RobotConfigError("CONTACTS_REQUIRED", "At least one contact is required")
        app = self.uow.apps.get(task.robot_app_id, task.tenant_id)
        if task.quota_mode == "app" and (
            app.max_concurrent_calls is None or app.calls_per_minute is None
        ):
            raise RobotConfigError(
                "APP_QUOTA_REQUIRED", "App quota must be configured before starting a task"
            )
        resolved = ResolveUseCase(self.uow).execute(app.app_code, task.tenant_id)
        for contact in self._contacts_in_batches(task):
            self._validate_destination(
                task,
                self.secret_codec.decrypt(
                    contact.phone_ciphertext, contact.encryption_key_version
                ),
            )
            variables = self.secret_codec.decrypt_json(
                contact.variables_ciphertext, contact.encryption_key_version
            )
            validate_contact_variables(resolved["app_config"].get("variables"), variables)
        task = self.uow.tasks.pin_robot(
            task_id, resolved["robot_app_version_id"], resolved["config_hash"], expected_state_version,
            self.scope.tenant_id,
        )
        now = self.clock()
        if task.status == TaskStatus.DRAFT.value:
            task = self.uow.tasks.transition_status(
                task_id, TaskStatus.SCHEDULED.value, task.state_version, now,
            tenant_id=self.scope.tenant_id,
            )
        if task.scheduled_start_at and task.scheduled_start_at > now:
            self.uow.commit()
            return self._view(task)
        task = self.uow.tasks.transition_status(
            task_id, TaskStatus.RUNNING.value, task.state_version, now,
            tenant_id=self.scope.tenant_id,
        )
        self.uow.commit()
        return self._view(task)

    def pause(self, task_id, expected_state_version):
        task = self.uow.tasks.transition_status(
            task_id, TaskStatus.PAUSED.value, expected_state_version, self.clock(),
            tenant_id=self.scope.tenant_id,
        )
        self.uow.commit()
        return self._view(task)

    def resume(self, task_id, expected_state_version):
        if not self.sip_enabled:
            raise RobotConfigError("SIP_NOT_CONFIGURED", "SIP is not configured")
        now = self.clock()
        task = self.uow.tasks.transition_status(
            task_id, TaskStatus.RUNNING.value, expected_state_version, now,
            tenant_id=self.scope.tenant_id,
        )
        completed = CompleteTaskUseCase(self.uow, self.clock).execute(
            task_id, now=now, commit=False
        )
        if completed is not None:
            task = completed
        self.uow.commit()
        return self._view(task)
