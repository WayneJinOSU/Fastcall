from fastcall_core.application.dto import isoformat, utcnow
from fastcall_core.application.webhook_events import enqueue_event
from fastcall_core.domain.calling_windows import next_calling_window
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.outbound_tasks import TaskStatus
from fastcall_core.domain.retry_policy import RetryPolicy


def _contact_event_payload(result):
    task = result["task"]
    contact = result["contact"]
    call = result["call"]
    history = result["call_history"]
    return {
        "task_id": task.id,
        "customer_task_id": task.customer_task_id,
        "contact_id": contact.id,
        "customer_contact_id": contact.customer_contact_id,
        "status": contact.status,
        "result_code": contact.final_result_code,
        "call_count": history["call_count"],
        "last_call_id": history["last_call_id"],
        "result_revision": contact.result_revision,
        "call_id": call.id if call is not None else history["last_call_id"],
        "finished_at": isoformat(contact.finished_at),
    }


def _task_event_payload(task, status_counts):
    return {
        "task_id": task.id,
        "customer_task_id": task.customer_task_id,
        "status": task.status,
        "result_revision": task.result_revision,
        "contact_statistics": status_counts,
        "completed_at": isoformat(task.completed_at),
    }


class CompleteTaskUseCase:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def execute(self, task_id, now=None, commit=True):
        now = now or self.clock()
        task = self.uow.tasks.get_for_update(task_id)
        if task is None:
            raise RobotConfigError("OUTBOUND_TASK_NOT_FOUND", "Outbound task not found")
        if task.status != TaskStatus.RUNNING.value:
            return None
        if self.uow.results.count_unfinished_contacts(task.id) != 0:
            return None
        task = self.uow.results.complete_task(task, now)
        enqueue_event(
            self.uow, task, event_type="task.completed",
            event_id=f"task.completed:{task.id}:{task.result_revision}",
            aggregate_type="task", aggregate_id=task.id,
            aggregate_revision=task.result_revision,
            payload=_task_event_payload(
                task, self.uow.results.contact_status_counts(task.id)
            ),
            now=now,
        )
        if commit:
            self.uow.commit()
        return task


class FailContactUseCase:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def execute(self, contact_id, result_code, failure_code, now=None, commit=True):
        now = now or self.clock()
        result = self.uow.results.fail_contact(
            contact_id, result_code, failure_code, now,
        )
        task = result["task"]
        contact = result["contact"]
        revision = contact.result_revision
        history = result["call_history"]
        enqueue_event(
            self.uow, task, event_type="contact.completed",
            event_id=f"contact.completed:{contact.id}:{revision}",
            aggregate_type="contact", aggregate_id=contact.id,
            aggregate_revision=revision,
            contact_id=contact.id, call_id=history["last_call_id"],
            payload=_contact_event_payload(result), now=now,
        )
        completed = CompleteTaskUseCase(self.uow, self.clock).execute(
            task.id, now=now, commit=False
        )
        if completed is not None:
            result["task"] = completed
        if commit:
            self.uow.commit()
        return result


class FinalizeCallUseCase:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def execute(self, call_id, target, result_code, contact_target, **options):
        now = options.pop("now", None) or self.clock()
        commit = options.pop("commit", True)
        revision_event = options.pop("revision_event", True)
        previous_call = self.uow.calls.get(call_id)
        previous_result = previous_call.result_code
        contact_only = options.pop("contact_only", False)
        if options.pop("allow_retry", False):
            call = self.uow.calls.get(call_id)
            contact = self.uow.contacts.get(call.contact_id)
            task = self.uow.tasks.get(call.task_id)
            policy = RetryPolicy.from_dict(task.retry_policy_json)
            retry_at = policy.next_retry_at(result_code, contact.retry_count, now)
            if retry_at is not None:
                retry_at = next_calling_window(
                    retry_at, task.timezone, task.calling_windows_json, task.excluded_dates_json
                )
            if (
                retry_at is not None
                and task.status not in (TaskStatus.CANCELLED.value, TaskStatus.COMPLETED.value)
                and (task.scheduled_end_at is None or retry_at < task.scheduled_end_at)
            ):
                contact_target = "waiting_retry"
                options["retry_at"] = retry_at
        result = self.uow.results.finalize(
            call_id, target, result_code, contact_target, now,
            contact_only=contact_only, **options
        )
        result["call_history"] = self.uow.results.call_history(result["contact"].id)
        task = result["task"]
        contact = result["contact"]
        if result["contact_first_terminal"]:
            revision = contact.result_revision
            enqueue_event(
                self.uow, task, event_type="contact.completed",
                event_id=f"contact.completed:{contact.id}:{revision}",
                aggregate_type="contact", aggregate_id=contact.id,
                aggregate_revision=revision,
                contact_id=contact.id, call_id=result["call"].id,
                payload=_contact_event_payload(result), now=now,
                wait_for_analysis=result["call"].answered_at is not None,
            )
        if (
            self.uow.result_changed_enabled()
            and revision_event and not result["contact_first_terminal"]
            and contact.status in ("succeeded", "failed", "unknown", "cancelled")
            and previous_result != contact.final_result_code
        ):
            payload = _contact_event_payload(result)
            payload.update({
                "previous_result_code": previous_result,
                "reason": options.get("termination_reason"),
                "evidence_ref": options.get("review_evidence_ref"),
                "changed_at": isoformat(now),
            })
            enqueue_event(
                self.uow, task, event_type="contact.result_changed",
                event_id=f"contact.result_changed:{contact.id}:{contact.result_revision}",
                aggregate_type="contact", aggregate_id=contact.id,
                aggregate_revision=contact.result_revision,
                contact_id=contact.id, call_id=result["call"].id,
                payload=payload, now=now,
            )
        completed = CompleteTaskUseCase(self.uow, self.clock).execute(
            task.id, now=now, commit=False
        )
        if completed is not None:
            result["task"] = completed
        if commit:
            self.uow.commit()
        return result
