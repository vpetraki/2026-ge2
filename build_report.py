#!/usr/bin/env python3
"""Build a print-ready PDF from README.md, including remote GitHub images.

Run in the GitHub Actions workflow. Requirements:
  pandoc; pip install requests beautifulsoup4 pillow playwright
  python -m playwright install chromium
"""
from __future__ import annotations

import base64
import mimetypes
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
MARKDOWN = ROOT / "README.md"
PDF = ROOT / "SDY60_2ERG_PETRAKI_VASILIKI.pdf"

CSS = """
@page { size: A4; margin: 17mm 16mm 18mm 16mm; }
html { font-family: 'DejaVu Sans', 'Arial', sans-serif; color: #23322c;
       font-size: 10px; line-height: 1.48; }
body { margin: 0; }
h1, h2, h3, h4 { color: #225842; break-after: avoid-page; line-height: 1.26; }
h1 { font-size: 23px; border-bottom: 2px solid #34775d; padding-bottom: 9px; }
h2 { font-size: 17px; border-bottom: 1px solid #d5e0d9; padding-bottom: 5px;
     margin-top: 21px; }
h3 { font-size: 14px; margin-top: 16px; }
h4 { font-size: 12px; }
p { margin: 7px 0; text-align: justify; }
a { color: #146aa5; text-decoration: none; overflow-wrap: anywhere; }
table { width: 100%; border-collapse: collapse; margin: 9px 0 15px;
        table-layout: fixed; font-size: 9px; }
th, td { padding: 6px; border: 1px solid #d0dad4; vertical-align: top;
         overflow-wrap: anywhere; }
th { background: #e7f1eb; }
tr { break-inside: avoid; }
td p { text-align: center; }
img { max-width: 100%; height: auto; object-fit: contain; }
td img { display: block; margin: 0 auto; max-width: 100%; height: auto; }
ul, ol { padding-left: 22px; }
li { margin: 3px 0; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; }
code { font-family: 'DejaVu Sans Mono', monospace; font-size: 9px; }
blockquote { border-left: 3px solid #88b29a; padding-left: 10px; margin-left: 0; }
"""

def suffix_for(response: requests.Response, url: str) -> str:
    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    by_type = {
        "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
        "image/gif": ".gif", "image/svg+xml": ".svg", "image/bmp": ".bmp",
    }
    suffix = by_type.get(content_type)
    if suffix:
        return suffix
    possible = Path(urlparse(url).path).suffix.lower()
    if possible in {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif", ".bmp"}:
        return possible
    raise RuntimeError(f"Unknown image format ({content_type}) at {url}")

def validate_image(path: Path) -> None:
    if path.suffix == ".svg":
        if "<svg" not in path.read_text(encoding="utf-8", errors="ignore"):
            raise RuntimeError(f"Invalid SVG: {path.name}")
    else:
        with Image.open(path) as im:
            im.verify()

def main() -> None:
    if not MARKDOWN.is_file():
        raise FileNotFoundError(f"Missing file: {MARKDOWN}")

    with tempfile.TemporaryDirectory(prefix="smartfarm_pdf_") as folder:
        work = Path(folder)
        page_file = work / "report.html"
        subprocess.run(
            ["pandoc", str(MARKDOWN), "--from=markdown+raw_html",
             "--to=html5", "--standalone", "-o", str(page_file)],
            check=True,
        )
        soup = BeautifulSoup(page_file.read_text(encoding="utf-8"), "html.parser")
        if soup.head is None:
            raise RuntimeError("Pandoc did not generate a complete HTML document.")
        style_tag = soup.new_tag("style")
        style_tag.string = CSS
        soup.head.append(style_tag)
        if soup.title:
            soup.title.string = "ΣΔΥ60 – Γραπτή Εργασία 2 – SmartFarm"

        images = soup.select("img[src]")
        session = requests.Session()
        session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; SmartFarmPDF/1.0)"})
        errors = []
        downloaded = {}

        for index, tag in enumerate(images, start=1):
            url = tag.get("src", "").strip()
            if url.startswith(("https://", "http://")):
                if url not in downloaded:
                    try:
                        response = session.get(url, timeout=40)
                        response.raise_for_status()
                        if not response.content:
                            raise ValueError("Empty file received.")
                        suffix = suffix_for(response, url)
                        file_path = work / f"image_{index:02d}{suffix}"
                        file_path.write_bytes(response.content)
                        validate_image(file_path)
                        downloaded[url] = file_path
                    except Exception as exc:
                        errors.append(f"{url}\n  {type(exc).__name__}: {exc}")
                        continue
                image_file = downloaded[url]
            else:
                image_file = (ROOT / url).resolve()
                if not image_file.is_file():
                    errors.append(f"Local image does not exist: {url}")
                    continue
            mime = mimetypes.guess_type(image_file.name)[0] or "image/png"
            tag["src"] = f"data:{mime};base64," + base64.b64encode(image_file.read_bytes()).decode("ascii")

            # Keep original sizes where appropriate while preventing page overflow.
            if tag.get("width") and re.fullmatch(r"\d+", str(tag["width"])):
                tag["style"] = (
                    tag.get("style", "") + f";width:{tag['width']}px;max-width:100%;height:auto"
                )

        if errors:
            raise RuntimeError(
                "PDF cannot be generated: some images were not downloaded.\n"
                + "\n".join(errors)
            )

        page_file.write_text(str(soup), encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1200, "height": 900}, device_scale_factor=1)
            page.set_content(str(soup), wait_until="load", timeout=120000)
            page.emulate_media(media="print")
            missing = page.evaluate("""
                () => [...document.querySelectorAll('img')].filter(
                  i => !i.complete || i.naturalWidth === 0
                ).map(i => i.src)
            """)
            if missing:
                raise RuntimeError("Images not rendered in Chromium: " + ", ".join(missing))
            page.pdf(
                path=str(PDF), format="A4", print_background=True,
                prefer_css_page_size=True
            )
            browser.close()

        if not PDF.is_file() or PDF.stat().st_size < 5000:
            raise RuntimeError("PDF is missing or unexpectedly small.")
        print(f"Generated {PDF.name} ({PDF.stat().st_size:,} bytes) "
              f"with {len(images)} rendered images.")

if __name__ == "__main__":
    main()
