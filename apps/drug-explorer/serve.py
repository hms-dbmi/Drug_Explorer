#!/usr/bin/env python3
"""Local test server for the static Drug Explorer.

Applies rewrite.js to every request (run in Node, so the mapping is exactly
the CloudFront one), then serves the file from site/ or static/, or 404.
Listens on 127.0.0.1 only.

    python3 serve.py [--port 8002] [--log requests.jsonl]

Requires `node` on PATH.
"""

import argparse
import json
import mimetypes
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from test_rewrite import REWRITE_JS, ROOTS, to_event

# Keeps rewrite.js loaded; reads one event per line, writes one rewritten URI per line.
NODE_BRIDGE = r"""
const fs = require('fs');
const handler = new Function(fs.readFileSync(process.argv[1], 'utf8') + '\nreturn handler;')();
require('readline').createInterface({input: process.stdin}).on('line', line => {
  process.stdout.write(JSON.stringify(handler(JSON.parse(line)).uri) + '\n');
});
"""


class Rewriter:
    def __init__(self):
        self.proc = subprocess.Popen(["node", "-e", NODE_BRIDGE, REWRITE_JS], text=True,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.lock = threading.Lock()

    def uri(self, path):
        with self.lock:
            self.proc.stdin.write(json.dumps(to_event(path)) + "\n")
            self.proc.stdin.flush()
            return json.loads(self.proc.stdout.readline())


class Handler(BaseHTTPRequestHandler):
    rewriter = None
    log_file = None

    def do_GET(self):
        self.serve(body=True)

    def do_HEAD(self):
        self.serve(body=False)

    def serve(self, body):
        uri = self.rewriter.uri(self.path)
        rel = uri.lstrip("/")
        path = next((os.path.join(r, rel) for r in ROOTS
                     if rel and os.path.isfile(os.path.join(r, rel))), None)
        status = 200 if path else 404
        if path:
            with open(path, "rb") as f:
                data = f.read()
            ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        else:
            data, ctype = b"Not Found\n", "text/plain"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            self.wfile.write(data)
        if self.log_file:
            with open(self.log_file, "a") as f:
                f.write(json.dumps({"path": self.path, "uri": uri, "status": status,
                                    "file": os.path.relpath(path, os.path.dirname(REWRITE_JS)) if path else None}) + "\n")

    def log_message(self, fmt, *args):
        pass  # quiet; use --log for a record of every request


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument("--log", help="append one JSON line per request to this file")
    args = parser.parse_args()
    Handler.rewriter = Rewriter()
    Handler.log_file = args.log
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Serving on http://127.0.0.1:{args.port}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
