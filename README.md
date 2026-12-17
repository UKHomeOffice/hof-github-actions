# HOF Github Actions

This repo is for storing reusable Github actions and workflows for the Home Office Forms (HOF) services.

## Contents

- [Workflows](#workflows)
  - [Promote a service image to UAT](#promote-a-service-image-to-uat)
  - [Dependabot Auto Merge](#dependabot-auto-merge)
    - [Service prerequisites](#service-prerequisites)
    - [Rollout and rollback](#rollout-and-rollback)
  - [Sync hof-nodejs image in .drone.yml and package.json](#sync-hof-nodejs-image-in-droneyml-and-packagejson)
    - [Service prerequisites](#service-prerequisites-1)

## Workflows

### Promote a service image to UAT

The [reusable workflow](.github/workflows/promote-image-to-uat.yml) promotes
images built on pushes to `main` only. The caller must first push an image
tagged with the full source commit SHA to prod ECR. ECR registry replication
copies that tag to nonprod ECR. Pull request images are not promoted.

Add a promotion job under `jobs` in the service's build workflow, after the
job that publishes its prod image. This example is from
[HFF's build workflow](https://github.com/UKHomeOffice/hff/blob/main/.github/workflows/build-scan-push.yml):

```yaml
  promote-image-to-uat:
    needs: build-scan-hofprod
    if: github.event_name == 'push' && github.ref == 'refs/heads/main'
    permissions:
      contents: read
      id-token: write
    uses: UKHomeOffice/hof-github-actions/.github/workflows/promote-image-to-uat.yml@main
    with:
      service_name: hff
      ecr_repository: hff/hff-app
      values_file: argocd/notprod/uat/hff/values.yaml
    secrets:
      HOF_UKHO_GH_APP_ID: ${{ secrets.HOF_UKHO_GH_APP_ID }}
      HOF_UKHO_GH_APP_PK: ${{ secrets.HOF_UKHO_GH_APP_PK }}
      DEPENDABOT_APPROVER_APP_ID: ${{ secrets.DEPENDABOT_APPROVER_APP_ID }}
      DEPENDABOT_APPROVER_PRIVATE_KEY: ${{ secrets.DEPENDABOT_APPROVER_PRIVATE_KEY }}
      HOFNOTPROD_ROLE_TO_ASSUME: ${{ secrets.HOFNOTPROD_ROLE_TO_ASSUME }}
      HOFNOTPROD_AWS_ECR_ACCOUNT_ID: ${{ secrets.HOFNOTPROD_AWS_ECR_ACCOUNT_ID }}
```

For another service, set `needs` to its prod image build job. Use a unique
lowercase slug for `service_name`, an ECR repository name without a registry or
tag for `ecr_repository`, and a service values file under `argocd/notprod/uat/`
in `UKHomeOffice/hof-deploy` for `values_file`.

The workflow runs one promotion at a time per service. At the start of
promotion it skips with a notice if the triggering commit is no longer the
head of the caller's `main`. Otherwise it:

1. Waits up to 10 minutes for the full SHA tag in nonprod ECR and fails if it
   does not appear.
2. Checks out `hof-deploy` `main` and changes only `image.tag` inline,
   without checking out shared scripts.
   If the tag is already current, it makes no change and opens no PR.
3. Uses the author GitHub App to create a signed commit and open or update a
   PR against `hof-deploy` `main`. A rerun for the same SHA reuses the
   `automation/<service>-uat-<sha>` branch and its PR if one is already open.
4. Requires verified signatures on all PR commits, including on reused branches,
   and verifies the PR contains only the expected tag change and preserves the
   values file's Git mode. It approves that exact commit with the reviewer App,
   closes superseded promotion PRs for the same service, and requests auto-merge.
   GitHub merges only after required checks and branch rules are satisfied.

**Required setup**

- Enable prod-to-nonprod ECR replication for the service repository. The
  nonprod registry in `HOFNOTPROD_AWS_ECR_ACCOUNT_ID` must be in `eu-west-2`,
  where the workflow looks for the replicated image.
- Configure the AWS role in `HOFNOTPROD_ROLE_TO_ASSUME` to trust GitHub
  Actions via OIDC for the caller repository's `refs/heads/main` context.
  Give the role permission to call `ecr:DescribeImages` on the nonprod
  repository.
- Install two distinct GitHub Apps on `UKHomeOffice/hof-deploy`: a PR author
  with Contents and Pull requests read/write (`HOF_UKHO_GH_APP_ID` and
  `HOF_UKHO_GH_APP_PK`), and a reviewer with Contents read and Pull requests
  read/write (`DEPENDABOT_APPROVER_APP_ID` and
  `DEPENDABOT_APPROVER_PRIVATE_KEY`). GitHub does not let a PR author approve
  its own PR.
- Make all six secrets available to the caller as repository or organization
  Actions secrets. Dependabot-only secrets are not available to this `push`
  workflow. The workflow fails if a required secret is missing.
- Enable **Allow auto-merge** in `hof-deploy` and make sure the reviewer App's
  approval counts towards required reviews. If auto-merge is disabled, the
  workflow reports the approved PR and fails without merging it.
- To override the default `squash` method, set the optional
  `HOF_DEPLOY_MERGE_METHOD` variable in the caller repository to `merge` or
  `rebase`. The chosen method must be enabled in `hof-deploy`.

**Local checks**

Run the updater tests and offline workflow tests from the root of this
repository. The offline workflow tests require PyYAML and `jq`.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts -p 'test_*.py'
```

Lint the [reusable workflow](.github/workflows/promote-image-to-uat.yml) from
the root of this repository:

```sh
actionlint .github/workflows/promote-image-to-uat.yml
```

### Dependabot Auto Merge

Approves eligible Dependabot pull requests and enables squash auto-merge. GitHub
merges only when the repository's required checks and branch rules are satisfied.
Major updates and updates with maintainer changes are not automatically approved.
Dependabot commit verification remains enabled.

Add the following caller workflow to a service's `.github/workflows/` directory:

```yaml
name: Dependabot auto-merge

on:
  pull_request:
    types: [opened, reopened, synchronize]

permissions: {}

jobs:
  auto-merge:
    permissions:
      contents: read
      pull-requests: read
    uses: UKHomeOffice/hof-github-actions/.github/workflows/dependabot-auto-merge.yml@main
    secrets:
      client-id: ${{ secrets.DEPENDABOT_CLIENT_ID }}
      private-key: ${{ secrets.DEPENDABOT_PRIVATE_KEY }}
```

The [reusable workflow](.github/workflows/dependabot-auto-merge.yml) runs only for
pull requests authored by `dependabot[bot]` with branches starting with
`dependabot/`, `dependabot-`, or `deps-`. Short `deps-` branches are interpreted as
npm updates at the repository root; services using that prefix must follow this
convention. The workflow checks out only the pinned Dependabot metadata action,
not the pull request's code.

#### Service prerequisites

- Enable auto-merge and configure the required checks and review rules.
- Install the approver GitHub App on the service repository with pull request
  write and contents write permissions.
- Configure `DEPENDABOT_CLIENT_ID` and `DEPENDABOT_PRIVATE_KEY` as both
  **Dependabot** secrets and **Actions** secrets, at repository or organization
  level and accessible to the caller. Runs triggered by `dependabot[bot]` read
  only Dependabot secrets; runs triggered by any other actor read only Actions
  secrets. If a store is missing the secrets, `client-id` arrives empty and
  `create-github-app-token` fails. The two stores may hold different private
  keys for the same GitHub App, as an app has one client ID but can have
  multiple private keys.
- Use `pull_request`, not `pull_request_target`: GitHub blocks
  `pull_request_target` in public repositories by default.
- Allow the service repository to use reusable workflows from this repository
  in the repositories' Actions settings, where required.

#### Rollout and rollback

Publish this workflow to `main` before merging callers that reference it. For
version-controlled rollouts, replace `@main` with a published release tag or full
commit SHA in each caller. Existing inline workflows can coexist with migrated
callers in other services.

To roll back a service, restore its previous inline workflow or point its caller
at a previously verified shared-workflow commit. No data migration is required.

### Sync hof-nodejs image in .drone.yml and package.json

Reads the pinned Node image (`quay.io/ukhomeofficedigital/hof-nodejs` by default)
from a Dependabot pull request's `Dockerfile` and updates:

- the `node_image_name` anchor in `.drone.yml`
- the Node version used by e2e test steps in `.drone.yml` (e.g. `e2e_tests` and
  `cron_nightly_e2e_tests`), which install Node via `n X.Y.Z`. Commented-out
  steps are updated too, so they are current when re-enabled.
- `engines.node` in `package.json`, set to `>=X.Y.Z <(X+1).0.0`

The Node version `X.Y.Z` is taken from the image tag (e.g. `24.22.2_3-alpine`
gives `24.22.2`). Changed files are pushed to the pull request branch as a single
signed commit.

Add the following caller workflow to a service's `.github/workflows/` directory:

```yaml
name: Sync hof-nodejs image in .drone.yml

on:
  pull_request:
    types: [opened, reopened, synchronize]
    paths:
      - Dockerfile

permissions: {}

concurrency:
  group: sync-drone-node-image-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  sync:
    permissions:
      contents: read
    uses: UKHomeOffice/hof-github-actions/.github/workflows/sync-drone-node-image.yml@main
    secrets:
      client-id: ${{ secrets.DEPENDABOT_CLIENT_ID }}
      private-key: ${{ secrets.DEPENDABOT_PRIVATE_KEY }}
```

To use a different Node image, set the `image` input to the image name without
its tag or digest:

```yaml
    uses: UKHomeOffice/hof-github-actions/.github/workflows/sync-drone-node-image.yml@main
    with:
      image: node
```

The [reusable workflow](.github/workflows/sync-drone-node-image.yml) runs only for
`pull_request` events triggered by `dependabot[bot]` on pull requests it
opened from a branch in the same repository; the job is skipped for events
triggered by any other actor, such as the App's own sync commit. It does not
execute the
pull request's code; it only reads `Dockerfile` and edits `.drone.yml` and
`package.json`.

#### Service prerequisites

- `Dockerfile` must reference the image as `<image>:<tag>@sha256:<digest>`,
  where `<tag>` starts with the Node version (`X.Y.Z`).
- `.drone.yml` must define the image on a line starting with
  `node_image_name: &node_image_name `.
- e2e test steps in `.drone.yml` must set the Node version with a command of the
  form `- n X.Y.Z` (on its own line) for it to be updated.
- `package.json` is optional; it is only updated if it defines `engines.node`.
- The calling job must grant `contents: read`, as reusable workflows cannot
  exceed the caller's permissions.
- Install the GitHub App on the service repository with contents write
  permission, and configure `DEPENDABOT_CLIENT_ID` and `DEPENDABOT_PRIVATE_KEY` as
  both **Dependabot** secrets and **Actions** secrets, at repository or
  organization level and accessible to the caller, passed as `client-id` and
  `private-key`. Runs triggered by `dependabot[bot]` read only Dependabot
  secrets; runs triggered by any other actor, such as the `pull_request` event fired
  by the App's own push of a sync commit to the Dependabot branch (which
  other workflows in the repository, like Dependabot Auto Merge, still
  receive), read only Actions secrets. Without both, `client-id` arrives empty
  and `create-github-app-token` fails. The two
  stores may hold different private keys for the same GitHub App, as an app has
  one client ID but can have multiple private keys.
- Use `pull_request`, not `pull_request_target`: GitHub blocks
  `pull_request_target` in public repositories by default.

Once the App commits to a Dependabot branch, Dependabot no longer rebases that
pull request automatically. Comment `@dependabot recreate` to regenerate it; the
sync then runs again.
