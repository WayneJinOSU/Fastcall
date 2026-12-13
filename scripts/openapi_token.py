import os
import subprocess


CREDENTIAL_READER = """
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastcall.infrastructure.security import secret_codec_from_env
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork

engine = create_engine(os.environ.get("FASTCALL_DATABASE_URL") or os.environ["DATABASE_URL"])
uow = SqlAlchemyUnitOfWork(sessionmaker(engine)())
try:
    credential = uow.credentials.get_active_main("tenant_default")
    if credential is None:
        raise RuntimeError("Active Tenant credential is missing")
    token = secret_codec_from_env().decrypt(
        credential.token_ciphertext, credential.token_key_version
    )
finally:
    uow.close()
    engine.dispose()
print(token)
"""


def read_current_token(arguments):
    try:
        result = subprocess.run(
            arguments, check=True, capture_output=True, text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return result.stdout.strip()


def resolve_openapi_token(config):
    explicit = os.getenv("FASTCALL_OPENAPI_TOKEN", "").strip()
    if explicit:
        return explicit
    container = (
        os.getenv("FASTCALL_API_CONTAINER")
        or config.get("FASTCALL_API_CONTAINER")
        or "fastcall-fastcall-api-1"
    )
    token = read_current_token([
        "docker", "exec", container, "python", "-c", CREDENTIAL_READER,
    ])
    if not token:
        namespace = (
            os.getenv("K8S_NAMESPACE") or config.get("K8S_NAMESPACE")
            or config.get("PROJECT") or "fastcall-k8s"
        )
        token = read_current_token([
            "kubectl", "-n", namespace, "exec", "deployment/fastcall-api",
            "--", "python", "-c", CREDENTIAL_READER,
        ])
    if not token:
        token = config.get("FASTCALL_OPENAPI_TOKEN", "").strip()
    if not token:
        raise RuntimeError("No current Tenant Open API credential is available")
    return token
