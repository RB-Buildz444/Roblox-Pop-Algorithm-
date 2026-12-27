#!/usr/bin/env bash
# For the hosted Ubuntu runner. Cache model data only. Never reuse system files.
set -euo pipefail
: "${RUNNER_TEMP:?Missing runner temp}"
: "${OLLAMA_HOST:?Set a dedicated runner address}"
model=${COLLECTOR_VISION_MODEL:-qwen2.5vl:3b}

# The installer can start its own system service on port 11434. Use a separate
# process so our model directory belongs to the same user as actions/cache.
curl -fsSL --retry 2 https://ollama.com/install.sh | sh
export OLLAMA_MODELS="$HOME/.ollama/models"
log="$RUNNER_TEMP/collector-ollama.log"
ollama serve >"$log" 2>&1 </dev/null &
server=$!
cleanup() {
  kill "$server" 2>/dev/null || true
  wait "$server" 2>/dev/null || true
  tail -n 15 "$log" >&2
}
trap cleanup EXIT
for _ in {1..30}; do
  kill -0 "$server"
  if ollama list >/dev/null 2>&1; then break; fi
  sleep 1
done
kill -0 "$server"
ollama pull "$model"
# /api/version and a model listing both succeed with a broken inference runtime.
python3 - <<'PY'
import json
import os
import vision

reply = vision.ollama_generate(
    'Return the JSON object {"ready": true}.',
    model=os.getenv(vision.MODEL_ENV) or vision.DEFAULT_MODEL,
    timeout=90, options={"num_predict": 32, "num_ctx": 8192},
    schema={"type": "object", "properties": {"ready": {"type": "boolean"}},
            "required": ["ready"], "additionalProperties": False},
)
if json.loads(reply).get("ready") is not True:
    raise RuntimeError("Ollama did not return the requested structured reply")
print("Ollama generated a valid JSON reply.")
PY
# Keep the healthy server alive for the vision and idea steps.
trap - EXIT
