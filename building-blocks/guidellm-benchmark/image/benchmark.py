#!/usr/bin/env python3
"""Run the same GuideLLM command in a Kueue Job or a local GuideLLM environment."""

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint", help="HTTP(S) base URL of the vLLM server")
    for flag in ("isl", "osl", "mc", "seconds"):
        parser.add_argument(f"--{flag}", type=int, required=True)
    parser.add_argument("--model")
    parser.add_argument("--tokenizer")
    parser.add_argument("--tokenizer-revision")
    parser.add_argument("--output-dir", type=Path, default=Path.cwd())
    parser.add_argument("--csv-output", type=Path, default=Path("benchmarks.csv"))
    parser.add_argument("--html-output", type=Path, default=Path("benchmarks.html"))
    parser.add_argument("--json-output", type=Path, help="write the full native GuideLLM report")
    args = parser.parse_args()
    url = urlsplit(args.endpoint)
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
        parser.error("supply an HTTP(S) base URL without embedded credentials")
    if min(args.isl, args.osl, args.mc, args.seconds) < 1:
        parser.error("isl, osl, mc and seconds must be positive integers")

    backend = {"kind": "openai_http", "target": args.endpoint,
               "request_format": "/v1/chat/completions"}
    if args.model:
        backend["model"] = args.model
    args.output_dir.mkdir(parents=True, exist_ok=True)
    command = [
        "guidellm", "run", "--backend", json.dumps(backend),
        "--data", f"kind=synthetic_text,prompt_tokens={args.isl},output_tokens={args.osl}",
        "--profile", "kind=concurrent", "--override", "profile.streams", str(args.mc),
        "--constraint", f"kind=max_duration,seconds={args.seconds}",
        "--disable-console-interactive",
    ]
    if args.tokenizer:
        tokenizer = {"kind": "huggingface_auto", "model": args.tokenizer}
        if args.tokenizer_revision:
            tokenizer["load_kwargs"] = {"revision": args.tokenizer_revision}
        command += ["--tokenizer", json.dumps(tokenizer)]
    for kind in ("csv", "html", "json"):
        output = getattr(args, f"{kind}_output")
        if output is None:
            continue
        path = args.output_dir / output
        path.parent.mkdir(parents=True, exist_ok=True)
        command += ["--output", json.dumps({"kind": kind, "path": str(path.resolve())})]
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
