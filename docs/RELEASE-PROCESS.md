# Release process

Releases are approved by the maintainer and never lower the version (see [CONTRIBUTING.md](../CONTRIBUTING.md#releasing)).
After a release is published, `main` moves to the next version through a pull request that merges on its own.

## Why that commit is made through the API

`main` requires signed commits. A commit made on the runner with `git commit` is unsigned, so the pull request (for example
"Start 0.17.0rc1") could not merge until someone signed it by hand. The release workflow now makes the commit with
`.github/scripts/signed_commit.sh`:

1. `python3 dridh/scripts/version.py set <next>` changes the version file, `dridh/src/dridh/__init__.py`, and nothing else.
2. The script refuses any other change in the working tree, creates `version-<next>` at the current `main` commit and makes one
   commit on it with GraphQL `createCommitOnBranch` (`expectedHeadOid` is the `main` commit, so a `main` that moved fails the
   step instead of being overwritten). It uses `RELEASE_BOT_TOKEN`; GitHub signs commits made this way.
3. It then reads the commit's `verification.verified` and **fails the step if it is not true**.
4. `.github/scripts/release_pr.sh` (with `RELEASE_PR_NO_PUSH=1`, since the branch exists) opens the pull request and enables
   squash auto-merge. It merges once CI and the CLA check pass.

Tagging, the approval gate and the published files are unchanged. The tests are in
`dridh/tests/integration/test_signed_commit_script.py`; what they cannot show is a real GitHub signing a real commit, which only
the next release run does.
