# Convertly Desk

A Windows desktop app that converts between **~90 file formats**: images, audio,
video, documents, presentations, spreadsheets/data and PDFs. Drop in any mix of
files, pick what each should become, press **Convert**.
Files stay on your PC ([privacy policy](PRIVACY.md)).

Run from this source, the app is called *Universal Converter*; the Microsoft Store
version is *Convertly Desk*. They are the same program.

## Start

* **First time:** double-click `install.bat` (installs libraries, FFmpeg, and
  Desktop/Start-menu shortcuts).
* **Then:** open *Universal Converter* from the Desktop, or double-click
  `Universal Converter.pyw`.

## What converts to what

| From | To |
|---|---|
| **Images**: JPG, PNG, WebP, GIF, BMP, TIFF, ICO, HEIC/HEIF, AVIF, SVG, PSD, TGA, JP2, DDS, PPM/PGM/PBM, PCX | JPG, PNG, WebP, GIF, BMP, TIFF, ICO, HEIC, AVIF, PDF. Animated GIF also → MP4/MKV/MOV/WebM/AVI/WMV |
| **Audio**: MP3, WAV, FLAC, AAC, M4A, OGG, Opus, WMA, AIFF, AMR, AC3, MKA, CAF | MP3, WAV, FLAC, M4A, AAC, OGG, Opus, WMA, AIFF |
| **Video**: MP4, MKV, AVI, MOV, WebM, FLV, WMV, M4V, MPG, 3GP, TS, MTS, M2TS, VOB, OGV | MP4, MKV, MOV, WebM, AVI, WMV, GIF, and every audio format (extract the sound) |
| **Documents**: DOCX, DOC, DOCM, DOTX, ODT, RTF, TXT, Markdown, HTML, EPUB | PDF, DOCX, DOC, ODT, RTF, TXT, Markdown, HTML, EPUB, page images (PNG/JPG/WebP/TIFF) |
| **Presentations**: PPTX, PPT, PPS, PPSX, PPTM, ODP | PDF, PPTX, PPT, ODP, Word, TXT, Markdown, HTML, EPUB, slide images |
| **Spreadsheets & data**: XLSX, XLSM, XLS, ODS, CSV, TSV, JSON, XML | XLSX, XLS, ODS, CSV, TSV, JSON, XML, HTML, Markdown, PDF |
| **PDF & e-books**: PDF, XPS, OXPS, EPUB, FB2, CBZ | PDF (optimised/compressed), Word, TXT, HTML, Markdown, page images |

Select several files with PDF as the target and tick **Merge PDFs into one**
to get a single PDF (with a bookmark per file).

## Quality presets

| | Images | Audio | Video | PDF |
|---|---|---|---|---|
| **Best quality** (default) | JPG q100 4:4:4, lossless where possible | MP3 V0, AAC 320k, 24-bit kept | H.264 CRF 18 / VP9 CRF 24, streams copied when possible | lossless clean-up |
| **Balanced** | JPG q90 | MP3 V2, AAC 192k | CRF 23 | images ≤2200 px, JPEG 85 |
| **Smaller files** | JPG q78 | MP3 V5, AAC 128k | CRF 28, always re-encoded | images ≤1400 px, JPEG 70 |

## Things it gets right

* Photos are turned upright using the camera's rotation tag; EXIF and colour
  profiles are kept.
* Transparent images become JPG on white, not black.
* Animated GIF/WebP stay animated.
* MKV → MP4 and similar copy the streams instead of re-encoding when they
  already fit (instant, no quality loss). Every audio track is kept, and
  subtitles are kept or converted.
* CSV: delimiter and encoding are detected, and leading zeros (`00123`) and
  long IDs are never turned into numbers.
* Every sheet of a workbook is converted.
* Word/PowerPoint/Excel files use your installed Microsoft Office for exact
  layout. It runs hidden, with macros disabled, and never touches documents
  you have open. If Office gets stuck on a file it is closed and restarted
  automatically (after 5 minutes, plus 2 minutes per MB for big files), and
  Cancel stops an Office conversion at once. Half-written files never appear.
* Text files in any encoding: UTF-8/16, Windows Western, Japanese Shift-JIS,
  EUC-JP, Chinese, Korean, Cyrillic, Central European, Greek, Turkish.
* iPhone HEIC photos, including the newer HDR ones.
* Markdown/HTML that links to internet pictures: they are downloaded once
  (5 s limit each), so an offline computer never waits minutes.
* PDF → Word: faint watermarks and shaded table rows stay faint, and fonts
  the PDF does not name properly are replaced by a matching installed font.
* Multi-page TIFF scans → PDF keep every page, at the scan's real page size.
* Pictures too big for a format (WebP max 16383 px) are scaled to fit.
* Empty (0-byte) files are refused with a clear message.
* Existing files are never overwritten: `photo (1).jpg`, `photo (2).jpg`, …
* Each conversion tries the best engine first and falls back to the next one
  if it fails.

## Window tips

* Double-click a file's **Convert to** cell to change its format, or use the
  **Convert all** pickers to set a whole category at once.
* Right-click a file for more options. Double-click a finished file to show it
  in Explorer; double-click a failed one to see why.
* Converting again only processes files that aren't done yet (failed files
  are retried).
* **About** shows which tools are installed; ◐ switches light/dark mode.

## Command line

```
python -m uniconv photo.heic report.docx -t pdf -o out
python -m uniconv "C:\Photos" -t jpg -q balanced
python -m uniconv a.pdf b.jpg c.docx -t pdf --merge
python -m uniconv --formats song.flac          # what can this become?
python -m uniconv --tools                      # installed engines
```

## Engines

| Engine | Used for |
|---|---|
| FFmpeg | audio, video, GIF |
| Pillow + pillow-heif | images, HEIC |
| PyMuPDF | PDF, SVG, XPS, e-books |
| pdf2docx | PDF → Word |
| pandas | spreadsheets and data |
| Pandoc (bundled) | Markdown, HTML, EPUB, slides to text; Word/ODT/RTF when Office is missing |
| Microsoft Edge (part of Windows) | Web pages and Markdown to PDF; other documents when Office is missing |
| Microsoft Word / PowerPoint / Excel | exact-layout Office conversions (optional) |

## Tests

```
python tests/make_samples.py SAMPLES        # one sample of every input format
python tests/test_matrix.py SAMPLES OUT     # converts every sample to every target and validates each result
python tests/test_gui.py SAMPLES OUT        # drives the real window, incl. cancel
python tests/test_edge.py SAMPLES OUT       # password PDFs, corrupt files, Japanese paths, merge...
python tests/test_handover.py            # files opened while a window is opening or closing
python tests/test_stress.py WORK --part odd # odd and broken files (encodings, sizes, modes, ...)
python tests/test_stress.py WORK --part many|large [--mov PHONE.MOV] [--movie FILM.mkv]
python tests/test_real.py LIST.txt OUT      # your own files: checks orientation, duration, words
```

Set `UNICONV_NO_OFFICE=1` to test as a PC without Microsoft Office, and
`UNICONV_ROOT` to test the packaged app instead of this folder.

## Microsoft Store

`store/` builds the Store package and holds the listing text, screenshots and
privacy policy. Start with `store/README.md`.

## Licence

GNU AGPL v3 or later (see `LICENSE`), as PyMuPDF and pdf2docx require.

## Limits

* Scanned PDFs have no text layer, so PDF → text/Word gives only images (no
  OCR).
* PDF → Word rebuilds the layout: simple documents come out very close;
  complex forms can have text boxes that are slightly too small (the text is
  all there), and bold/italic is lost when the PDF's font has no real name.
* Video to WebM (VP9) at 4K is slow: roughly 15× the video's length.
* HDR video becomes normal (SDR) video when re-encoded; colours are not
  tone-mapped.
* Without Microsoft Office: old `.doc`/`.ppt`/`.odp` files cannot be read,
  `.doc`/`.ppt`/`.odp`/`.xls` cannot be written, and Word files and slides are
  converted from their text, tables and pictures, not their exact design.
