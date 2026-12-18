#!/usr/bin/env bash
# Commit changed files to a new branch through the GitHub API, so GitHub signs the commit.
#
# main requires signed commits. A `git commit` made on the runner is unsigned (github-actions has no signing key), so the
# pull request that moves main to the next version could not merge until someone signed it by hand. A commit made with the
# GraphQL createCommitOnBranch mutation is signed by GitHub, and the pull request merges once CI and the CLA check pass.
#
# Usage: signed_commit.sh <branch> <headline> <file>...
#   Run in a checkout of main with the files already changed. The branch is created at HEAD, the files' new content is
#   committed to it, and the commit is checked to be verified (the script fails if it is not). Prints the commit SHA.
#   Only the files named are committed; the script refuses any other change in the working tree.
set -euo pipefail

branch=$1
headline=$2
shift 2
[ "$#" -ge 1 ] || { echo "::error::signed_commit.sh needs at least one file" >&2; exit 2; }
: "${RELEASE_BOT_TOKEN:?RELEASE_BOT_TOKEN is not set; create it and add it as a repository secret}"
: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"
api=${GITHUB_API_URL:-https://api.github.com}
graphql=${GITHUB_GRAPHQL_URL:-$api/graphql}

# The named files are the only change.
changed=$(git status --porcelain --untracked-files=no | sed 's/^...//' | sort)
expected=$(printf '%s\n' "$@" | sort)
if [ "$changed" != "$expected" ]; then
  echo "::error::expected only these files changed: $(echo "$expected" | tr '\n' ' ')but the working tree has: $(echo "$changed" | tr '\n' ' ')" >&2
  exit 1
fi

base=$(git rev-parse HEAD)
call() { # method url [body]: the API call, failing with the service's answer
  local method=$1 url=$2 body=${3:-}
  local out
  out=$(mktemp)
  local code
  code=$(curl -sS -o "$out" -w '%{http_code}' -X "$method" -H "Authorization: Bearer $RELEASE_BOT_TOKEN" -H "Accept: application/vnd.github+json" \
    ${body:+-H "Content-Type: application/json" --data "$body"} "$url")
  if [ "${code:0:1}" != 2 ]; then
    echo "::error::$method $url answered HTTP $code: $(head -c 400 "$out")" >&2
    rm -f "$out"
    return 1
  fi
  cat "$out"
  rm -f "$out"
}

call POST "$api/repos/$GITHUB_REPOSITORY/git/refs" "$(jq -n --arg ref "refs/heads/$branch" --arg sha "$base" '{ref:$ref, sha:$sha}')" >/dev/null

additions='[]'
for file in "$@"; do
  additions=$(jq --arg path "$file" --arg contents "$(base64 -w0 "$file" 2>/dev/null || base64 "$file" | tr -d '\n')" '. + [{path:$path, contents:$contents}]' <<<"$additions")
done
request=$(jq -n --arg repo "$GITHUB_REPOSITORY" --arg branch "$branch" --arg headline "$headline" --arg base "$base" --argjson additions "$additions" '{
  query: "mutation($input: CreateCommitOnBranchInput!) { createCommitOnBranch(input: $input) { commit { oid } } }",
  variables: {input: {branch: {repositoryNameWithOwner: $repo, branchName: $branch}, message: {headline: $headline},
                      expectedHeadOid: $base, fileChanges: {additions: $additions}}}}')
answer=$(call POST "$graphql" "$request")
oid=$(jq -r '.data.createCommitOnBranch.commit.oid // empty' <<<"$answer")
if [ -z "$oid" ]; then
  echo "::error::GitHub did not create the commit: $(jq -c '.errors // .' <<<"$answer" | head -c 400)" >&2
  exit 1
fi

# GitHub signs commits made through the API; check it did before the pull request waits on it.
for attempt in 1 2 3 4 5; do
  verified=$(jq -r '.commit.verification.verified' <<<"$(call GET "$api/repos/$GITHUB_REPOSITORY/commits/$oid")")
  [ "$verified" = true ] && { echo "$oid"; exit 0; }
  sleep "${SIGNED_COMMIT_WAIT:-2}"
done
echo "::error::commit $oid is not verified, so main would refuse the pull request" >&2
exit 1
