# A Visual Explanation Interface for GNN-based Drug Repurposing

This repository holds two visual tools for exploring drug repurposing
predictions from graph neural networks:

- **Drug Explorer**: a static site at https://drugexplorer.gehlenborglab.org
  (preprint: <https://osf.io/yhdpv>).
- **TxGNN Explorer**: a Flask app backed by Neo4j at https://txgnn.org.

## Repository layout

| Path | What it holds |
|---|---|
| [`apps/drug-explorer`](apps/drug-explorer/README.md) | The Drug Explorer static site, its source and tests |
| [`apps/txgnn`](apps/txgnn/README.md) | The TxGNN Explorer server, its compiled front end and tests |
| [`infra`](infra/README.md) | CloudFormation templates, deploy scripts and deployment docs for both apps |
| [`.github`](.github/workflows) | GitHub Actions: checks on pull requests, and the deploys |

## Deploying

- Drug Explorer: [infra/drug-explorer.md](infra/drug-explorer.md)
- TxGNN: [infra/txgnn.md](infra/txgnn.md)

## History

Earlier versions are kept as tags:

| Tag | What it is |
|---|---|
| `drug-explorer-live-2022` | Drug Explorer as it ran before the 2026 migration |
| `txgnn-live-2024` | TxGNN Explorer as it ran before the 2026 migration |
| `archive/pre-cleanup-2026-12` | This repository before the post-migration clean-up, including the original React front end and Python server at the root |
| `archive/txgnn_v2`, `archive/user_study` | The former `txgnn_v2` and `user_study` branches |

To look at one:

```bash
git fetch --tags origin
git switch --detach txgnn-live-2024                     # browse it read-only
git switch -c my-branch archive/pre-cleanup-2026-12     # or start a branch from it
```
