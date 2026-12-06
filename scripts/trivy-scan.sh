#!/usr/bin/env bash
# Scan container images for HIGH and CRITICAL vulnerabilities that have a fix.
#
# Fails on any such finding that .trivyignore does not list. Covers the OS
# packages of the image and the Java libraries inside the server jar, which is
# the only vulnerability gate those libraries have.
#
# Usage: scripts/trivy-scan.sh IMAGE [IMAGE...]
#   IMAGE is an image in the local Docker daemon, e.g. clipcascade-server:test.
#   The vulnerability databases (about 3 GB unpacked) are kept in the Docker
#   volume named by TRIVY_CACHE_VOLUME (default clipcascade-trivy-cache), so a
#   second image in the same run does not download them again. Remove it with
#   `docker volume rm clipcascade-trivy-cache` when done.
#
# Trivy runs from its own image, pinned by digest: the March 2026 compromise of
# the Trivy release channels (GHSA-69fq-xp46-6x23) replaced version tags, and
# a digest cannot be replaced. Raise the version here by hand; Dependabot does
# not see it.
set -euo pipefail

TRIVY_IMAGE="ghcr.io/aquasecurity/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb"
cache_volume=${TRIVY_CACHE_VOLUME:-clipcascade-trivy-cache}

if [ "$#" -eq 0 ]; then
  echo "usage: $0 IMAGE [IMAGE...]" >&2
  exit 2
fi

root=$(cd "$(dirname "$0")/.." && pwd)
python3 "$root/scripts/check-trivyignore.py" "$root/.trivyignore"

status=0
for image in "$@"; do
  echo "Scanning $image"
  docker run --rm \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v "$cache_volume:/root/.cache/trivy" \
    -v "$root/.trivyignore:/trivyignore:ro" \
    "$TRIVY_IMAGE" image \
    --scanners vuln \
    --severity CRITICAL,HIGH \
    --ignore-unfixed \
    --ignorefile /trivyignore \
    --exit-code 1 \
    --no-progress \
    --skip-version-check \
    "$image" || status=1
done
exit "$status"
