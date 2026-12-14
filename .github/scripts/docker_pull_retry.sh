#!/usr/bin/env bash
# Pull the pinned browser image. A registry stall or reset (a layer that takes
# minutes instead of seconds, or "connection reset by peer") ends the attempt
# after DOCKER_PULL_TIMEOUT_S and gets two more tries 10 s apart, then the step
# fails clearly (#5038). Layers already pulled stay in the local store. DOCKER
# and the DOCKER_PULL_* values exist for the contract test; workflows leave
# them unset.
set -u
image="${1:?usage: docker_pull_retry.sh IMAGE}"
attempts="${DOCKER_PULL_ATTEMPTS:-3}"
delay="${DOCKER_PULL_DELAY_S:-10}"
limit="${DOCKER_PULL_TIMEOUT_S:-300}"
for ((attempt = 1; attempt <= attempts; attempt++)); do
  if timeout "$limit" "${DOCKER:-docker}" pull "$image"; then
    exit 0
  fi
  if ((attempt < attempts)); then
    echo "docker pull failed (attempt ${attempt} of ${attempts}); retrying in ${delay} s"
    sleep "$delay"
  fi
done
echo "::error::docker pull failed after ${attempts} attempts"
exit 1
