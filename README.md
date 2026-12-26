# greenvalley-docs — документация GreenValley International

Статический каталог PDF для сайта [greenvalley.by](https://greenvalley.by/), опубликованный на GitHub Pages:
**https://docs.greenvalley.by/**

- Источник публикации: ветка `main`. Workflow `.github/workflows/pages.yml` собирает сайт и кладёт готовые файлы в ветку `gh-pages` (корень). GitHub Pages должен быть включён на ветке `gh-pages`, каталог `/`.
- PDF, `favicon.ico` и `apple-touch-icon.png` хранятся в `main` в `.encoded/` как base64 и декодируются при сборке (`scripts/decode_site.py`), потому что загрузка через API передаёт только текст. В `gh-pages` лежат уже настоящие бинарные файлы.
- `CNAME` — пользовательский домен `docs.greenvalley.by`.
- `.nojekyll` — файлы отдаются как есть, без обработки Jekyll.
- `index.html` — страница каталога со ссылками на все PDF.
- `catalog.json` — каталог: модель, размеры до/после сжатия, SHA-256, старые ссылки Битрикс24 Диска и итоговый `new_url`.
- `mapping.json` — реестр «short_id Битрикс24 → постоянный путь PDF».
- `hardware/...`, `software/...` — сжатые и линеаризованные (Fast Web View) PDF.
- `scripts/optimize_pdf.sh`, `scripts/optimize_pdf.py` — конвейер сжатия и проверки.

Имена файлов — постоянные ссылки: `<hardware|software>/<линейка>/<модель>-ru.pdf` (латиница, kebab-case, без дат).
При новой ревизии брошюры заменяйте файл **с тем же именем**, чтобы ссылки на сайте не менялись.

## DNS

В зоне `greenvalley.by` на hoster.by:

| Имя | Тип | Значение |
|---|---|---|
| `docs` | CNAME | `ubuntuuser1986.github.io.` |

Важно: значение нужно указывать как полное имя с точкой в конце (`ubuntuuser1986.github.io.`), иначе панель допишет зону и получится `ubuntuuser1986.github.io.greenvalley.by`.

## Как добавить новую модель

Требуются `ghostscript`, `qpdf`, `poppler-utils` (`pdftotext`, `pdftoppm`, `pdfinfo`, `pdfimages`), Python 3 с `pikepdf` и `Pillow`.

1. Положите исходный PDF новой модели в любое место, например `/tmp/liair-v70.pdf`.
2. Запустите из корня репозитория:

   ```bash
   ./scripts/optimize_pdf.sh --add /tmp/liair-v70.pdf --path hardware/liair/liair-v70-ru.pdf --model "LiAir V70"
   ```

   Скрипт скопирует исходник в `originals/` (в публикацию не попадает, если не коммитить), добавит запись в `mapping.json`,
   сожмёт PDF, проверит текст, страницы и линеаризацию, положит результат в `hardware/liair/liair-v70-ru.pdf`
   и обновит `catalog.json`.
3. Добавьте ссылку на новый файл в `index.html` (в нужную линейку, с размером и числом страниц).
4. Проверьте результат: `verification-report.txt` и превью первой страницы в `_previews/`.
5. Закоммитьте и запушьте в `main` — GitHub Pages обновится автоматически.

Обновить существующую модель: тот же вызов `--add` с тем же `--path`.

Повторная обработка всех моделей из исходников Битрикс24 возможна только там, где лежат исходные файлы
(`mapping.json` → `source_dir`); в репозитории исходники не хранятся.
