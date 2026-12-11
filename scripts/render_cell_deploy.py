import ipaddress
import os
from pathlib import Path
from string import Template


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "deploy" / "k8s" / "cell-deploy.yaml"
DEFAULTS = {
    "PROJECT": "fastcall",
    "FASTCALL_CELL_NAME": "fastcall-cell",
    "FASTCALL_CELL_REPLICAS": "1",
    "FASTCALL_ADAPTER_IMAGE": "fastcall-adapter:dev",
    "FREESWITCH_IMAGE": "fastcall-freeswitch:dev",
    "APP_ENV": "prod",
    "FREESWITCH_EXTERNAL_IPS": "",
    "FREESWITCH_RTP_PORTS_PER_CELL": "100",
    "FREESWITCH_DOMAIN": "",
    "WSS_TLS_SECRET": "fastcall-wss-tls",
    "COLLECTION_AGENT_WS_URL": "ws://collection-agent:8765/ws-v2",
    "COLLECTION_AGENT_HTTP_URL": "http://collection-agent:8765",
    "FASTCALL_CELL_MAX_CONCURRENT": "50",
    "FASTCALL_CELL_HEARTBEAT_SECONDS": "5",
    "FASTCALL_CELL_DRAIN_TIMEOUT_SECONDS": "240",
    "FREESWITCH_LOGS_STORAGE": "10Gi",
    "FREESWITCH_DB_STORAGE": "1Gi",
}
CELL_SERVICE = """apiVersion: v1
kind: Service
metadata:
  name: {name}-{ordinal}
  namespace: {namespace}
spec:
  type: LoadBalancer
  allocateLoadBalancerNodePorts: false
  selector:
    statefulset.kubernetes.io/pod-name: {name}-{ordinal}
  ports:
{ports}
"""


def cell_ports(ordinal, ports_per_cell):
    rtp_start = 16384 + ordinal * ports_per_cell
    values = [
        ("sip-tcp", 5080 + ordinal, "TCP"),
        ("sip-udp", 5080 + ordinal, "UDP"),
        ("wss", 7443 + ordinal, "TCP"),
    ]
    values.extend(
        (f"rtp-{port}", port, "UDP")
        for port in range(rtp_start, rtp_start + ports_per_cell)
    )
    for _, port, _ in values:
        if not 1 <= port <= 65535:
            raise ValueError("Cell ordinal produces an invalid SIP/RTP port")
    return values


def render(template, values):
    replicas = int(values["FASTCALL_CELL_REPLICAS"])
    ports_per_cell = int(values["FREESWITCH_RTP_PORTS_PER_CELL"])
    if replicas <= 0 or ports_per_cell <= 0:
        raise ValueError("Cell replicas and RTP ports per Cell must be positive")
    external_ips = [
        item.strip() for item in values["FREESWITCH_EXTERNAL_IPS"].split(",") if item.strip()
    ]
    if len(external_ips) != replicas:
        raise ValueError("FREESWITCH_EXTERNAL_IPS must contain exactly one IP per Cell")
    for value in external_ips:
        ipaddress.ip_address(value)
    documents = [Template(template).substitute(values).rstrip()]
    for ordinal in range(replicas):
        ports = "\n".join(
            f"    - name: {name}\n      port: {port}\n      targetPort: {port}\n      protocol: {protocol}"
            for name, port, protocol in cell_ports(ordinal, ports_per_cell)
        )
        documents.append(CELL_SERVICE.format(
            name=values["FASTCALL_CELL_NAME"], namespace=values["PROJECT"],
            ordinal=ordinal, ports=ports,
        ).rstrip())
    return "\n---\n".join(documents) + "\n"


def main():
    values = {key: os.getenv(key, default) for key, default in DEFAULTS.items()}
    print(render(TEMPLATE_PATH.read_text(), values), end="")


if __name__ == "__main__":
    main()
