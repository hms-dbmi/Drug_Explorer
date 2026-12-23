#!/usr/bin/env python3
"""Build CloudFormation parameter values for a TxGNN template.

    python3 infra/cfn_overrides.py TEMPLATE [KEY=VALUE ...] [--json]

Reads the template's Parameters locally (PyYAML; no AWS call) and resolves
each parameter from the first source that has it:

  1. KEY=VALUE arguments on the command line;
  2. environment variables named TXGNN_<KEY> in upper case, e.g.
     TXGNN_DUMPOBJECTKEY (GitHub Actions variables are passed in this way);
  3. infra/txgnn.params.json, if it exists (placeholders like "<...>" are
     ignored);
  4. the outputs of the txgnn-network, txgnn-neo4j, txgnn-dns and
     txgnn-service stacks (us-east-2), plus PublicSubnetIds and PrivateSubnetIds (the A and B
     subnet outputs joined with a comma) and Neo4jHostName (the host in
     Neo4jUri).

An empty KEY= argument is passed on as empty (e.g. LaunchRoleName= to clear
it); an empty value from 2, 3 or 4 counts as not set (GitHub Actions passes an
unset variable as an empty string). Parameters that are still not set use the
template default. A parameter with no default and no
value is an error.

Output: KEY=VALUE lines for `aws cloudformation deploy --parameter-overrides`,
or with --json a Parameters list for `create-change-set --parameters file://`.

Values are only ever written to stdout as that output. Errors and warnings
name parameters and stacks only, never values, so the output can be captured
in CI logs without printing account IDs or ARNs.
"""
import json
import os
import subprocess
import sys

REGION = "us-east-2"
STACKS = ("txgnn-network", "txgnn-neo4j", "txgnn-dns", "txgnn-service")
PARAMS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "txgnn.params.json")


def fail(message, code=1):
    sys.stderr.write(f"cfn_overrides: {message}\n")
    sys.exit(code)


def template_parameters(path):
    """The template's Parameters section, read locally."""
    try:
        import yaml
    except ImportError:
        fail("PyYAML is required: pip install pyyaml (or: uv run --with pyyaml python3 infra/cfn_overrides.py ...)")

    class Loader(yaml.SafeLoader):
        pass

    # CloudFormation short-form tags (!Ref, !Sub, ...) don't matter here.
    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    try:
        with open(path) as f:
            template = yaml.load(f, Loader=Loader)
    except (OSError, yaml.YAMLError) as e:
        fail(f"can't read template {path}: {type(e).__name__}")
    return (template or {}).get("Parameters") or {}


def from_arguments(args, known):
    values = {}
    for arg in args:
        if "=" not in arg:
            fail(f"expected KEY=VALUE, got an argument without '=' ({arg.split('=')[0][:40]})", 2)
        key, value = arg.split("=", 1)
        if key not in known:
            fail(f"{key} is not a parameter of this template", 2)
        values[key] = value
    return values


def from_environment(known):
    return {k: os.environ[f"TXGNN_{k.upper()}"] for k in known if os.environ.get(f"TXGNN_{k.upper()}")}


def from_params_file():
    if not os.path.exists(PARAMS_FILE):
        return {}
    try:
        with open(PARAMS_FILE) as f:
            values = json.load(f)
    except (OSError, ValueError) as e:
        fail(f"can't read {os.path.basename(PARAMS_FILE)}: {type(e).__name__}")
    if isinstance(values, list):
        values = {p["ParameterKey"]: p["ParameterValue"] for p in values}
    return {k: str(v) for k, v in values.items() if str(v) != "" and not str(v).startswith("<")}


def from_stack_outputs():
    outputs = {}
    for stack in STACKS:
        try:
            raw = subprocess.check_output(
                ["aws", "cloudformation", "describe-stacks", "--region", REGION,
                 "--stack-name", stack, "--query", "Stacks[0].Outputs", "--output", "json"],
                stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            sys.stderr.write(f"cfn_overrides: warning: couldn't read the outputs of stack {stack}\n")
            continue
        for o in json.loads(raw) or []:
            outputs[o["OutputKey"]] = o["OutputValue"]

    for kind in ("Public", "Private"):
        a, b = outputs.get(f"{kind}SubnetAId"), outputs.get(f"{kind}SubnetBId")
        if a and b:
            outputs[f"{kind}SubnetIds"] = f"{a},{b}"
    if outputs.get("Neo4jUri"):
        outputs["Neo4jHostName"] = outputs["Neo4jUri"].split("://", 1)[-1].split(":", 1)[0]
    return {k: v for k, v in outputs.items() if v != ""}


def main(argv):
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    if not argv or argv[0].startswith("-"):
        fail("usage: cfn_overrides.py TEMPLATE [KEY=VALUE ...] [--json]", 2)
    template, args = argv[0], argv[1:]

    params = template_parameters(template)
    known = set(params)

    # Highest priority first; a later source only fills what is still unset.
    explicit = from_arguments(args, known)
    values = dict(explicit)
    for k, v in from_environment(known).items():
        values.setdefault(k, v)
    for k, v in from_params_file().items():
        values.setdefault(k, v)
    if any(k not in values for k in known):
        for k, v in from_stack_outputs().items():
            values.setdefault(k, v)

    out, missing = [], []
    for key, spec in params.items():
        if key in values and (values[key] != "" or key in explicit):
            out.append((key, values[key]))
        elif "Default" not in (spec or {}):
            missing.append(key)

    if missing:
        fail("missing values for: " + ", ".join(missing))

    if as_json:
        print(json.dumps([{"ParameterKey": k, "ParameterValue": v} for k, v in out], indent=2))
    else:
        print("\n".join(f"{k}={v}" for k, v in out))


if __name__ == "__main__":
    main(sys.argv[1:])
