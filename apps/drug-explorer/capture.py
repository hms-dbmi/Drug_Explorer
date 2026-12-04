#!/usr/bin/env python3
"""Capture the live Drug Explorer API as static JSON files.

Makes one sequential, read-only pass over the three API routes the front end
calls, and saves each response body exactly as received:

    /api/diseases                                  -> static/api/diseases.json
    /api/drug_predictions?disease_id=D             -> static/api/drug_predictions/<D>.json
    /api/attention_pair?disease=D&drug=G           -> static/api/attention_pair/<D>/<G>.json

<D> and <G> are IDs passed through safe_name() below; rewrite.js uses the same
rule. Files that already exist and parse as JSON are not fetched again, so a
re-run only retries what is missing. capture-manifest.json records the URL,
file, size and SHA-256 of every captured file, plus any failures.

Usage:
    python3 capture.py            # capture (or fill in missing files)
    python3 capture.py --verify   # check files against the manifest, no network
"""

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE_URL = "http://drugexplorer.gehlenborglab.org"
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
MANIFEST = os.path.join(HERE, "capture-manifest.json")

PAUSE_SECONDS = 0.25   # pause between requests
TIMEOUT_SECONDS = 120
ATTEMPTS = 3           # per request, with a growing back-off
USER_AGENT = "drug-explorer-static-capture/1.0"

SAFE_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def safe_name(value):
    """Map an ID to a file-name segment, reversibly.

    Letters, digits, '.', '_' and '-' are kept; every other byte of the UTF-8
    encoding becomes '~XX' (uppercase hex). A leading '.' is escaped too, so a
    segment can never be '.', '..' or a hidden file. Must match rewrite.js.
    """
    if value == "":
        raise ValueError("empty ID")
    out = []
    for i, byte in enumerate(value.encode("utf-8")):
        ch = chr(byte)
        if ch in SAFE_CHARS and not (i == 0 and ch == "."):
            out.append(ch)
        else:
            out.append("~%02X" % byte)
    return "".join(out)


def diseases_target():
    return "/api/diseases", "api/diseases.json"


def predictions_target(disease):
    return (f"/api/drug_predictions?disease_id={disease}",
            f"api/drug_predictions/{safe_name(disease)}.json")


def pair_target(disease, drug):
    return (f"/api/attention_pair?disease={disease}&drug={drug}",
            f"api/attention_pair/{safe_name(disease)}/{safe_name(drug)}.json")


def load_json(rel):
    path = os.path.join(STATIC, rel)
    try:
        with open(path, "rb") as f:
            return json.loads(f.read())
    except (OSError, ValueError):
        return None


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class Capture:
    def __init__(self):
        self.requests = 0
        self.skipped = 0
        self.failures = []   # {"url", "file", "error"}
        self.fetched_at = {}

    def fetch(self, url, rel):
        """Return parsed JSON for url, saving it to static/rel. Reuses a valid file."""
        data = load_json(rel)
        if data is not None:
            self.skipped += 1
            return data

        # Percent-encode the request exactly as a browser would; the IDs are
        # left as they are in the URL template above.
        full = BASE_URL + urllib.parse.quote(url, safe="/?=&:.~_-")
        error = None
        for attempt in range(1, ATTEMPTS + 1):
            if self.requests:
                time.sleep(PAUSE_SECONDS)
            self.requests += 1
            try:
                req = urllib.request.Request(full, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                    body = resp.read()
                data = json.loads(body)
                path = os.path.join(STATIC, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".part"
                with open(tmp, "wb") as f:
                    f.write(body)
                os.replace(tmp, path)
                self.fetched_at[rel] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                return data
            except (urllib.error.URLError, OSError, ValueError) as e:
                error = f"{type(e).__name__}: {e}"
                if attempt < ATTEMPTS:
                    time.sleep(2 * attempt)
        self.failures.append({"url": url, "file": rel, "error": error})
        print(f"FAILED {url}: {error}", file=sys.stderr)
        return None

    def run(self):
        url, rel = diseases_target()
        diseases = self.fetch(url, rel)
        if diseases is None:
            return
        for n, disease in enumerate(diseases, 1):
            url, rel = predictions_target(disease)
            preds = self.fetch(url, rel)
            if preds is None:
                continue
            for p in preds["predictions"]:
                url, rel = pair_target(disease, p["id"])
                self.fetch(url, rel)
            print(f"[{n}/{len(diseases)}] disease {disease}: "
                  f"{self.requests} requests, {len(self.failures)} failures", flush=True)


def expected_targets():
    """Every (url, file) the captured data implies, from files on disk."""
    targets = [diseases_target()]
    diseases = load_json(targets[0][1]) or []
    for disease in diseases:
        targets.append(predictions_target(disease))
        preds = load_json(targets[-1][1])
        for p in (preds or {}).get("predictions", []):
            targets.append(pair_target(disease, p["id"]))
    return targets


def write_manifest(cap):
    old = {}
    try:
        with open(MANIFEST) as f:
            old = {e["file"]: e for e in json.load(f)["files"]}
    except (OSError, ValueError, KeyError):
        pass
    files, missing = [], []
    for url, rel in expected_targets():
        path = os.path.join(STATIC, rel)
        if not os.path.exists(path):
            missing.append({"url": url, "file": rel})
            continue
        files.append({
            "url": url,
            "file": rel,
            "bytes": os.path.getsize(path),
            "sha256": sha256_file(path),
            "fetched_at": cap.fetched_at.get(rel) or old.get(rel, {}).get("fetched_at"),
        })
    manifest = {
        "source": BASE_URL,
        "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "file_count": len(files),
        "total_bytes": sum(e["bytes"] for e in files),
        "files": files,
        "missing": missing,
        "last_run_failures": cap.failures,
    }
    with open(MANIFEST + ".part", "w") as f:
        json.dump(manifest, f, indent=1)
        f.write("\n")
    os.replace(MANIFEST + ".part", MANIFEST)
    return manifest


def verify():
    with open(MANIFEST) as f:
        manifest = json.load(f)
    bad = 0
    for e in manifest["files"]:
        path = os.path.join(STATIC, e["file"])
        if not os.path.exists(path):
            print("MISSING", e["file"]); bad += 1
        elif sha256_file(path) != e["sha256"]:
            print("CHECKSUM MISMATCH", e["file"]); bad += 1
    for e in manifest["missing"]:
        print("NOT CAPTURED", e["url"]); bad += 1
    print(f"{len(manifest['files'])} files checked, {bad} problems")
    return bad == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--verify", action="store_true",
                        help="check files against the manifest without fetching")
    args = parser.parse_args()
    if args.verify:
        sys.exit(0 if verify() else 1)

    started = time.time()
    cap = Capture()
    cap.run()
    m = write_manifest(cap)
    print(f"\n{cap.requests} requests ({cap.skipped} existing files reused) "
          f"in {time.time() - started:.0f}s")
    print(f"{m['file_count']} files, {m['total_bytes']:,} bytes; "
          f"{len(m['missing'])} missing; {len(cap.failures)} failed this run")
    sys.exit(1 if (m["missing"] or cap.failures) else 0)


if __name__ == "__main__":
    main()
