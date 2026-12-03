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
        f"http://{router}/v1/completions",
        data=json.dumps({"model": model, "prompt": prompt, "max_tokens": 24}).encode(),
        headers={"Content-Type": "application/json", "x-request-id": uuid4().hex},
    )
    with urlopen(request, timeout=60) as response:
        result = json.load(response)
    tokens = result["usage"]["completion_tokens"]
    if result["model"] != model or tokens <= 0 or not result["choices"][0]["text"].strip():
        raise RuntimeError("Router response did not contain a completion for the requested model")
    return tokens


def main():
    model = os.environ["MODEL"]
    prefill = os.environ["PREFILL_ADDRESS"]
    decode = os.environ["DECODE_ADDRESS"]
    prefill_before = counter(prefill, PREFILL_REQUESTS)
    decode_before = counter(decode, DECODE_REMOTE_TOKENS)
    print(json.dumps({"prefill_before": prefill_before, "decode_remote_tokens_before": decode_before}), flush=True)
    tokens = complete(os.environ["ROUTER_ADDRESS"], model)

    deadline = time.monotonic() + 30
    while True:
        prefill_delta = counter(prefill, PREFILL_REQUESTS) - prefill_before
        decode_delta = counter(decode, DECODE_REMOTE_TOKENS) - decode_before
        if not all(map(math.isfinite, (prefill_delta, decode_delta))):
            raise RuntimeError("Prefill or decode returned an invalid metric value")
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
    }), flush=True)


if __name__ == "__main__":
    main()
