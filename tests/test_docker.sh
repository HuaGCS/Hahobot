#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# Everything lives inside one disposable container. CI only needs loopback.
network=${HAHOBOT_TEST_NETWORK:-none}
docker network inspect "$network" >/dev/null
scratch=$(mktemp -d)
image="hahobot-smoke:${scratch##*/}"
cleanup() {
    if [[ -s $scratch/cid ]]; then
        docker container rm -f "$(cat "$scratch/cid")" >/dev/null 2>&1 || true
    fi
    if [[ -s $scratch/iid ]]; then
        docker image rm "$image" >/dev/null || true
    fi
    rm -f "$scratch"/{cid,iid,default.json,bwrap.json}
    rmdir "$scratch"
}
trap cleanup EXIT

docker compose --profile cli config --format json > "$scratch/default.json"
docker compose -f docker-compose.yml -f docker-compose.bwrap.yml --profile cli config --format json > "$scratch/bwrap.json"
python3 - "$scratch" <<'PY'
import json
import sys
from pathlib import Path

def services(name):
    return json.loads((Path(sys.argv[1]) / name).read_text())["services"]

default = services("default.json")
override = services("bwrap.json")
for name, service in default.items():
    assert service["cap_drop"] == ["ALL"]
    assert not service.get("cap_add")
    assert not service.get("security_opt")
    if name != "hahobot-gateway":
        assert service == override[name]
gateway = override["hahobot-gateway"]
assert gateway["cap_add"] == ["SYS_ADMIN"]
assert set(gateway["security_opt"]) == {"apparmor=unconfined", "seccomp=unconfined"}
PY

# Optional arguments are forwarded to docker build (for example, a build proxy).
docker build "$@" --iidfile "$scratch/iid" --tag "$image" .
docker run --rm --cidfile "$scratch/cid" --network "$network" --cap-drop ALL \
    --entrypoint /bin/sh -i "$image" -eu <<'SH'
test "$(id -u)" != 0
test "$(pwd)" = "$HOME"
test ! -e /app/hahobot
entrypoint.sh onboard
entrypoint.sh status > /tmp/hahobot-status
cat /tmp/hahobot-status
for field in 'hahobot Status' 'Config:' 'Workspace:' 'Model:' 'OpenRouter:' 'Anthropic:' 'OpenAI:'; do
    grep -Fq "$field" /tmp/hahobot-status
done
nanobot --version
openclaw --version
python -m nanobot --version
python -m hahobot --version
node --version
npm --version

python - <<'PY'
from pathlib import Path

import hahobot
from nanobot import Nanobot
from hahobot.config.loader import load_config, save_config

package_root = Path(hahobot.__file__).parent
assert package_root.is_relative_to("/opt/hahobot-venv")
assert (package_root / "bridge" / "package-lock.json").is_file()
assert (package_root / "templates" / "AGENTS.md").is_file()
config = load_config()
assert config.workspace_path.is_dir()
config.agents.defaults.model = "openai/smoke"
config.providers.openai.api_key = "smoke-test-only"
config.providers.openai.api_base = "http://127.0.0.1:9/v1"
config.api.auth_key = "smoke-test-only"
save_config(config)
PY

entrypoint.sh serve --host 127.0.0.1 --port 8900 &
api_pid=$!
trap 'kill "$api_pid" 2>/dev/null || true; wait "$api_pid" || true' EXIT
curl --noproxy '*' -fsS --retry 20 --retry-connrefused --retry-delay 1 \
    http://127.0.0.1:8900/health -o /tmp/hahobot-health
python -c 'import json; assert json.load(open("/tmp/hahobot-health"))["status"] == "ok"'
curl --noproxy '*' -fsS -H 'Authorization: Bearer smoke-test-only' \
    http://127.0.0.1:8900/v1/models -o /tmp/hahobot-models
python -c 'import json; assert json.load(open("/tmp/hahobot-models"))["data"][0]["id"] == "openai/smoke"'
SH
echo "Hahobot Docker smoke passed"
