# Drug Explorer: static migration

The 2022 Drug Explorer (TxGNN graph-mask/attention model, 48 diseases) is being
moved from a Flask + Neo4j server to static files behind CloudFront. Every API
response the front end can request has been captured, so no server or database
is needed at runtime.

## Status

| App | Live URL | Current host | Source commit | Target |
|---|---|---|---|---|
| Drug Explorer (2022) | http://drugexplorer.gehlenborglab.org (HTTP only; HTTPS does not answer) | Elastic Beanstalk `flask-env`, application `drug_server`, us-east-2, in the hdv_legacy account; Flask behind nginx, querying Neo4j on EC2 (`attention` host) | Front end: Drug_Explorer `b054124`, tag `drug-explorer-live-2022` (all 17 app sources in the live bundle's source map match it). Server: wangqianwen0418/drug_server `42e3847` plus 4 live changes | Static site on S3 + CloudFront with `rewrite.js`: **built and tested locally, not deployed** |

## Layout

| Path | What it is |
|---|---|
| `site/` | Compiled front end (`build/`) and `data/` from the live Elastic Beanstalk bundle, unchanged |
| `static/api/` | 817 captured API responses (27.2 MB), byte-for-byte as live served them |
| `capture-manifest.json` | URL, file, size, SHA-256 and fetch time of every captured response (captured 2026-12-04) |
| `capture.py` | Captures the API; re-runs fetch only missing files; `--verify` checks the manifest |
| `rewrite.js` | CloudFront Function (viewer request) mapping live URLs to static files |
| `test_rewrite.py` | Runs `rewrite.js` in Node over all captured and front-end URLs |
| `serve.py` | Local server that applies `rewrite.js` to every request |
| `tests/browser_check.py` | Drives the app in headless Chrome and checks every request |
| `source/` | Live server code, for reference only; never deployed. Neo4j passwords redacted |

Deploy `site/` and `static/` merged at the bucket root; no file exists in both.

## URL mapping

`rewrite.js` reproduces everything the live Flask app (`source/vis.py`, `source/application.py`) answered specially for the front end:

| Request | Served file |
|---|---|
| `/` | `/index.html` |
| `/data/node_name_dict.json` | `/data/attention_node_name_dict.json` (Flask renamed it, `GNN = 'attention'`) |
| `/api/diseases` | `/api/diseases.json` |
| `/api/drug_predictions?disease_id=D` | `/api/drug_predictions/<D>.json` |
| `/api/attention_pair?disease=D&drug=G` | `/api/attention_pair/<D>/<G>.json` |
| Everything else | Unchanged (`/static/js/…`, `/static/css/…`, `/data/…`, root files) |

In IDs, characters other than `A–Z a–z 0–9 . _ -` become `~XX` (UTF-8 hex), and a
leading `.` is escaped; no live ID needs escaping. Extra query parameters are
ignored and the first value of a repeated one wins, as in Flask. An unknown ID
or missing parameter maps to a file that does not exist.

The front end never calls `/api/attention`, `/api/link_pred`, `/api/test`,
`/hello` or `/config`; the static site drops them.

## Security notes

- The live `/config` endpoint is public and returns the Flask config: `ENV=development`, `DEBUG=True`, and server paths such as `/var/app/current/data` (36 keys; `SECRET_KEY` is `None`). The static site removes it.
- The live site is HTTP only.
- `source/database.py` had two hard-coded Neo4j passwords; they are replaced with `<redacted>` and were never committed under `source/`. They remain in the public upstream repo.
- Older Drug_Explorer history (`752da7a`, `drugExplorer_quickstart.zip`) contains a zip with the legacy Neo4j passwords. They are already public in wangqianwen0418/drug_server, didn't work when tested against attention-backup on December 3, and become irrelevant when attention-backup is retired. The new stack uses new passwords in Secrets Manager.

## Running the checks

```sh
cd apps/drug-explorer

# Re-check captured files against the manifest (no network)
python3 capture.py --verify

# Mapping test (needs Node on PATH)
python3 test_rewrite.py

# Local server on http://127.0.0.1:8002 (needs Node on PATH)
python3 serve.py --port 8002 --log /tmp/requests.jsonl
```

### Browser check

`tests/browser_check.py` takes the site URL, so it runs against the local
server, the CloudFront URL or the live site. It picks 5 diseases (including
grouped IDs) by name, adds 3 drugs each, and fails on any non-200 response,
failed request, page or console error, leftover LOADING indicator, or missing
drug name. A negative control 404s one predictions request inside the browser
and confirms the spinner sticks.

It needs Python with [Playwright](https://playwright.dev/python/) and Google
Chrome installed (it uses `channel="chrome"`):

```sh
uv run --with playwright python tests/browser_check.py http://127.0.0.1:8002
# or: pip install playwright && python3 tests/browser_check.py <URL>
# without Chrome: playwright install chromium, then add --bundled-chromium
```

Screenshots and `result.json` go to a temp directory, or `--out DIR`. Exit
status is 0 on pass. Against the live site it makes about 30 read-only requests.

## Behaviour carried over from live

- Each disease lists 16 drugs: live asks for the top 20 (`TOP_N = 20`) and then drops ranks 1, 4, 5 and 6 (`drugs[1:3] + drugs[6:]` in `source/database.py`). The captured files keep this.
- Responses are pretty-printed, because live runs Flask in development mode.

## Not yet verified

- `rewrite.js` has not run in CloudFront's own runtime; testing it there means creating the function in AWS.
- With an S3 origin, missing files usually return 403 rather than 404; the front end treats both the same (spinner stays).
- The browser check covers 5 of 48 diseases and 15 of 768 pairs; the rest are covered by `test_rewrite.py` (each URL resolves to its file), not by rendering.
