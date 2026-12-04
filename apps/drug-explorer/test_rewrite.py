#!/usr/bin/env python3
"""Test rewrite.js against every captured request and every front-end URL.

Runs rewrite.js itself in Node (no copy of its logic), feeding it CloudFront
viewer-request events, and checks each rewritten URI is a file in the
deployed root: site/ and static/ merged. Requires `node` on PATH.

    python3 test_rewrite.py
"""

import json
import os
import subprocess
import unittest

from capture import safe_name

HERE = os.path.dirname(os.path.abspath(__file__))
ROOTS = [os.path.join(HERE, "site"), os.path.join(HERE, "static")]
REWRITE_JS = os.path.join(HERE, "rewrite.js")

# Loads rewrite.js, runs handler() on each event from stdin, prints the results.
NODE_RUNNER = r"""
const fs = require('fs');
const handler = new Function(fs.readFileSync(process.argv[1], 'utf8') + '\nreturn handler;')();
const safeName = new Function(fs.readFileSync(process.argv[1], 'utf8') + '\nreturn safeName;')();
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = {
  requests: input.events.map(e => { const r = handler(e); return {uri: r.uri, querystring: r.querystring}; }),
  names: input.names.map(n => safeName(n)),
};
process.stdout.write(JSON.stringify(out));
"""


def to_event(url):
    """A CloudFront viewer-request event for a path+query, values left URL-encoded."""
    path, _, query = url.partition("?")
    qs = {}
    for part in filter(None, query.split("&")):
        key, _, value = part.partition("=")
        if key in qs:
            qs[key].setdefault("multiValue", [{"value": qs[key]["value"]}]).append({"value": value})
        else:
            qs[key] = {"value": value}
    return {"version": "1.0", "context": {"eventType": "viewer-request"},
            "viewer": {"ip": "127.0.0.1"},
            "request": {"method": "GET", "uri": path, "querystring": qs,
                        "headers": {}, "cookies": {}}}


def run_rewrite(urls, names=()):
    payload = json.dumps({"events": [to_event(u) for u in urls], "names": list(names)})
    proc = subprocess.run(["node", "-e", NODE_RUNNER, REWRITE_JS], input=payload,
                          capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def resolve(uri):
    """Files in the deployed root that uri points to (normally exactly one)."""
    rel = uri.lstrip("/")
    return [r for r in ROOTS if rel and os.path.isfile(os.path.join(r, rel))]


def captured_urls():
    with open(os.path.join(HERE, "capture-manifest.json")) as f:
        return [(e["url"], e["file"]) for e in json.load(f)["files"]]


# URLs the front end (site/index.html and the main bundle) requests outside /api/.
FRONT_END_URLS = [
    "/", "/index.html", "/favicon.ico", "/manifest.json",
    "/static/css/2.d7cfef25.chunk.css", "/static/css/main.a1272fed.chunk.css",
    "/static/js/2.1c63b9a4.chunk.js", "/static/js/main.05eb8897.chunk.js",
    "/data/node_types.json", "/data/edge_types.json",
    "/data/node_name_dict.json", "/data/drug_tsne.json",
]


class RewriteTest(unittest.TestCase):
    def test_every_captured_request_resolves_to_its_file(self):
        pairs = captured_urls()
        self.assertEqual(len(pairs), 817)
        out = run_rewrite([u for u, _ in pairs])["requests"]
        for (url, rel), r in zip(pairs, out):
            with self.subTest(url=url):
                self.assertEqual(r["uri"], "/" + rel)
                self.assertEqual(resolve(r["uri"]), [ROOTS[1]])
                self.assertEqual(r["querystring"], {})

    def test_front_end_urls_resolve(self):
        out = run_rewrite(FRONT_END_URLS)["requests"]
        for url, r in zip(FRONT_END_URLS, out):
            with self.subTest(url=url):
                self.assertEqual(len(resolve(r["uri"])), 1, r["uri"])

    def test_flask_special_cases(self):
        out = run_rewrite(["/", "/data/node_name_dict.json", "/data/edge_types.json"])["requests"]
        self.assertEqual(out[0]["uri"], "/index.html")
        self.assertEqual(out[1]["uri"], "/data/attention_node_name_dict.json")
        self.assertEqual(out[2]["uri"], "/data/edge_types.json")  # unchanged

    def test_extra_and_repeated_parameters(self):
        url, rel = next(p for p in captured_urls() if "drug_predictions" in p[0])
        d = url.split("=", 1)[1]
        out = run_rewrite([
            url + "&top_n=5",                                   # ignored, like the front end never sends it
            f"/api/drug_predictions?top_n=5&disease_id={d}",    # order does not matter
            f"/api/drug_predictions?disease_id={d}&disease_id=other",  # first value wins, as in Flask
        ])["requests"]
        for r in out:
            self.assertEqual(r["uri"], "/" + rel)

    def test_unknown_or_missing_ids_do_not_resolve(self):
        out = run_rewrite([
            "/api/drug_predictions?disease_id=does-not-exist",
            "/api/drug_predictions",
            "/api/attention_pair?disease=16695.0",
            "/api/attention_pair?disease=16695.0&drug=DB99999",
            "/api/drug_predictions?disease_id=..%2F..%2Findex",  # no path traversal
        ])["requests"]
        for r in out:
            with self.subTest(uri=r["uri"]):
                self.assertEqual(resolve(r["uri"]), [])
                self.assertTrue(r["uri"].startswith("/api/"))
                segments = r["uri"].split("/")[1:]
                self.assertEqual(len(segments), 3 if "drug_predictions" in r["uri"] else len(segments))
                self.assertFalse({".", ".."} & set(segments), r["uri"])

    def test_safe_name_matches_capture_py(self):
        names = ["16695.0", "DB00983", "4975_7088_7089", ".", "..", ".hidden",
                 "a/b", "a b", "~x", "!*'()", "é", "x%y", "a&b=c", "中"]
        js = run_rewrite([], names)["names"]
        self.assertEqual(js, [safe_name(n) for n in names])

    def test_no_file_in_both_roots(self):
        site = {os.path.relpath(os.path.join(d, f), ROOTS[0])
                for d, _, fs in os.walk(ROOTS[0]) for f in fs}
        static = {os.path.relpath(os.path.join(d, f), ROOTS[1])
                  for d, _, fs in os.walk(ROOTS[1]) for f in fs}
        self.assertEqual(site & static, set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
