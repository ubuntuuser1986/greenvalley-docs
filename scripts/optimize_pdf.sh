#!/usr/bin/env bash
# Конвейер сжатия/линеаризации/верификации PDF greenvalley.by. Все аргументы передаются в optimize_pdf.py (--help).
set -euo pipefail
cd "$(dirname "$0")"
exec python3 ./optimize_pdf.py "$@"
