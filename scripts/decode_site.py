#!/usr/bin/env python3
"""Собирает публичный сайт GitHub Pages в _site/.

Бинарные файлы (PDF, favicon.ico, apple-touch-icon.png) хранятся в репозитории
в текстовом виде base64 в каталоге .encoded/ (крупные — частями *.b64.partNN),
потому что загрузка через API идёт текстом. Этот скрипт декодирует их обратно
и проверяет SHA-256 PDF по catalog.json.
"""
import base64, hashlib, json, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "_site"
ENC = ROOT / ".encoded"
SKIP_TOP = {".git", ".encoded", ".github", "_site", "originals", "_previews", "verification-report.txt"}

if SITE.exists():
    shutil.rmtree(SITE)
SITE.mkdir()

for item in ROOT.iterdir():
    if item.name in SKIP_TOP:
        continue
    dest = SITE / item.name
    if item.is_dir():
        shutil.copytree(item, dest)
    else:
        shutil.copy2(item, dest)

# Бинарники, закоммиченные напрямую через git, оставляем; повреждённые текстовой загрузкой удаляем.
catalog_sha = {f["path"]: f["sha256"] for f in json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))["files"]}
for p in list(SITE.rglob("*")):
    if p.is_file() and p.suffix.lower() in {".pdf", ".ico", ".png"}:
        rel = p.relative_to(SITE).as_posix()
        data = p.read_bytes()
        ok = data.startswith(b"%PDF") if p.suffix.lower() == ".pdf" else True
        if rel in catalog_sha:
            ok = hashlib.sha256(data).hexdigest() == catalog_sha[rel]
        if not ok:
            p.unlink()

decoded = []
if ENC.exists():
    groups = {}
    for p in ENC.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ENC).as_posix()
        if rel.endswith(".b64"):
            groups.setdefault(rel[:-4], []).append((0, p))
        elif ".b64.part" in rel:
            base, part = rel.split(".b64.part")
            groups.setdefault(base, []).append((int(part), p))
    for rel, parts in sorted(groups.items()):
        parts.sort()
        b64 = "".join(p.read_text().strip() for _, p in parts)
        data = base64.b64decode(b64)
        out = SITE / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        decoded.append(rel)

catalog = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
errors = []
for f in catalog["files"]:
    p = SITE / f["path"]
    if not p.exists():
        errors.append(f"нет файла {f['path']}")
        continue
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha != f["sha256"] or len(data) != f["size_after_bytes"]:
        errors.append(f"не совпадает {f['path']}: {len(data)} байт sha {sha}")
pdfs = list(SITE.rglob("*.pdf"))
if len(pdfs) != len(catalog["files"]):
    errors.append(f"PDF в _site: {len(pdfs)}, в catalog.json: {len(catalog['files'])}")
for need in ("index.html", "favicon.svg", "favicon.ico", "CNAME", ".nojekyll"):
    if not (SITE / need).exists():
        errors.append(f"нет {need}")

print(f"Декодировано файлов: {len(decoded)}; PDF: {len(pdfs)}; сумма PDF: {sum(p.stat().st_size for p in pdfs)} байт")
if errors:
    print("ОШИБКИ:")
    print("\n".join(errors))
    sys.exit(1)
print("OK")
