#!/usr/bin/env python3
"""
Конвейер подготовки PDF greenvalley.by для публикации на docs.*:

  1) сжатие Ghostscript (pdfwrite, /ebook, 150 dpi);
  2) проверка кандидата: если Ghostscript испортил текст/шрифты (сравнение слов,
     извлечённых pdftotext по каждой странице) или не уменьшил размер —
     запасной путь «font-safe»: пережимаются только картинки (pikepdf + Pillow,
     до 150 dpi, JPEG q=80), шрифты и текстовые операторы не трогаются;
     если и он не меньше оригинала — берётся оригинал;
  3) линеаризация qpdf --linearize (Fast Web View);
  4) верификация: qpdf --check, линеаризация, число страниц, рендер 1-й страницы
     (pdftoppm) в _previews/, сверка текста всех страниц с оригиналом;
  5) catalog.json + verification-report.txt.

Использование:
  ./scripts/optimize_pdf.sh                 # обработать все записи mapping.json
  ./scripts/optimize_pdf.sh --only hardware/liair/liair-x4-plus-ru.pdf
  ./scripts/optimize_pdf.sh --add SRC.pdf --path hardware/liair/liair-v70-ru.pdf --model "LiAir V70" [--short-id ID]
                                    # добавить/обновить одну модель в mapping.json и обработать её

Исходники никогда не изменяются (SHA-256 проверяется до и после).
Результат: <корень репозитория>/<hardware|software>/<линейка>/<имя>.pdf
"""
import argparse, hashlib, json, os, re, shutil, subprocess, sys, tempfile, datetime, io
from collections import Counter
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent  # корень репозитория (скрипт лежит в scripts/)
MAPPING = BASE / "mapping.json"
DOCS = BASE  # PDF публикуются из корня: /hardware/... и /software/...
PREVIEWS = BASE / "_previews"
CATALOG = BASE / "catalog.json"
TARGET_BASE_URL = "https://docs.greenvalley.by/"
REPORT = BASE / "verification-report.txt"

GS_ARGS = ["-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.5", "-dPDFSETTINGS=/ebook",
           "-dColorImageResolution=150", "-dGrayImageResolution=150", "-dMonoImageResolution=300",
           "-dNOPAUSE", "-dQUIET", "-dBATCH"]
IMG_TARGET_DPI = 150
IMG_JPEG_QUALITY = 80
# Допустимая доля изменившихся слов на странице (мелкие артефакты извлечения текста, напр. разрыв слова).
TEXT_DIFF_TOLERANCE = 0.03
PATH_RE = re.compile(r"^(hardware|software)/[a-z0-9-]+/[a-z0-9]+(-[a-z0-9]+)*\.pdf$")


def run(cmd):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pdfinfo(p):
    r = run(["pdfinfo", str(p)])
    info = {}
    for line in r.stdout.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info[k.strip()] = v.strip()
    return info


def is_linearized(p):
    # poppler >= 24 печатает "Optimized: yes" вместо "Linearized: yes"; надёжнее спросить qpdf.
    info = pdfinfo(p)
    if info.get("Linearized", "").lower() == "yes" or info.get("Optimized", "").lower() == "yes":
        return True
    r = run(["qpdf", "--check-linearization", str(p)])
    return r.returncode == 0


def mb(n):
    return round(n / 1_000_000, 3)


def page_tokens(p, pg):
    r = run(["pdftotext", "-q", "-f", str(pg), "-l", str(pg), str(p), "-"])
    return r.stdout.split()


def text_integrity(orig, cand, pages):
    """Сравнивает мультимножества слов постранично. Возвращает (ok, max_diff_ratio, детали)."""
    worst = 0.0
    details = []
    for pg in range(1, pages + 1):
        a = Counter(page_tokens(orig, pg))
        b = Counter(page_tokens(cand, pg))
        if a == b:
            continue
        diff = sum((a - b).values()) + sum((b - a).values())
        ratio = diff / max(1, sum(a.values()) + sum(b.values()))
        worst = max(worst, ratio)
        details.append({"page": pg, "diff_ratio": round(ratio, 4),
                        "lost": dict(list((a - b).items())[:8]), "added": dict(list((b - a).items())[:8])})
    return worst <= TEXT_DIFF_TOLERANCE, round(worst, 4), details


def render_first(src, out_png_base):
    r = run(["pdftoppm", "-png", "-singlefile", "-f", "1", "-l", "1", "-r", "72", str(src), str(out_png_base)])
    p = Path(str(out_png_base) + ".png")
    return r.returncode == 0 and p.exists() and p.stat().st_size > 0, p


def fontsafe_compress(src, dst):
    """Пережимает только растровые картинки; шрифты/текст не изменяются."""
    import pikepdf
    from pikepdf import Name
    from PIL import Image

    ppi = {}
    for line in run(["pdfimages", "-list", str(src)]).stdout.splitlines()[2:]:
        parts = line.split()
        if len(parts) < 15 or parts[2] != "image":
            continue
        try:
            oid = int(parts[10]); xp = float(parts[12]); yp = float(parts[13])
        except ValueError:
            continue
        ppi[oid] = max(ppi.get(oid, 0), xp, yp)

    pdf = pikepdf.Pdf.open(str(src))
    seen = set()
    changed = 0
    for obj in pdf.objects:
        try:
            if not isinstance(obj, pikepdf.Stream) or obj.get("/Subtype") != Name.Image:
                continue
        except Exception:
            continue
        if obj.objgen in seen:
            continue
        seen.add(obj.objgen)
        if obj.get("/ImageMask") == True:
            continue
        flt = obj.get("/Filter")
        flts = [str(f) for f in flt] if isinstance(flt, pikepdf.Array) else ([str(flt)] if flt is not None else [])
        if any(f in ("/JPXDecode", "/CCITTFaxDecode", "/JBIG2Decode") for f in flts):
            continue
        old = len(obj.read_raw_bytes())
        try:
            im = pikepdf.PdfImage(obj).as_pil_image()
        except Exception:
            continue
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        p = ppi.get(obj.objgen[0], 0)
        if p > IMG_TARGET_DPI * 1.05:
            s = IMG_TARGET_DPI / p
            im = im.resize((max(1, round(im.size[0] * s)), max(1, round(im.size[1] * s))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=IMG_JPEG_QUALITY, optimize=True)
        new = buf.getvalue()
        if len(new) < old * 0.95:
            obj.write(new, filter=Name.DCTDecode)
            obj.ColorSpace = Name.DeviceGray if im.mode == "L" else Name.DeviceRGB
            obj.BitsPerComponent = 8
            obj.Width, obj.Height = im.size
            if "/Decode" in obj:
                del obj["/Decode"]
            changed += 1
    pdf.save(str(dst), compress_streams=True, recompress_flate=True,
             object_stream_mode=pikepdf.ObjectStreamMode.generate)
    return changed


def process(entry, src, tmpdir):
    rel = entry["path"]
    res = {"path": rel, "errors": [], "warnings": [], "notes": []}
    if not PATH_RE.match(rel):
        res["errors"].append("путь не соответствует шаблону <hardware|software>/<line>/<kebab-case>.pdf")
        return res
    if not src.exists():
        res["errors"].append(f"исходник не найден: {src}")
        return res
    if src.read_bytes()[:5] != b"%PDF-":
        res["errors"].append("исходник не PDF")
        return res

    src_sha_before = sha256(src)
    info_o = pdfinfo(src)
    pages_o = int(info_o.get("Pages", "0") or 0)
    size_o = src.stat().st_size
    stem = Path(rel).stem

    # 1) Ghostscript
    gs_out = tmpdir / f"{stem}.gs.pdf"
    g = run(["gs", *GS_ARGS, f"-sOutputFile={gs_out}", str(src)])
    gs_ok = g.returncode == 0 and gs_out.exists() and gs_out.stat().st_size > 0
    gs_size = gs_out.stat().st_size if gs_ok else None
    gs_text_ok = None
    gs_text_diff = None
    chosen = None
    method = None

    if gs_ok:
        gs_text_ok, gs_text_diff, gs_details = text_integrity(src, gs_out, pages_o)
        if gs_size < size_o and gs_text_ok:
            chosen, method = gs_out, "ghostscript+qpdf-linearize"
        elif not gs_text_ok:
            res["notes"].append(f"Ghostscript исказил текст (макс. расхождение слов на странице {gs_text_diff*100:.1f}%); "
                                "применён запасной путь font-safe (пережаты только картинки)")
            res["gs_text_diff_details"] = gs_details
        else:
            res["notes"].append(f"сжатый Ghostscript файл не меньше оригинала ({gs_size} >= {size_o}); пробуем font-safe")
    else:
        res["warnings"].append(f"Ghostscript не смог обработать файл (код {g.returncode}); пробуем font-safe")

    # 2) font-safe fallback
    fs_size = None
    if chosen is None:
        fs_out = tmpdir / f"{stem}.fs.pdf"
        try:
            fontsafe_compress(src, fs_out)
            fs_size = fs_out.stat().st_size
            fs_ok, fs_diff, _ = text_integrity(src, fs_out, pages_o)
            if fs_size < size_o and fs_ok:
                chosen, method = fs_out, "fontsafe-image-recompress+qpdf-linearize"
            else:
                res["notes"].append(f"font-safe не подошёл (размер {fs_size}, текст ok={fs_ok}); взят оригинал")
        except Exception as e:
            res["warnings"].append(f"font-safe не выполнен: {e}")
        if chosen is None:
            chosen, method = src, "original+qpdf-linearize"

    # 3) линеаризация
    lin_out = tmpdir / f"{stem}.lin.pdf"
    q = run(["qpdf", "--linearize", str(chosen), str(lin_out)])
    if q.returncode not in (0, 3) or not lin_out.exists():
        res["errors"].append(f"qpdf --linearize: код {q.returncode}: {q.stderr.strip()[:300]}")
        return res
    if q.returncode == 3:
        res["notes"].append("qpdf --linearize: предупреждения входного файла (обработаны): " +
                            " ".join(q.stderr.split())[:200])

    out = DOCS / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(lin_out, out)
    size_n = out.stat().st_size
    if size_n > size_o:
        res["warnings"].append("итоговый файл больше оригинала")

    # 4) верификация
    c = run(["qpdf", "--check", str(out)])
    qpdf_check_ok = c.returncode in (0, 3)
    if c.returncode == 3:
        res["notes"].append("qpdf --check: предупреждения (не ошибки синтаксиса)")
    elif c.returncode != 0:
        res["errors"].append(f"qpdf --check: код {c.returncode}")

    info_n = pdfinfo(out)
    linearized = is_linearized(out)
    pages_n = int(info_n.get("Pages", "0") or 0)
    if not linearized:
        res["errors"].append("файл не линеаризован")
    if pages_n != pages_o or pages_n == 0:
        res["errors"].append(f"страниц: оригинал {pages_o}, итог {pages_n}")

    PREVIEWS.mkdir(parents=True, exist_ok=True)
    slug = rel.replace("/", "__")[:-4]
    preview_ok, prev = render_first(out, PREVIEWS / slug)
    if not preview_ok:
        res["errors"].append("рендер 1-й страницы не удался")

    txt_ok, txt_diff, txt_details = text_integrity(src, out, pages_o)
    if not txt_ok:
        res["errors"].append(f"текст отличается от оригинала (макс. {txt_diff*100:.1f}% слов на странице)")

    if sha256(src) != src_sha_before:
        res["errors"].append("исходник изменился во время обработки")

    res.update({
        "model": entry.get("model"),
        "line": entry.get("line"),
        "short_id": entry.get("short_id"),
        "original_filename": entry.get("original_filename"),
        "original_url": entry.get("original_url"),
        "source_file": str(src),
        "size_before_bytes": size_o,
        "size_before_mb": mb(size_o),
        "size_after_bytes": size_n,
        "size_after_mb": mb(size_n),
        "gs_size_bytes": gs_size,
        "gs_text_ok": gs_text_ok,
        "fontsafe_size_bytes": fs_size,
        "saved_bytes": size_o - size_n,
        "saved_percent": round((size_o - size_n) * 100.0 / size_o, 1) if size_o else None,
        "method": method,
        "pages": pages_n,
        "pages_original": pages_o,
        "linearized": linearized,
        "qpdf_check_ok": qpdf_check_ok,
        "qpdf_check_exit": c.returncode,
        "preview": str(prev.relative_to(BASE)) if preview_ok else None,
        "preview_ok": preview_ok,
        "text_check_ok": txt_ok,
        "text_max_diff_ratio": txt_diff,
        "sha256": sha256(out),
        "sha256_original": src_sha_before,
    })
    res["verified"] = not res["errors"] and qpdf_check_ok and linearized and preview_ok and txt_ok
    return res


def load_json(p, default=None):
    if Path(p).exists():
        return json.loads(Path(p).read_text(encoding="utf-8"))
    return default


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", action="append", help="обработать только указанный путь из mapping.json")
    ap.add_argument("--add", help="исходный PDF новой модели")
    ap.add_argument("--path", help="целевой путь, напр. hardware/liair/liair-v70-ru.pdf")
    ap.add_argument("--model", help="название модели")
    ap.add_argument("--short-id", help="short_id старой ссылки Битрикс24 (если есть)")
    args = ap.parse_args()

    for tool in ("gs", "qpdf", "pdfinfo", "pdftoppm", "pdftotext", "pdfimages"):
        if not shutil.which(tool):
            sys.exit(f"Не найден инструмент: {tool}. Установите: sudo apt-get install -y ghostscript qpdf poppler-utils")

    mapping = load_json(MAPPING)
    if args.add:
        if not args.path or not PATH_RE.match(args.path):
            sys.exit("--path обязателен и должен быть вида hardware/<line>/<kebab-case>.pdf")
        src_new = Path(args.add).resolve()
        originals = BASE / "originals" / args.path
        originals.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_new, originals)
        files = mapping["files"]
        ex = next((f for f in files if f["path"] == args.path), None)
        rec = ex if ex is not None else {}
        rec.update({"short_id": args.short_id or rec.get("short_id"), "model": args.model or rec.get("model"),
                    "line": args.path.split("/")[1], "path": args.path,
                    "source_override": str(originals.relative_to(BASE)),
                    "original_filename": rec.get("original_filename") or src_new.name})
        if ex is None:
            files.append(rec)
        MAPPING.write_text(json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        args.only = [args.path]

    inv = load_json((BASE / mapping["inventory_json"]).resolve(), {})
    inv_by_id = {f.get("short_id"): f for f in inv.get("unique_files", [])}
    links = inv.get("links", [])
    src_dir = (BASE / mapping["source_dir"]).resolve()

    paths = [f["path"] for f in mapping["files"]]
    if len(paths) != len(set(paths)):
        sys.exit("В mapping.json есть дубли путей")

    results = []
    with tempfile.TemporaryDirectory(prefix="gvpdf-") as td:
        tmpdir = Path(td)
        for entry in mapping["files"]:
            if args.only and entry["path"] not in args.only:
                continue
            entry = dict(entry)
            meta = inv_by_id.get(entry.get("short_id")) or {}
            entry.setdefault("original_filename", meta.get("filename"))
            entry.setdefault("original_url", meta.get("url"))
            if entry.get("source_override"):
                src = (BASE / entry["source_override"]).resolve()
            else:
                src = src_dir / f"{entry['short_id']}{mapping.get('source_ext', '.bin')}"
            r = process(entry, src, tmpdir)
            old = []
            for l in links:
                if entry.get("short_id") and l.get("short_id") == entry["short_id"]:
                    old.append({"url": l["url"], "page": l["source_page"], "block": l["block_id"],
                                "element": l["element"], "kind": l["link_kind"], "broken": False})
            for b in mapping.get("broken_links", []):
                if b["maps_to"] == entry["path"]:
                    old.append({"url": b["url"], "page": b["page"], "block": b["block"],
                                "element": "a", "kind": "inline_text_link", "broken": True,
                                "note": "битая ссылка; заменить на новый путь этого файла"})
            if not links and not old:
                prev_entry = next((f for f in load_json(CATALOG, {"files": []}).get("files", []) if f.get("path") == entry["path"]), None)
                if prev_entry:
                    old = prev_entry.get("old_links", [])
            r["old_links"] = old
            r["old_links_count"] = len(old)
            r["new_path"] = r["path"]
            r["new_url"] = TARGET_BASE_URL + r["path"]
            results.append(r)
            status = "OK" if r.get("verified") else "FAIL"
            print(f"[{status}] {entry['path']}: {r.get('size_before_bytes')} -> {r.get('size_after_bytes')} "
                  f"({r.get('saved_percent')}%), {r.get('method')}"
                  + (f" | NOTE: {'; '.join(r['notes'])}" if r["notes"] else "")
                  + (f" | WARN: {'; '.join(r['warnings'])}" if r["warnings"] else "")
                  + (f" | ERR: {'; '.join(r['errors'])}" if r["errors"] else ""), flush=True)

    prev = load_json(CATALOG, {"files": []})
    merged = {f["path"]: f for f in prev.get("files", [])}
    for r in results:
        merged[r["path"]] = r
    order = {p: i for i, p in enumerate(paths)}
    files_out = sorted((f for f in merged.values() if f["path"] in order), key=lambda f: order[f["path"]])

    tb = sum(f.get("size_before_bytes") or 0 for f in files_out)
    ta = sum(f.get("size_after_bytes") or 0 for f in files_out)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    catalog = {
        "generated_at_msk": now + " МСК",
        "site": "https://greenvalley.by",
        "target_base_url": TARGET_BASE_URL,
        "target_note": "Публикация: GitHub Pages, пользовательский домен docs.greenvalley.by; new_url = TARGET_BASE_URL + new_path.",
        "pipeline": "optimize_pdf.sh: gs pdfwrite /ebook 150dpi -> проверка текста -> (при проблеме) font-safe пережатие картинок -> qpdf --linearize -> проверки",
        "naming_rule": "<hardware|software>/<линейка>/<модель>-ru.pdf, латиница, kebab-case, без дат и '(1)' — ссылка постоянная, новая ревизия заменяет файл с тем же именем",
        "summary": {
            "files": len(files_out),
            "verified_ok": sum(1 for f in files_out if f.get("verified")),
            "total_before_bytes": tb, "total_before_mb": mb(tb),
            "total_after_bytes": ta, "total_after_mb": mb(ta),
            "saved_bytes": tb - ta,
            "saved_percent": round((tb - ta) * 100.0 / tb, 1) if tb else None,
            "methods": dict(Counter(f.get("method") for f in files_out)),
            "broken_links_mapped": len(mapping.get("broken_links", [])),
        },
        "files": files_out,
        "broken_links": [dict(b, new_path=b["maps_to"], new_url=TARGET_BASE_URL + b["maps_to"]) for b in mapping.get("broken_links", [])],
    }
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [f"Проверка PDF greenvalley.by — {now} МСК", ""]
    for f in files_out:
        lines.append(f"{'OK  ' if f.get('verified') else 'FAIL'} {f['path']}: {f.get('size_before_bytes')} -> {f.get('size_after_bytes')} байт "
                     f"(-{f.get('saved_percent')}%), стр. {f.get('pages_original')}->{f.get('pages')}, linearized={f.get('linearized')}, "
                     f"qpdf --check exit {f.get('qpdf_check_exit')}, preview={f.get('preview_ok')}, text_ok={f.get('text_check_ok')}, {f.get('method')}")
        for w in f.get("notes", []) + f.get("warnings", []):
            lines.append(f"      NOTE: {w}")
        for e in f.get("errors", []):
            lines.append(f"      ERR:  {e}")
    s = catalog["summary"]
    lines += ["", f"Итого: {s['files']} файлов, проверено OK {s['verified_ok']}; {tb} -> {ta} байт, экономия {s['saved_percent']}%"]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(lines[-1])
    sys.exit(0 if all(r.get("verified") for r in results) else 1)


if __name__ == "__main__":
    main()
