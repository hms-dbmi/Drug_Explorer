# Infrastructure

CloudFormation templates and deploy scripts, one doc per app.

| App | Doc | Templates | Stacks |
|---|---|---|---|
| Drug Explorer (2022), us-east-1 | [drug-explorer.md](drug-explorer.md) | `drug-explorer-static.yaml` (rendered by `render.py`, deployed by `deploy.sh`), `github-oidc.yaml` | `drug-explorer-static`, `drug-explorer-github-oidc` |
| TxGNN, us-east-2 | [txgnn.md](txgnn.md), [txgnn-prerequisites.md](txgnn-prerequisites.md) | `txgnn-dns.yaml`, `txgnn-data.yaml`, `txgnn-network.yaml`, `txgnn-neo4j.yaml`, `txgnn-service.yaml`, `txgnn-github-oidc.yaml` | `txgnn-dns`, `txgnn-data`, `txgnn-network`, `txgnn-neo4j`, `txgnn-service`, `txgnn-github-oidc` |
