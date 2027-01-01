# PR Deployment to Staging

## Overview

A pull request into `main` labelled `deploy-staging` is deployed to https://vinylvault.loitzl.com on the infra1 cluster (Raspberry Pi 4, MongoDB 4.4).

## How It Works

1. The `release_staging` job in `.github/workflows/build.yml` runs after tests and build.
2. It pins the images in `infra/k8s/overlays/staging` to the digests built for the PR (in the CI workspace only).
3. It publishes `infra/k8s` as `oci://ghcr.io/mloitzl/vinylvault-manifests:pr-<number>-<sha>` and moves the `staging` tag to it.
4. Flux on infra1 applies it and reports the result as a commit status named `flux/vinylvault-staging/<artifact digest>`.
5. The job waits for that status, then checks `/health`.

CI holds no cluster credentials. Cluster resources and secrets are defined in `mloitzl/cloudforge` under `gitops/clusters/infra1/vinylvault-staging/`.

## Usage

1. Open a PR against `main` from a branch in this repository (forks are not deployed).
2. Add the `deploy-staging` label. Every later push to the PR deploys again.

## Things to Know

- There is one staging environment: the last deployment wins.
- Closing the PR or removing the label leaves the last build running.
- Data persists between deployments, including schema changes. Delete the MongoDB and Typesense PVCs to reset it.
- PR code runs on a home cluster before review; only label PRs you trust.

## Troubleshooting

```bash
flux -n vinylvault-staging get all
kubectl -n vinylvault-staging get pods,events
```
