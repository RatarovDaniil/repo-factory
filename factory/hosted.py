"""GitHub Actions workflows installed in a new factory project."""

import json

from . import __version__


VALIDATION = """\
name: Validate factory proposal
on:
  pull_request:
permissions:
  contents: read
jobs:
  validate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          fetch-depth: 0
      - uses: FACTORY_ACTION
        with:
          operation: validate
          revision: ${{ github.event.pull_request.head.sha }}
"""


PROPOSALS = """\
name: Factory review and apply
on:
  workflow_dispatch:
    inputs:
      operation:
        description: Submit a proposal, record a review, or apply an approved proposal
        type: choice
        options: [submit, review, apply]
        required: true
      revision:
        description: Full 40-character proposal commit SHA
        type: string
        required: true
      pull_request:
        description: Pull request number for submission or review
        type: string
      decision:
        description: Decision for review
        type: choice
        options: [none, approve, deny]
        default: none
      item:
        description: Item key for review (empty reviews the whole proposal)
        type: string
permissions:
  contents: read
concurrency:
  group: factory-proposals
  cancel-in-progress: false
jobs:
  review:
    if: >-
      (inputs.operation == 'submit' || inputs.operation == 'review') && github.ref_protected &&
      github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    environment: factory-review
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          ref: ${{ github.event.repository.default_branch }}
          fetch-depth: 0
          token: ${{ secrets.FACTORY_WRITE_TOKEN || github.token }}
      - name: Verify the exact pull request head
        shell: bash
        env:
          PR_NUMBER: ${{ inputs.pull_request }}
          REVISION: ${{ inputs.revision }}
          OPERATION: ${{ inputs.operation }}
          DECISION: ${{ inputs.decision }}
        run: |
          if [[ ! $PR_NUMBER =~ ^[1-9][0-9]*$ ]]; then
            echo 'Enter the pull request number.' >&2
            exit 1
          fi
          if [[ ! $REVISION =~ ^[0-9a-f]{40}$ ]]; then
            echo 'Enter the full lowercase proposal commit SHA.' >&2
            exit 1
          fi
          if [[ $OPERATION == review && $DECISION != approve && $DECISION != deny ]]; then
            echo 'Choose approve or deny.' >&2
            exit 1
          fi
          git fetch --no-tags origin "refs/pull/$PR_NUMBER/head"
          if [[ $(git rev-parse --verify 'FETCH_HEAD^{commit}') != "$REVISION" ]]; then
            echo 'The pull request head differs from the supplied revision.' >&2
            exit 1
          fi
          git switch --detach
      - uses: FACTORY_ACTION
        with:
          operation: ${{ inputs.operation }}
          revision: ${{ inputs.revision }}
          decision: ${{ inputs.decision }}
          item: ${{ inputs.item }}
  validate:
    if: >-
      inputs.operation == 'apply' && github.ref_protected &&
      github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          ref: ${{ github.sha }}
          fetch-depth: 0
      - name: Open exactly the submitted revision for read-only validation
        shell: bash
        env:
          REVISION: ${{ inputs.revision }}
        run: |
          if [[ ! $REVISION =~ ^[0-9a-f]{40}$ ]]; then
            echo 'Enter the full lowercase proposal commit SHA.' >&2
            exit 1
          fi
          git fetch --no-tags origin "refs/heads/factory/submissions/$REVISION"
          if [[ $(git rev-parse --verify 'FETCH_HEAD^{commit}') != "$REVISION" ]]; then
            echo 'The stored submission differs from the requested revision.' >&2
            exit 1
          fi
          git switch --detach "$REVISION"
      - uses: FACTORY_ACTION
        with:
          operation: validate
          revision: ${{ inputs.revision }}
  apply:
    if: >-
      inputs.operation == 'apply' && github.ref_protected &&
      github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    needs: validate
    environment: factory-apply
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          ref: ${{ github.event.repository.default_branch }}
          fetch-depth: 0
          token: ${{ secrets.FACTORY_WRITE_TOKEN || github.token }}
      - name: Verify the proposal revision and detach checkout
        shell: bash
        env:
          REVISION: ${{ inputs.revision }}
        run: |
          if [[ ! $REVISION =~ ^[0-9a-f]{40}$ ]]; then
            echo 'Enter the full lowercase proposal commit SHA.' >&2
            exit 1
          fi
          git switch --detach
      - uses: FACTORY_ACTION
        with:
          operation: accept
          revision: ${{ inputs.revision }}
"""


RELEASE = f"v{__version__}"


def workflows(action_ref: str = RELEASE) -> dict[str, str]:
    action = json.dumps(f"RatarovDaniil/repo-factory@{action_ref}")
    return {
        ".github/workflows/validate.yml": VALIDATION.replace("FACTORY_ACTION", action),
        ".github/workflows/proposals.yml": PROPOSALS.replace("FACTORY_ACTION", action),
    }
