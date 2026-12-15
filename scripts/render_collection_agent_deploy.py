import os
from pathlib import Path
from string import Template


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "deploy" / "k8s" / "collection-agent-deploy.yaml"
DEFAULTS = {
    "PROJECT": "fastcall",
    "COLLECTION_AGENT_IMAGE": "collection-agent:stable",
    "COLLECTION_AGENT_IMAGE_PULL_POLICY": "IfNotPresent",
    "COLLECTION_AGENT_VERSION": "unknown",
    "COLLECTION_AGENT_REPLICAS": "2",
    "COLLECTION_AGENT_MODELS_PVC": "collection-agent-models",
    "VOSK_MODEL_PATH": "/models/vosk-model-small-es-0.42",
    "COLLECTION_AGENT_PCM_CAPTURE_ENABLED": "false",
    "COLLECTION_AGENT_PCM_CAPTURE_DIR": "/app/data/recordings",
    "FASTCALL_ADAPTER_INTERNAL_URL": "http://fastcall-adapter:8767",
    "REQUESTS_CPU": "500m",
    "REQUESTS_MEMORY": "1Gi",
    "LIMITS_CPU": "2",
    "LIMITS_MEMORY": "2Gi",
}


def render(template, values):
    replicas = int(values["COLLECTION_AGENT_REPLICAS"])
    if replicas < 2:
        raise ValueError("COLLECTION_AGENT_REPLICAS must be at least 2; the bundle includes a PDB")
    return Template(template).substitute(values)


def main():
    values = {key: os.getenv(key, default) for key, default in DEFAULTS.items()}
    print(render(TEMPLATE_PATH.read_text(), values), end="")


if __name__ == "__main__":
    main()
