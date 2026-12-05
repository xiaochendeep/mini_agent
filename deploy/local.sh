#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${1:-all}"
SOURCE="${2:-remote}"
case "$SOURCE" in remote|--working-tree) ;; *) echo "Source must be remote or --working-tree" >&2; exit 2;; esac
case "$TARGET" in all|codex|antigravity|hermes|deepseekharness|cursor|main) ;; *) echo "Usage: $0 [all|codex|antigravity|hermes|deepseekharness|cursor|main]" >&2; exit 2;; esac
export DOCKER_CONTEXT=colima-mini-agent
CTX=kind-mini-agent
for tool in git docker colima kind kubectl; do command -v "$tool" >/dev/null || { echo "Missing: $tool" >&2; exit 1; }; done
colima --profile mini-agent status >/dev/null 2>&1 || colima --profile mini-agent start --cpus 4 --memory 8 --disk 50 --vm-type vz
docker info >/dev/null
if ! kind get clusters | grep -qx mini-agent; then
  kind create cluster --name mini-agent --config "$ROOT/deploy/kind.yaml" --wait 180s
fi
if [[ "$SOURCE" == remote ]]; then git -C "$ROOT" fetch origin; fi
TMP="$(mktemp -d "${TMPDIR:-/tmp}/mini-agent-deploy.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
if [[ "$SOURCE" == --working-tree ]]; then
  local_sha="$(git -C "$ROOT" rev-parse HEAD)"
  fingerprint="$(cd "$ROOT" && { git ls-files --cached --others --exclude-standard src pyproject.toml Dockerfile README.md .dockerignore | LC_ALL=C sort | while IFS= read -r path; do shasum -a 256 "$path"; done; } | shasum -a 256 | cut -d ' ' -f 1)"
fi
for branch in codex antigravity hermes deepseekharness cursor main; do
  [[ "$TARGET" == all || "$TARGET" == "$branch" ]] || continue
  ns=mini-agent
  case "$branch" in
    codex) port=30081; pvc=data-lane-1;;
    antigravity) port=30082; pvc=data-lane-2;;
    hermes) port=30083; pvc=data-lane-3;;
    main) port=30084; pvc=data-main;;
    deepseekharness) port=30085; pvc=data-deepseekharness;;
    cursor) port=30086; pvc=data-cursor;;
  esac
  if [[ "$SOURCE" == --working-tree ]]; then
    sha="$local_sha"
    image="mini-agent:local-${fingerprint:0:16}"
  else
    sha="$(git -C "$ROOT" rev-parse --verify "origin/$branch^{commit}")"
    image="mini-agent:$sha"
  fi
  if [[ ! -f "$TMP/built-$sha" ]]; then
    if [[ "$SOURCE" == --working-tree ]]; then
      docker build --build-arg "BASE_IMAGE=${MINI_AGENT_BUILD_BASE:-python:3.13-slim}" -t "$image" "$ROOT"
    else
      mkdir "$TMP/$sha"
      git -C "$ROOT" archive "$sha" | tar -x -C "$TMP/$sha"
      docker build -t "$image" "$TMP/$sha"
    fi
    kind load docker-image "$image" --name mini-agent
    touch "$TMP/built-$sha"
  fi
  kubectl --context "$CTX" create namespace "$ns" --dry-run=client -o yaml | kubectl --context "$CTX" apply -f -
  sed -e "s/PVC_NAME/$pvc/g" -e "s/LANE_NAME/$branch/g" -e "s/IMAGE_REF/$image/g" -e "s/NODE_PORT/$port/g" "$ROOT/deploy/app.yaml" | kubectl --context "$CTX" -n "$ns" apply -f -
  kubectl --context "$CTX" -n "$ns" annotate deployment "$branch" "mini-agent/branch=$branch" "mini-agent/commit=$sha" --overwrite
  kubectl --context "$CTX" -n "$ns" annotate deployment "$branch" "mini-agent/source=$SOURCE" --overwrite
  kubectl --context "$CTX" -n "$ns" rollout status "deployment/$branch" --timeout=180s
  url="http://127.0.0.1:$((port-21300))"
  curl --fail --silent --show-error --max-time 15 --retry 10 --retry-all-errors --retry-delay 2 "$url/api/plugins" >/dev/null
  echo "$branch $sha $url OK"
done
