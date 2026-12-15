import datetime
import uuid


MIN_STORED_DATETIME = datetime.datetime(1000, 1, 1)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def isoformat(value: datetime.datetime) -> str:
    return value.isoformat() + "Z"
