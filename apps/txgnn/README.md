# TxGNN Explorer

The TxGNN Explorer: a Flask server that answers the front end's API calls from
a Neo4j graph (TxGNN predictions and attention paths), and serves the compiled
front end and its data files. This folder holds the version that is being
migrated to a container on Python 3.13, to replace the Elastic Beanstalk
version that was taken offline.

## Status

| What | Status | Source |
|---|---|---|
| TxGNN Explorer on Elastic Beanstalk (Python 3.8) | **Offline**, taken down on purpose. txgnn.org is down until the replacement goes live. | See [Where the last deployed version came from](#where-the-last-deployed-version-came-from) |
| This folder: container on Python 3.13 | The replacement, in progress. Runs locally against an empty Neo4j 5.26; tests against the real data come after the database dump. | `server/` |

## Where the last deployed version came from

The Elastic Beanstalk environment last ran a source bundle deployed on
February 21–22, 2024. It was compared file by file with git:

- **Server**: [wangqianwen0418/drug_server](https://github.com/wangqianwen0418/drug_server),
  branch `txgnn_v2`. The code matches every commit from `76f6343` to
  `d75fc28` (the commits after `76f6343` only change Elastic Beanstalk
  settings and `requirements.txt`). The bundle also has two local changes:
  Flask debug mode off, and the earlier, shorter `requirements.txt`.
- **Front end**: this repo, branch `txgnn_v2`, commit `af699f1` (tagged
  `txgnn-live-2024`), plus two changes that were never committed: in
  `src/stores/reducer.ts` new path groups are re-numbered after being added at
  the front of the list, and `src/stores/actions.ts` drops an unused constant
  (both files also gained a few `console.log` lines). It is served as
  compiled: `server/build/` is the bundle's build, byte for byte, with its
  source maps.
- **Data files**: `server/txgnn_data_v2/` holds the six JSON files the front
  end loads, copied unchanged from the bundle. Four of them were never in git.

`server/` started from Shivank's Python 3.13 port,
[Shivank19/drug_server](https://github.com/Shivank19/drug_server) branch
`txgnn_v3` (`71bf9d4`), which is `d75fc28` plus the port. Changes since then:

- Neo4j connection settings come from environment variables (below).
- Flask debug mode is always off; the server runs under gunicorn.
- One Neo4j driver per process; Neo4j driver 5.x (`execute_read`/`execute_write`).
- `requirements.txt` lists only what the code imports; `requirements.lock`
  pins every package with hashes, and the image installs from it.

## Environment variables

| Variable | Required | Meaning |
|---|---|---|
| `NEO4J_URI` | yes | Neo4j address, e.g. `neo4j://<host>:7687`. Use `neo4j+s://` for TLS. |
| `NEO4J_USER` | yes | Neo4j user (read access is enough for the server) |
| `NEO4J_PASSWORD` | yes | Its password |
| `NEO4J_DATABASE` | no | Database name; default `neo4j` |
| `NEO4J_QUERY_TIMEOUT` | no | Seconds before Neo4j stops a read query; default 20 |
| `WEB_CONCURRENCY` | no | gunicorn worker processes; default 2 |
| `GUNICORN_THREADS` | no | Threads per worker; default 4 |

The server stops at startup if one of the required variables is missing.
Never put these values in the repo, the image, or a file in `server/`; pass
them at run time from your secrets store.

## Build and run locally

You need Docker. This starts an empty Neo4j 5.26 with a throwaway password,
then the server next to it.

```bash
cd apps/txgnn/server
docker build -t txgnn-server .

export NEO4J_USER=neo4j
NEO4J_PASSWORD="$(openssl rand -hex 16)"; export NEO4J_PASSWORD

docker network create txgnn-local
docker run -d --name txgnn-neo4j --network txgnn-local \
  -e NEO4J_AUTH="$NEO4J_USER/$NEO4J_PASSWORD" neo4j:5.26.0

docker run -d --name txgnn-server --network txgnn-local -p 8000:8000 \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  -e NEO4J_URI=neo4j://txgnn-neo4j:7687 -e NEO4J_USER -e NEO4J_PASSWORD \
  txgnn-server
```

Then open http://localhost:8000. `docker ps` shows the server as `healthy`
once `/healthz` answers. With an empty database the page loads but has no
diseases to show; `curl localhost:8000/api/diseases` returns `[]`.

To stop and clean up:

```bash
docker rm -f txgnn-server txgnn-neo4j && docker network rm txgnn-local
```

## Tests

```bash
cd apps/txgnn/server
python3.13 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r tests/requirements.txt
python -m pytest tests
```

The tests use a fake Neo4j session, so no database is needed. `tests/` is not
part of the image.

## Routes

| Route | What it returns |
|---|---|
| `/`, `/<file>`, `/static/{js,css,media}/<file>` | The compiled front end from `server/build/` |
| `/txgnn_data_v2/<file>` | The JSON data files from `server/txgnn_data_v2/` |
| `/api/diseases` | All disease IDs, each with whether it has a known treatment |
| `/api/drug_predictions?disease_id=` | Top predicted drugs for a disease |
| `/api/attention_pair?disease=&drug=` | Attention trees and explanation paths for a disease–drug pair |
| `/api/attention?disease=&drug=` | Attention trees only (not used by the front end) |
| `/healthz` | `{"status": "ok"}`, for the container health check |

## Layout

| Path | What it is |
|---|---|
| `server/application.py`, `api.py`, `vis.py`, `database.py`, `config.py`, `utils.py` | The Flask app |
| `server/gunicorn.conf.py` | gunicorn settings used by the image |
| `server/Dockerfile`, `server/.dockerignore` | The image |
| `server/requirements.txt`, `server/requirements.lock` | Direct dependencies, and the hash-pinned lock the image installs from |
| `server/build/` | Compiled front end (see above) |
| `server/txgnn_data_v2/` | Data files the front end loads |
| `server/tests/` | Tests (input validation, query construction, static files, headers); not part of the image |
| `server/colab_delivery/process.py` | Offline data preparation; not part of the image |

## Loading the database

`database.py` can also be run on its own to load the attention graph and the
predictions into an empty database (`python database.py <data folder>`, with
the same `NEO4J_*` variables). The production database will be restored from
a dump of the current one instead; this section will be updated then.
