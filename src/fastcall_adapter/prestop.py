import json
import os
import time
import urllib.request


def request_json(base_url, path, token, method="GET"):
    request = urllib.request.Request(
        f"{base_url}{path}", method=method,
        headers={"Authorization": f"Bearer {token}"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=5) as response:
        return json.load(response)


def wait_for_drain(base_url, token, timeout_seconds, clock=time.monotonic):
    request_json(base_url, "/internal/v1/cell/drain", token, method="POST")
    deadline = clock() + timeout_seconds
    while True:
        status = request_json(base_url, "/internal/v1/cell/status", token)
        if status["active_calls"] == 0:
            return status
        if clock() >= deadline:
            raise RuntimeError("Cell drain deadline exceeded")
        time.sleep(2)


def main():
    token = os.environ["FASTCALL_ADAPTER_TOKEN"]
    timeout = int(os.getenv("FASTCALL_CELL_DRAIN_TIMEOUT_SECONDS", "240"))
    status = wait_for_drain("http://127.0.0.1:8767", token, timeout)
    print(json.dumps({"status": "drained", "active_calls": status["active_calls"]}))


if __name__ == "__main__":
    main()
