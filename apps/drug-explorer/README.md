# Drug Explorer: static site

The 2022 Drug Explorer (TxGNN graph-mask/attention model, 48 diseases) runs as
static files behind CloudFront. It replaced a Flask + Neo4j server: every API
response the front end can request was captured, so no server or database is
needed at runtime.

## Status

| App | Status | Host | Source |
|---|---|---|---|
| Drug Explorer (2022) | **Live** at https://drugexplorer.gehlenborglab.org since December 10, 2026 | S3 + CloudFront with `rewrite.js`, stack `drug-explorer-static` in us-east-1 ([infra/drug-explorer.md](../../infra/drug-explorer.md)) | Front end: tag `drug-explorer-live-2022` (`b054124`); API responses captured from the Flask app on 2026-12-04 |
| Drug Explorer, old Flask setup | Fallback only, until it is decommissioned | Elastic Beanstalk, us-east-2; no longer receives traffic | `source/` (reference copy) |
| TxGNN | Migration in progress | — | [apps/txgnn/README.md](../txgnn/README.md) |

## How to make a change

1. Create a branch from `master` and make the change (files under `site/`, `static/`, `errors/`, `rewrite.js`, or `infra/`).
2. Run the checks locally: `infra/deploy.sh check` (no AWS calls).
3. Open a pull request to `master`. The **Drug Explorer checks** workflow runs the same checks.
4. After review, merge. A push to `master` that touches `apps/drug-explorer/**` or `infra/**` starts the **Drug Explorer deploy** workflow.
5. The deploy waits in the `production` environment until one of its required reviewers (Settings → Environments → production) approves it. It then creates a CloudFormation change set (listed in the job summary), executes it, uploads the files, invalidates the CloudFront cache, checks the function, and runs the browser check against the live site.

A manual deploy with `infra/deploy.sh` is a documented fallback only; see
[infra/drug-explorer.md](../../infra/drug-explorer.md#manual-deploy-fallback).

## Layout

| Path | What it is |
|---|---|
| `site/` | Compiled front end (`build/`) and `data/` from the Elastic Beanstalk bundle the old site served, unchanged |
| `static/api/` | 817 captured API responses (27.2 MB), byte-for-byte as the Flask app served them |
| `capture-manifest.json` | URL, file, size, SHA-256 and fetch time of every captured response (captured 2026-12-04) |
| `capture.py` | Captures the API; re-runs fetch only missing files; `--verify` checks the manifest |
| `rewrite.js` | CloudFront Function (viewer request) mapping the Flask app's URLs to static files |
| `test_rewrite.py` | Runs `rewrite.js` in Node over all captured and front-end URLs |
| `serve.py` | Local server that applies `rewrite.js` to every request |
| `tests/browser_check.py` | Drives the app in headless Chrome and checks every request |
| `source/` | The old Flask server code, for reference only; never deployed |

Deploy `site/` and `static/` merged at the bucket root; no file exists in both.

## URL mapping

`rewrite.js` reproduces everything the old Flask app (`source/vis.py`, `source/application.py`) answered specially for the front end:

| Request | Served file |
|---|---|
| `/` | `/index.html` |
| `/data/node_name_dict.json` | `/data/attention_node_name_dict.json` (Flask renamed it, `GNN = 'attention'`) |
| `/api/diseases` | `/api/diseases.json` |
| `/api/drug_predictions?disease_id=D` | `/api/drug_predictions/<D>.json` |
| `/api/attention_pair?disease=D&drug=G` | `/api/attention_pair/<D>/<G>.json` |
| Everything else | Unchanged (`/static/js/…`, `/static/css/…`, `/data/…`, root files) |

In IDs, characters other than `A–Z a–z 0–9 . _ -` become `~XX` (UTF-8 hex), and a
leading `.` is escaped; no current ID needs escaping. Extra query parameters are
ignored and the first value of a repeated one wins, as in Flask. An unknown ID
or missing parameter maps to a file that does not exist.

The front end never calls `/api/attention`, `/api/link_pred`, `/api/test`,
`/hello` or `/config`; the static site drops them.

## Security

The static site has no application server or database, which removes the old server and its exposures.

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

## Behaviour carried over from the Flask app

- Each disease lists 16 drugs: the Flask app asked for the top 20 (`TOP_N = 20`) and then dropped ranks 1, 4, 5 and 6 (`drugs[1:3] + drugs[6:]` in `source/database.py`). The captured files keep this.
- Responses are pretty-printed, because the old site ran Flask in development mode.

## Coverage

- Each deploy checks the function in CloudFront itself (`verify-function`, `test-function`) and runs the browser check against the live site.
- A missing file returns 404 with `404.html` (CloudFront maps S3's 403); the front end keeps its spinner, as it did with Flask's 404.
- The browser check covers 5 of 48 diseases and 15 of 768 pairs; the rest are covered by `test_rewrite.py` (each URL resolves to its file), not by rendering.
