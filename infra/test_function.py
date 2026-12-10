#!/usr/bin/env python3
"""Run `aws cloudfront test-function` on the deployed function for a few captured URLs.

Builds each event with the same to_event() that test_rewrite.py uses and
checks the rewritten URI against capture-manifest.json. Read-only: it only
calls describe-function and test-function.

    python3 infra/test_function.py FUNCTION_NAME [--stage LIVE|DEVELOPMENT]
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apps", "drug-explorer")
sys.path.insert(0, APP)
from test_rewrite import captured_urls, to_event


def cases():
    pairs = captured_urls()
    preds = [p for p in pairs if "drug_predictions" in p[0]]
    attn = [p for p in pairs if "attention_pair" in p[0]]
    grouped = next(p for p in preds if "_" in p[0].split("=", 1)[1])
    picked = [next(p for p in pairs if p[0] == "/api/diseases"), preds[0], grouped, attn[0], attn[-1]]
    out = [(url, "/" + rel) for url, rel in picked]
    out += [
        ("/", "/index.html"),
        ("/data/node_name_dict.json", "/data/attention_node_name_dict.json"),
        ("/static/js/main.05eb8897.chunk.js", "/static/js/main.05eb8897.chunk.js"),
        (preds[0][0] + "&top_n=5", "/" + preds[0][1]),
        ("/api/attention_pair?disease=16695.0", "/api/missing-parameter.json"),
    ]
    return out


def aws(*args):
    return subprocess.run(["aws", "cloudfront", *args, "--output", "json"],
                          capture_output=True, text=True, check=True).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("name", help="CloudFront Function name or ARN (stack output FunctionArn)")
    parser.add_argument("--stage", default="LIVE", choices=["LIVE", "DEVELOPMENT"])
    args = parser.parse_args()
    # The CLI's --name takes the bare name: the part of an ARN after "function/".
    args.name = args.name.rsplit("function/", 1)[-1]
    if args.name == "None" or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.name):
        sys.exit(f"not a CloudFront Function name: {args.name!r}")

    etag = json.loads(aws("describe-function", "--name", args.name, "--stage", args.stage))["ETag"]
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        for url, expected in cases():
            path = os.path.join(tmp, "event.json")
            with open(path, "w") as f:
                json.dump(to_event(url), f)
            result = json.loads(aws("test-function", "--name", args.name, "--if-match", etag,
                                    "--stage", args.stage, "--event-object", f"fileb://{path}"))["TestResult"]
            error = result.get("FunctionErrorMessage")
            output = json.loads(result.get("FunctionOutput") or "{}")
            request = output.get("request", output)
            ok = not error and request.get("uri") == expected and not request.get("querystring")
            failures += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {url[:70]:70} -> {request.get('uri')} "
                  f"(compute {result.get('ComputeUtilization')}%)" + (f" error: {error}" if error else ""))
    if failures:
        sys.exit(f"{failures} case(s) failed")
    print("all cases passed")


if __name__ == "__main__":
    main()
