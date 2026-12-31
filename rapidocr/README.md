# RapidOCR CPU service

This branch builds the Linux amd64 service on GitHub Actions. It uses
the upstream CPU image at the digest in [Containerfile.rapidocr](../Containerfile.rapidocr)
and the service code from this fork. The upstream branch stays on `main`.

## Release and deployment

Push a reviewed change to `rapidocr`. The [workflow](../.github/workflows/rapidocr.yml)
builds the image and runs offline conversion tests before it publishes to GHCR.
Use `ghcr.io/fcki1984/docling-serve:<full-commit-sha>` for deployments.
The moving `rapidocr` tag follows the most recent passing build.
For a fixed deployment, use the GHCR digest from the publication log.

Keep the existing model cache, CPU and memory settings, service URL and idle
timeout. The CPU cleanup fix is in the image. Remove any bind mount that
replaces `docling_serve/idle_unload.py`. Keep the old image and previous
Compose configuration until the new service passes the readiness and file tests.

## Inputs

- LibreOffice runs headless with Docling's isolated profile for DOC, XLS, PPT,
  RTF and related templates. The image includes Noto Sans CJK.
- For Markdown with a page separator, the service places the separator
  between visible worksheets so that Open WebUI can cite the correct sheet.
- WPS, ET, DPS and related templates must contain compatible Office binary
  or Office Open XML data. XLSB uses the LibreOffice Calc import filter.
  Encrypted files and proprietary variants may require export to modern Office.
- OFD extracts the text layer in page order. It does not validate signatures,
  reconstruct all page layout or run OCR on image-only pages.
- HEIC and HEIF use the primary image. AVIF uses the first frame.
  Static SVG accepts basic shapes, text and local gradients. Scripts,
  external resources, embedded images and reusable elements are rejected.
  All four formats use the image pipeline after conversion to PNG.
- Only RapidOCR runs. Both `auto` and `default` resolve to RapidOCR.
  Picture descriptions use separate request settings. Never commit API keys,
  private prompts or real user uploads.

The service accepts these extra formats through the ordinary document
conversion endpoints. Clients have their own upload and media routing rules.
Keep the default input list, or include the normalized target type when
restricting inputs. The adapter sends OFD to Markdown, pictures to the image
backend and office files to DOCX, XLSX or PPTX.

## Maintenance

Review the image digest, Docling version and the version-checked adapter
in [install.py](office_formats/install.py) together on upstream updates.
Refresh both LibreOffice checksums from The Document Foundation if the
release changes. The workflow verifies public fixtures, multi-document
failure handling, CPU cleanup, startup, OCR settings and Excel conversion.
It needs no production connection or credentials.

## Long PDF processing

The standard PDF pipeline converts at most 30 requested pages at a time
inside one conversion task. A range of 30 pages or less uses the original
pipeline. Images and VLM conversions keep their existing behavior.

Each range runs the configured OCR, layout, table and enrichment stages.
The worker merges the structured document in source order before exporting
Markdown and JSON. Source page numbers survive a non-default page range.
Parsed pages, intermediate predictions and render caches are released
between batches. The input, final document and any explicitly requested
output images still need memory. Heading structure, lists and tables that
span a boundary can be interrupted at that boundary.

An incomplete or failed batch gets one more attempt. A policy rejection,
unavailable source or expired document deadline stops the conversion.
The client receives a failure if a range still fails, so it cannot index
an incomplete document. Finished batches are reused within the job.
A new upload or a worker restart starts a new job. Remote picture
descriptions in the failed range may be requested again.

Open WebUI polls the asynchronous API. Its Docling API timeout includes
queueing and all batches together. Set it in the document settings
(for example, 3600 seconds). The server's synchronous wait setting
does not extend this client deadline. A client timeout can leave the job
running on the server. Avoid submitting duplicate long jobs while it runs.
