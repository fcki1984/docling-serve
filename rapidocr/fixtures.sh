#!/bin/bash
# Fetch only public, immutable test data. Never copy deployment uploads to CI.
set -euo pipefail
mkdir -p "$1"
cd "$1"
repo=https://raw.githubusercontent.com
docling="$repo/docling-project/docling/c8222775a7f34394139b5583abe13a7664f72556/tests/data"
for ext in doc xls ppt rtf; do
    curl -fsSL --retry 3 "$docling/$ext/sources/legacy_sample.$ext" -o "sample.$ext"
done
curl -fsSL --retry 3 "$repo/pandas-dev/pandas/6a62687c20d5b8421cf86fed6cde04e84a9209a1/pandas/tests/io/data/excel/test2.xlsb" -o sample.xlsb
sha256sum -c - <<'CHECKSUMS'
2cdaabb346fc7a013e91a03cf5211e7a9cc0154c06d4825fb01d9101923a12d4  sample.doc
d436b2d8b94f3fb4c9ef02fe646a59c7f045626b6719a6011b4444acebee9048  sample.ppt
5898fda10c935ba1333722d66b11732e43a4d98296c5169d7a50238bd319f7ee  sample.rtf
dc9ddd5d964c360bcb7400427c2b8d004b9a73a5b716997b2981aadcf33f4306  sample.xls
741cb561a1a6719628732192b9f5483412b8d93eeec6c7f39bf80f3446a9ccc2  sample.xlsb
CHECKSUMS
