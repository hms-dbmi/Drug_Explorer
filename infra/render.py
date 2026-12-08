#!/usr/bin/env python3
"""Insert apps/drug-explorer/rewrite.js into the CloudFormation template.

rewrite.js is the only copy of the CloudFront Function code; it is what
test_rewrite.py and serve.py run. The committed template has the placeholder
`FunctionCode: __REWRITE_JS__`; this writes infra/build/drug-explorer-static.rendered.yaml
with that placeholder replaced by the file's exact contents as one JSON-quoted
string (valid YAML, no indentation rules to get wrong).

    python3 infra/render.py
"""

import hashlib
import json
import os
import re
import sys

INFRA = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(INFRA, "drug-explorer-static.yaml")
REWRITE_JS = os.path.join(INFRA, "..", "apps", "drug-explorer", "rewrite.js")
OUT = os.path.join(INFRA, "build", "drug-explorer-static.rendered.yaml")
PLACEHOLDER = re.compile(r"^(\s*FunctionCode:\s*)__REWRITE_JS__\s*$", re.MULTILINE)
MAX_FUNCTION_BYTES = 10 * 1024  # CloudFront Functions size limit


def main():
    with open(REWRITE_JS, "rb") as f:
        code_bytes = f.read()
    code = code_bytes.decode("utf-8")
    if len(code_bytes) > MAX_FUNCTION_BYTES:
        sys.exit(f"rewrite.js is {len(code_bytes)} bytes; CloudFront Functions allow {MAX_FUNCTION_BYTES}")
    with open(TEMPLATE, encoding="utf-8") as f:
        template = f.read()
    if len(PLACEHOLDER.findall(template)) != 1:
        sys.exit("expected exactly one 'FunctionCode: __REWRITE_JS__' line in the template")
    rendered = PLACEHOLDER.sub(lambda m: m.group(1) + json.dumps(code), template)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(rendered)
    print(f"{os.path.relpath(OUT)}: rewrite.js inserted "
          f"({len(code_bytes)} bytes, sha256 {hashlib.sha256(code_bytes).hexdigest()[:16]})")


if __name__ == "__main__":
    main()
