#!/usr/bin/env bash
# Run a candidate pair together. No published ports, host mounts or live data.
# With SMOKE_LOG set (the deployment worker sets it) every step and every
# command is traced into that file, because an unattended run has nowhere else
# to leave evidence — the worker journals only the exit status.
set -euo pipefail
if [ -n "${SMOKE_LOG:-}" ]; then
    : > "$SMOKE_LOG"
    exec >>"$SMOKE_LOG" 2>&1
    PS4='+ $(date -u +%H:%M:%S) '
    set -x
fi
site=${1:?site image}
api=${2:?upload API image}
revision=${3:?full Git revision}
[[ $revision =~ ^[a-f0-9]{40}$ ]] || exit 2
id="cookbook-smoke-$(cat /proc/sys/kernel/random/uuid)"
cleanup() {
    docker rm -fv "$id-site" "$id-api" >/dev/null 2>&1 || :
    docker network rm "$id" >/dev/null 2>&1 || :
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker network create --internal "$id" >/dev/null
opts=(--pull never --network "$id" --cap-drop ALL --security-opt no-new-privileges)
docker run -d "${opts[@]}" --name "$id-api" --network-alias upload-api \
    --read-only --tmpfs /tmp --tmpfs /data/uploads:uid=10001,gid=10001,mode=0700 "$api" >/dev/null
docker run -d "${opts[@]}" --name "$id-site" --network-alias site "$site" >/dev/null
docker exec "$id-site" nginx -t
docker exec -i "$id-api" python - "${revision:0:12}" <<'PY'
import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

base = 'http://site:8789'
for attempt in range(30):
    try:
        with urlopen(base + '/api/health', timeout=2) as response:
            assert json.load(response) == {'status': 'ok'}
        break
    except (URLError, TimeoutError):
        if attempt == 29:
            raise
        time.sleep(1)
with urlopen(base + '/', timeout=5) as response:
    assert f'Build <code>{sys.argv[1]}</code>' in response.read().decode(), 'wrong site revision'
try:
    urlopen(base + '/admin/api/session', timeout=5)
except HTTPError as error:
    assert error.code == 401, error.code
else:
    raise SystemExit('anonymous admin request was accepted')
print('Site revision, proxied API health and anonymous admin refusal verified.')
PY
