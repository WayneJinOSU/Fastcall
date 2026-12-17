import argparse
import base64
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from string import Template
from urllib.parse import unquote, urlsplit, urlunsplit


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.bootstrap_compose import PROVIDER_KEYS, prepare_environment


DEPLOY = ROOT / "deploy"
COMPOSE_COMMAND = [
    "docker", "compose", "-p", "fastcall", "--env-file", "deploy/.env.compose",
    "-f", "deploy/compose.yaml",
]
FASTCALL_SECRET_KEYS = {
    "FASTCALL_DATABASE_URL", "FASTCALL_MANAGEMENT_TOKEN", "FASTCALL_RESOLVE_TOKEN",
    "FASTCALL_OPENAPI_TOKEN", "FASTCALL_ADMIN_TOKEN", "FASTCALL_ADAPTER_TOKEN",
    "FASTCALL_AGENT_TOKEN", "FASTCALL_MEDIA_TOKEN", "FASTCALL_ADAPTER_INTERNAL_URL",
    "FASTCALL_CONSOLE_ADMIN_ACTOR_ID", "FASTCALL_CONSOLE_ADMIN_PASSWORD_HASH",
    "FASTCALL_CONSOLE_SESSION_SECRET", "FASTCALL_ENCRYPTION_KEYS_JSON",
    "FASTCALL_HMAC_KEYS_JSON", "FASTCALL_SIP_ENABLED",
    "FASTCALL_TENANT_RBAC_ENABLED", "FASTCALL_TENANT_CREATION_MODE",
    "FASTCALL_TENANT_ALLOWLIST", "FREESWITCH_ESL_PASSWORD",
    "FREESWITCH_LOCAL_USER", "FREESWITCH_LOCAL_PASSWORD", "FREESWITCH_DOMAIN",
    "FREESWITCH_DIAL_MODE", "FREESWITCH_ECHO_CANCEL_TAIL_SAMPLES",
    "FREESWITCH_RTP_START_PORT", "FREESWITCH_RTP_END_PORT",
    "FASTCALL_GLOBAL_MAX_CONCURRENT", "FASTCALL_GLOBAL_CALLS_PER_MINUTE",
    "FASTCALL_CELL_STALE_SECONDS", "MYSQL_ROOT_PASSWORD",
}


def run(arguments, input_text=None, capture=False, env=None, timeout=3600):
    return subprocess.run(
        arguments, cwd=ROOT, env=env, input=input_text, text=True,
        check=True, stdout=subprocess.PIPE if capture else None, timeout=timeout,
    )


def kubectl(arguments, namespace=None, input_text=None, capture=False):
    command = ["kubectl"]
    if namespace:
        command.extend(["-n", namespace])
    return run([*command, *arguments], input_text=input_text, capture=capture)


def apply(document, namespace):
    kubectl(["apply", "-f", "-"], namespace=namespace, input_text=document)


def apply_secret(name, values, namespace):
    document = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace},
        "type": "Opaque",
        "data": {
            key: base64.b64encode(str(value).encode()).decode()
            for key, value in sorted(values.items()) if value is not None
        },
    }
    apply(json.dumps(document), namespace)


def database_url_for_k8s(value):
    parsed = urlsplit(value)
    credentials, separator, _ = parsed.netloc.rpartition("@")
    netloc = f"{credentials}@mysql" if separator else "mysql"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))


def mysql_account(value):
    parsed = urlsplit(value)
    database = parsed.path.lstrip("/")
    username = parsed.username or ""
    if not re.fullmatch(r"[A-Za-z0-9_]+", database):
        raise RuntimeError("K8s database names may contain only letters, digits and underscores")
    if not re.fullmatch(r"[A-Za-z0-9_]+", username):
        raise RuntimeError("K8s database users may contain only letters, digits and underscores")
    return {
        "database": database,
        "username": unquote(username),
        "password": unquote(parsed.password or ""),
    }


def sql_literal(value):
    return value.replace("\\", "\\\\").replace("'", "''")


def mysql_bootstrap_sql(accounts):
    statements = []
    for account in accounts:
        database = account["database"]
        username = account["username"]
        password = sql_literal(account["password"])
        statements.extend([
            f"CREATE DATABASE IF NOT EXISTS `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;",
            f"CREATE USER IF NOT EXISTS '{username}'@'%' IDENTIFIED BY '{password}';",
            f"ALTER USER '{username}'@'%' IDENTIFIED BY '{password}';",
            f"GRANT ALL PRIVILEGES ON `{database}`.* TO '{username}'@'%';",
        ])
    statements.append("FLUSH PRIVILEGES;")
    return "\n".join(statements)


def external_ips(values):
    replicas = int(values.get("FASTCALL_CELL_REPLICAS", "1"))
    configured = values.get("FREESWITCH_EXTERNAL_IPS", "").strip()
    if configured:
        addresses = [item.strip() for item in configured.split(",") if item.strip()]
    else:
        addresses = [values["FREESWITCH_EXTERNAL_IP"]] * replicas
    if len(addresses) != replicas:
        raise RuntimeError("FREESWITCH_EXTERNAL_IPS must contain exactly one IP per Cell")
    return ",".join(addresses)


def render_control(values):
    substitutions = {
        "PROJECT": values["PROJECT"],
        "FASTCALL_IMAGE": values["FASTCALL_IMAGE"],
        "COLLECTION_AGENT_WS_URL": values["COLLECTION_AGENT_WS_URL"],
        "APP_ENV": values["APP_ENV"],
        "FASTCALL_CELL_STALE_SECONDS": values.get("FASTCALL_CELL_STALE_SECONDS", "30"),
        "FASTCALL_CONSOLE_TLS_SECRET": values.get("FASTCALL_CONSOLE_TLS_SECRET", "fastcall-console-tls"),
    }
    documents = []
    for name in ("fastcall-api-deploy.yaml", "fastcall-outbound-deploy.yaml"):
        documents.append(Template((DEPLOY / "k8s" / name).read_text()).substitute(substitutions))
    return "\n---\n".join(documents) + "\n"


def render_mysql(values):
    return Template((DEPLOY / "k8s/mysql-deploy.yaml").read_text()).substitute({
        "PROJECT": values["PROJECT"],
        "MYSQL_IMAGE": values.get("K8S_MYSQL_IMAGE", "mysql:8.4"),
        "MYSQL_STORAGE": values.get("K8S_MYSQL_STORAGE", "5Gi"),
    })


def render_with_environment(script, values):
    return run(["python3", f"scripts/{script}"], capture=True, env={**os.environ, **values}).stdout


def build_images(values):
    run([
        "docker", "build", "-f", "deploy/Dockerfile-fastcall",
        "-t", values["FASTCALL_IMAGE"], ".",
    ])
    run([
        "docker", "build", "-f", "deploy/Dockerfile-fastcall-adapter",
        "-t", values["FASTCALL_ADAPTER_IMAGE"], ".",
    ])
    run([
        "docker", "build", "-f", "deploy/Dockerfile-collection-agent",
        "-t", values["COLLECTION_AGENT_IMAGE"], ".",
    ])
    freeswitch_arguments = [
        "docker", "build", "-f", "deploy/freeswitch/Dockerfile",
        "-t", values["FREESWITCH_IMAGE"],
        "--secret", "id=signalwire_token,env=SIGNALWIRE_TOKEN",
    ]
    for key, argument in (
        ("FASTCALL_DEBIAN_IMAGE", "DEBIAN_IMAGE"),
        ("FASTCALL_DEBIAN_MIRROR", "DEBIAN_MIRROR"),
        ("FASTCALL_DEBIAN_SECURITY_MIRROR", "DEBIAN_SECURITY_MIRROR"),
        ("FREESWITCH_PACKAGE_VERSION", "FREESWITCH_PACKAGE_VERSION"),
    ):
        if values.get(key):
            freeswitch_arguments.extend(["--build-arg", f"{argument}={values[key]}"])
    freeswitch_arguments.append(".")
    run(freeswitch_arguments)
    save = subprocess.Popen(
        [
            "docker", "save", values["FASTCALL_IMAGE"], values["FASTCALL_ADAPTER_IMAGE"],
            values["COLLECTION_AGENT_IMAGE"], values["FREESWITCH_IMAGE"],
        ],
        cwd=ROOT, stdout=subprocess.PIPE,
    )
    importer = subprocess.Popen(
        ["k3s", "ctr", "images", "import", "-"], cwd=ROOT,
        stdin=save.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    save.stdout.close()
    try:
        stdout, stderr = importer.communicate(timeout=3600)
    except subprocess.TimeoutExpired:
        importer.kill()
        save.kill()
        raise RuntimeError("Timed out importing images into K3s")
    save_result = save.wait()
    if save_result or importer.returncode:
        raise RuntimeError(f"Unable to import images into K3s: {stderr.strip()}")
    if stdout.strip():
        print(stdout.strip())


def compose_active_calls(mysql, database):
    result = run([
        "docker", "exec", mysql, "sh", "-c",
        f"mysql -uroot -p\"$MYSQL_ROOT_PASSWORD\" {database} -N -s -e "
        "\"SELECT COUNT(*) FROM outbound_call WHERE status NOT IN ('succeeded','failed','cancelled')\"",
    ], capture=True)
    return int(result.stdout.strip())


def stop_compose_telephony(database):
    running = run([*COMPOSE_COMMAND, "ps", "-q", "freeswitch"], capture=True).stdout.strip()
    state = ""
    if running:
        state = run(["docker", "inspect", "-f", "{{.State.Running}}", running], capture=True).stdout.strip()
    if state == "true":
        mysql = run([*COMPOSE_COMMAND, "ps", "-q", "mysql"], capture=True).stdout.strip()
        if not mysql:
            raise RuntimeError("Cannot verify active Calls before stopping Compose telephony")
        active = compose_active_calls(mysql, database)
        if active:
            raise RuntimeError(f"Compose still has {active} active Calls; wait for them to finish before starting K3s Cells")
        run([*COMPOSE_COMMAND, "stop", "fastcall-scheduler", "fastcall-api", "proxy"])
        active = compose_active_calls(mysql, database)
        if active:
            raise RuntimeError(f"Compose accepted {active} new Calls during switching; K3s deployment was not started")
    run([
        *COMPOSE_COMMAND, "stop", "adapter", "freeswitch", "agent", "fastcall-webhook",
        "fastcall-scheduler", "fastcall-api", "proxy",
    ])


def mysql_command(namespace, input_text, database=None, capture=False):
    arguments = [
        "exec", "-i", "deployment/mysql", "--", "sh", "-c",
        "mysql -uroot -p\"$MYSQL_ROOT_PASSWORD\" \"$@\"", "sh",
    ]
    if database:
        arguments.append(database)
    return kubectl(arguments, namespace=namespace, input_text=input_text, capture=capture)


def schema_table_names(path):
    return set(re.findall(r"CREATE TABLE IF NOT EXISTS `?([A-Za-z0-9_]+)`?", path.read_text()))


def initialize_databases(values, accounts):
    namespace = values["PROJECT"]
    mysql_command(namespace, mysql_bootstrap_sql(accounts))
    for account, schema in zip(accounts, ("fastcall_current_schema.sql", "agent_current_schema.sql")):
        database = account["database"]
        required = schema_table_names(DEPLOY / "mysql" / schema)
        tables = ",".join(f"'{name}'" for name in sorted(required))
        result = mysql_command(
            namespace,
            "SELECT COUNT(*) FROM information_schema.tables "
            f"WHERE table_schema = DATABASE() AND table_name IN ({tables});",
            database=database, capture=True,
        )
        if int(result.stdout.strip().splitlines()[-1]) < len(required):
            mysql_command(namespace, (DEPLOY / "mysql" / schema).read_text(), database=database)


def existing_mysql_root_password(namespace):
    result = kubectl([
        "get", "secret", "fastcall-secret", "--ignore-not-found", "-o", "json",
    ], namespace=namespace, capture=True)
    if not result.stdout.strip():
        return None
    encoded = json.loads(result.stdout).get("data", {}).get("MYSQL_ROOT_PASSWORD")
    return base64.b64decode(encoded).decode() if encoded else None


def persist_k8s_root_password(value):
    path = DEPLOY / ".env.compose"
    lines = path.read_text().splitlines()
    replacement = f"K8S_MYSQL_ROOT_PASSWORD={value.replace('$', '$$')}"
    for index, line in enumerate(lines):
        if line.startswith("K8S_MYSQL_ROOT_PASSWORD="):
            lines[index] = replacement
            break
    else:
        lines.append(replacement)
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def create_secrets(values):
    namespace = values["PROJECT"]
    shared = {
        key: values[key] for key in FASTCALL_SECRET_KEYS if key in values
    }
    shared.update({
        "FASTCALL_DATABASE_URL": database_url_for_k8s(values["FASTCALL_DATABASE_URL"]),
        "FASTCALL_ENCRYPTION_ACTIVE_VERSION": "v1",
        "FASTCALL_HMAC_ACTIVE_VERSION": "v1",
        "MYSQL_ROOT_PASSWORD": values["MYSQL_ROOT_PASSWORD"],
    })
    apply_secret("fastcall-secret", shared, namespace)
    agent = {
        "DATABASE_URL": database_url_for_k8s(values["AGENT_DATABASE_URL"]),
        "FASTCALL_AGENT_TOKEN": values["FASTCALL_AGENT_TOKEN"],
    }
    for key in PROVIDER_KEYS:
        if values.get(key):
            agent[key] = values[key]
    apply_secret("collection-agent-secret", agent, namespace)
    tls = DEPLOY / "runtime/tls"
    apply_secret(values.get("WSS_TLS_SECRET", "fastcall-wss-tls"), {
        "wss.crt": (tls / "wss.crt").read_text(),
        "wss.key": (tls / "wss.key").read_text(),
        "wss.pem": (tls / "wss.pem").read_text(),
    }, namespace)


def restart_application_workloads(values):
    namespace = values["PROJECT"]
    for name in ("fastcall-api", "fastcall-scheduler", "fastcall-webhook-worker", "collection-agent"):
        kubectl(["rollout", "restart", f"deployment/{name}"], namespace=namespace)
    kubectl(["rollout", "restart", f"statefulset/{values['FASTCALL_CELL_NAME']}"], namespace=namespace)


def wait_for_workloads(values):
    namespace = values["PROJECT"]
    for name in ("mysql", "fastcall-api", "fastcall-scheduler", "fastcall-webhook-worker", "collection-agent"):
        kubectl(["rollout", "status", f"deployment/{name}", "--timeout=600s"], namespace=namespace)
    kubectl(["rollout", "status", f"statefulset/{values['FASTCALL_CELL_NAME']}", "--timeout=600s"], namespace=namespace)
    kubectl(["get", "pods", "-o", "wide"], namespace=namespace)


def main():
    parser = argparse.ArgumentParser(description="Deploy FastCall to an existing VPS K3s cluster")
    parser.add_argument("--skip-build", action="store_true", help="Reuse images already imported into K3s")
    arguments = parser.parse_args()
    values, generated_password, generated_sip_password = prepare_environment(
        require_signalwire_token=not arguments.skip_build
    )
    values.setdefault("PROJECT", "fastcall")
    values.setdefault("MYSQL_ROOT_PASSWORD", secrets.token_urlsafe(24))
    if not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", values["PROJECT"]):
        raise RuntimeError("PROJECT must be a valid Kubernetes namespace")
    values["FREESWITCH_EXTERNAL_IPS"] = external_ips(values)
    values["FASTCALL_CELL_NAME"] = values.get("FASTCALL_CELL_NAME", "fastcall-cell")
    values["COLLECTION_AGENT_VERSION"] = values.get("COLLECTION_AGENT_VERSION", "stable")
    values["COLLECTION_AGENT_REPLICAS"] = values.get("COLLECTION_AGENT_REPLICAS", "2")
    values["COLLECTION_AGENT_MODELS_PVC"] = values.get(
        "COLLECTION_AGENT_MODELS_PVC", "collection-agent-models"
    )
    values["COLLECTION_AGENT_IMAGE_PULL_POLICY"] = values.get(
        "COLLECTION_AGENT_IMAGE_PULL_POLICY", "IfNotPresent"
    )
    values["COLLECTION_AGENT_WS_URL"] = "ws://collection-agent/ws-v2"
    values["COLLECTION_AGENT_HTTP_URL"] = "http://collection-agent"
    values["FASTCALL_ADAPTER_INTERNAL_URL"] = "http://fastcall-adapter:8767"
    documents = {
        "mysql": render_mysql(values),
        "control": render_control(values),
        "agent": render_with_environment("render_collection_agent_deploy.py", values),
        "cell": render_with_environment("render_cell_deploy.py", values),
    }
    for command in ("docker", "kubectl"):
        run([command, "version"], capture=True)
    run(["k3s", "--version"], capture=True)
    kubectl(["get", "nodes"], capture=True)
    namespace_yaml = run([
        "kubectl", "create", "namespace", values["PROJECT"], "--dry-run=client", "-o", "yaml",
    ], capture=True).stdout
    apply(namespace_yaml, values["PROJECT"])
    kubectl(["get", "pvc", values["COLLECTION_AGENT_MODELS_PVC"]], namespace=values["PROJECT"], capture=True)
    for document in documents.values():
        kubectl(["apply", "--dry-run=server", "-f", "-"], namespace=values["PROJECT"], input_text=document, capture=True)
    if not arguments.skip_build:
        build_images(values)
    root_password = (
        existing_mysql_root_password(values["PROJECT"])
        or values.get("K8S_MYSQL_ROOT_PASSWORD")
        or values["MYSQL_ROOT_PASSWORD"]
    )
    values["K8S_MYSQL_ROOT_PASSWORD"] = root_password
    values["MYSQL_ROOT_PASSWORD"] = root_password
    persist_k8s_root_password(root_password)
    create_secrets(values)
    apply(documents["mysql"], values["PROJECT"])
    kubectl(["rollout", "status", "deployment/mysql", "--timeout=300s"], namespace=values["PROJECT"])
    initialize_databases(values, (
        mysql_account(values["FASTCALL_DATABASE_URL"]),
        mysql_account(values["AGENT_DATABASE_URL"]),
    ))
    stop_compose_telephony(mysql_account(values["FASTCALL_DATABASE_URL"])["database"])
    apply(documents["control"], values["PROJECT"])
    apply(documents["agent"], values["PROJECT"])
    apply(documents["cell"], values["PROJECT"])
    restart_application_workloads(values)
    wait_for_workloads(values)
    print(f"FastCall is ready in namespace {values['PROJECT']}")
    print(f"Console: kubectl -n {values['PROJECT']} port-forward service/fastcall-api 8080:80")
    print("Then open http://localhost:8080/console/")
    if generated_password:
        print(f"Generated Console password for {values['FASTCALL_CONSOLE_ADMIN_ACTOR_ID']}: {generated_password}")
    if generated_sip_password:
        print(f"Generated SIP password: {generated_sip_password}")


if __name__ == "__main__":
    main()
