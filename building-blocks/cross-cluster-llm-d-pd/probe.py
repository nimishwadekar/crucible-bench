import json
import math
import os
import re
import time
from urllib.request import Request, urlopen
from uuid import uuid4


PREFILL_REQUESTS = "vllm:request_success_total"
DECODE_REMOTE_TOKENS = "vllm:external_prefix_cache_hits_total"


def counter(address, metric):
    pattern = re.compile(rf"^{re.escape(metric)}(?:\{{[^}}]*\}})?\s+(\S+)", re.MULTILINE)
    with urlopen(f"http://{address}/metrics", timeout=5) as response:
        exposition = response.read().decode()
    # Prometheus can omit series until the first observation.
    return sum(float(value) for value in pattern.findall(exposition))


def complete(router, model):
    # Place a nonce before the long prefix, and exceed the vLLM KV block size.
    prompt = f"{uuid4().hex}\n" + (
        "The prefill worker computes a context and the decode worker generates tokens. " * 72
    ) + "In one sentence, explain the role of the decode worker."
    request = Request(
        f"http://{router}/v1/chat/completions",
        data=json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 24}).encode(),
        headers={"Content-Type": "application/json", "x-request-id": uuid4().hex},
    )
    with urlopen(request, timeout=60) as response:
        result = json.load(response)
    tokens = result["usage"]["completion_tokens"]
    if result["model"] != model or tokens <= 0 or not result["choices"]:
        raise RuntimeError("Router response did not contain a chat completion for the requested model")
    return tokens


def main():
    model = os.environ["MODEL"]
    prefill = json.loads(os.environ["PREFILL_WORKERS"])
    decode = json.loads(os.environ["DECODE_WORKERS"])
    prefill_before = {name: counter(address, PREFILL_REQUESTS) for name, address in prefill.items()}
    decode_before = {name: counter(address, DECODE_REMOTE_TOKENS) for name, address in decode.items()}
    print(json.dumps({"prefill_before": prefill_before, "decode_remote_tokens_before": decode_before}), flush=True)
    tokens = complete(os.environ["ROUTER_ADDRESS"], model)

    deadline = time.monotonic() + 30
    while True:
        prefill_deltas = {name: counter(address, PREFILL_REQUESTS) - prefill_before[name] for name, address in prefill.items()}
        decode_deltas = {name: counter(address, DECODE_REMOTE_TOKENS) - decode_before[name] for name, address in decode.items()}
        if not all(math.isfinite(delta) and delta >= 0 for delta in (*prefill_deltas.values(), *decode_deltas.values())):
            raise RuntimeError("Prefill or decode returned an invalid or reset metric value")
        prefill_delta = sum(prefill_deltas.values())
        decode_delta = sum(decode_deltas.values())
        if prefill_delta > 0 and decode_delta > 0:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(f"P/D evidence missing (prefill delta {prefill_delta}, remote KV token delta {decode_delta})")
        time.sleep(2)

    print(json.dumps({
        "model": model,
        "completion_tokens": tokens,
        "prefill_requests_delta": prefill_delta,
        "decode_remote_kv_tokens_delta": decode_delta,
        "decode_workers_with_remote_kv": [name for name, delta in decode_deltas.items() if delta > 0],
    }), flush=True)


if __name__ == "__main__":
    main()
