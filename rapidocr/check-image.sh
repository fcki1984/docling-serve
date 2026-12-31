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

# Use WebUI's asynchronous upload path, starting at page 2 and crossing
# a batch boundary. Most pages are intentionally blank.
import time
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
font=ImageFont.truetype('/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc', 34, index=2)
pages=[]
for n in range(1,33):
    page=Image.new("RGB",(580,410),"white")
    if n in (1,2,31,32):
        draw=ImageDraw.Draw(page)
        draw.text((40,90),f"测试编号  {83000+n}",fill="black",font=font)
        draw.text((40,190),"中文阅读与数字识别",fill="black",font=font)
    pages.append(page)
buf=BytesIO()
pages[0].save(buf,"PDF",save_all=True,append_images=pages[1:],resolution=100)
buf.seek(0)
form = {"to_formats": ["md", "json"], "md_page_break_placeholder": "\f",
        "page_range": ["2", "32"], "ocr_preset": "rapidocr",
        "do_ocr": "true", "include_images": "false", "include_page_images": "false",
        "do_pdf_heading_hierarchy": "true", "pdf_backend": "dlparse_v4"}
r = requests.post(base + "/v1/convert/file/async", timeout=30, data=form,
    files={"files": ("scan.pdf",buf,"application/pdf")})
r.raise_for_status()
task_id = r.json()["task_id"]
deadline = time.monotonic() + 240
while r.json()["task_status"] in ("pending", "started"):
    assert time.monotonic() < deadline
    time.sleep(2)
    r = requests.get(base + "/v1/status/poll/" + task_id, timeout=30)
    r.raise_for_status()
r = requests.get(base + "/v1/result/" + task_id, timeout=30)
r.raise_for_status()
response = r.json()
assert response["status"] == "success", response.get("errors")
doc = response["document"]
assert sorted(map(int, doc["json_content"]["pages"])) == list(range(2, 33))
pieces = [s for s in doc["md_content"].split("\f") if s.strip()]
assert len(pieces) == 3, pieces
for page, piece in zip((2,31,32), pieces, strict=True):
    assert str(83000+page) in piece.replace(" ", ""), pieces
print("PDF upload OK: 31 pages, correct OCR on both sides of the batch boundary")
PY
