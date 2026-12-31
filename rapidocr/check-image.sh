#!/bin/bash
set -euo pipefail
image=$1
fixtures=$(mktemp -d)
container=docling-check-$$
cleanup() {
    if [[ $? != 0 ]]; then
        docker logs --tail 120 "$container" 2>&1 || true
    fi
    docker rm -f "$container" >/dev/null 2>&1 || true
    rm -rf "$fixtures"
}
trap cleanup EXIT
bash rapidocr/fixtures.sh "$fixtures"
chmod 755 "$fixtures"
opts=(--network none --memory 6g --memory-swap 6g --security-opt=no-new-privileges
      -e HF_HUB_OFFLINE=1 -e OMP_NUM_THREADS=2 -e OPENBLAS_NUM_THREADS=1)
docker run --rm "${opts[@]}" -v "$fixtures:/fixtures:ro" -v "$PWD/rapidocr/tests:/tests:ro" \
    --entrypoint python "$image" -PB -m unittest discover -s /tests -v
docker run -d --name "$container" "${opts[@]}" -e DOCLING_SERVE_ENG_LOC_NUM_WORKERS=1 \
    -e DOCLING_SERVE_ENG_LOC_SHARE_MODELS=true -e DOCLING_SERVE_LOAD_MODELS_AT_BOOT=true \
    -v "$fixtures:/fixtures:ro" "$image"
for attempt in {1..90}; do
    if docker exec "$container" curl -fsS http://localhost:5001/ready >/dev/null 2>&1; then
        break
    fi
    if [[ $(docker inspect -f '{{.State.Running}}' "$container") != true || $attempt == 90 ]]; then
        exit 1
    fi
    sleep 2
done
docker exec -i "$container" python - <<'PY'
import importlib.util
import shutil
from pathlib import Path
import requests

base = "http://127.0.0.1:5001"
ocr = requests.get(base + "/v1/capabilities", timeout=10).json()["stages"]["ocr"]
assert ocr["default"] == "rapidocr", ocr
assert {p["id"] for p in ocr["presets"]} == {"default", "rapidocr", "auto"}, ocr
assert not shutil.which("tesseract")
assert not any(importlib.util.find_spec(m) for m in ("easyocr", "tesserocr"))
data = Path("/fixtures/sample.xls").read_bytes()
for preset in ["auto", "rapidocr"]:
    r = requests.post(base + "/v1/convert/file", timeout=120,
        data={"ocr_preset": preset, "to_formats": "md"},
        files={"files": ("test.xls", data, "application/vnd.ms-excel")})
    print("Excel response", preset, r.status_code, flush=True)
    if not r.ok:
        print(r.text[:500], flush=True)
    r.raise_for_status()
    doc = r.json()
    assert doc["status"] == "success", doc.get("errors")
    assert "freshwater ducks" in doc["document"]["md_content"]
    print("Excel upload OK", preset)
PY
