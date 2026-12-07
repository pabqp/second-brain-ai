"""Multimodal Media Processor for PDFs, Images, Audio, Video, Office, and Text files."""

from __future__ import annotations

import base64
import csv
import logging
import re
import subprocess
import tempfile
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from PIL import ExifTags, Image

logger = logging.getLogger("second_brain.media")

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".ico", ".svg"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".wma", ".opus", ".weba"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
OFFICE_EXTENSIONS = {".pptx", ".docx", ".xlsx"}


@dataclass
class ExtractedMedia:
    """Normalized multimodal payload extracted from any uploaded file."""

    kind: str  # "pdf" | "image" | "audio" | "video" | "office" | "html" | "text"
    filename: str
    text: str = ""
    image_data_urls: list[str] = field(default_factory=list)
    image_labels: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _image_bytes_to_data_url(raw_bytes: bytes, max_edge: int = 1536, quality: int = 88) -> tuple[str, dict[str, Any]]:
    """Normalizes an image to an optimized JPEG data URL and extracts dimensions/EXIF."""
    with Image.open(BytesIO(raw_bytes)) as img:
        orig_w, orig_h = img.size
        orig_fmt = img.format or "IMG"
        exif_info: dict[str, str] = {}
        try:
            raw_exif = img.getexif()
            if raw_exif:
                for tag_id, val in raw_exif.items():
                    tag_name = ExifTags.TAGS.get(tag_id, str(tag_id))
                    if tag_name in {"Make", "Model", "DateTime", "DateTimeOriginal", "Software"}:
                        exif_info[tag_name] = str(val)[:80]
        except Exception:
            pass

        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (12, 12, 12))
            converted = img.convert("RGBA") if img.mode == "P" else img
            if converted.mode in ("RGBA", "LA"):
                bg.paste(converted, mask=converted.split()[-1])
                work = bg
            else:
                work = converted.convert("RGB")
        else:
            work = img.convert("RGB")

        if max(work.size) > max_edge:
            work.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

        out = BytesIO()
        work.save(out, format="JPEG", quality=quality, optimize=True)
        b64 = base64.b64encode(out.getvalue()).decode("ascii")
        meta = {"width": orig_w, "height": orig_h, "format": orig_fmt}
        if exif_info:
            meta["exif"] = exif_info
        return f"data:image/jpeg;base64,{b64}", meta


def _format_ts(seconds: float) -> str:
    mins = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{mins:02d}:{secs:02d}"


def _format_markdown_table(rows: list[list[str]], max_rows: int = 80) -> str:
    """Formats a 2D list of strings as a clean GitHub/Obsidian Markdown table."""
    clean_rows = [[str(c).replace("\n", " ").replace("|", "\\|").strip() for c in r] for r in rows if any(str(c).strip() for c in r)]
    if not clean_rows:
        return ""
    col_count = max(len(r) for r in clean_rows)
    if col_count == 0:
        return ""
    norm = [r + [""] * (col_count - len(r)) for r in clean_rows[:max_rows]]
    header = norm[0]
    body = norm[1:]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    if len(clean_rows) > max_rows:
        lines.append(f"\n_({len(clean_rows) - max_rows} filas adicionales omitidas de la vista tabular)_")
    return "\n".join(lines)


_PDF_LEADING_GLYPH_RE = re.compile(r"^[\uf000-\uf8ff\x7f\x02\u2022\u25aa\u25cf\u25a1\u25cb▪•·]+\s*")
_PDF_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\uf000-\uf8ff]+")


def _clean_pdf_line(raw_line: str) -> str:
    txt = raw_line.replace("\ufb01", "fi").replace("\ufb02", "fl").strip()
    if not txt:
        return ""
    if _PDF_LEADING_GLYPH_RE.match(txt):
        txt = "- " + _PDF_LEADING_GLYPH_RE.sub("", txt).strip()
    txt = _PDF_CONTROL_RE.sub(" ", txt)
    txt = re.sub(r"[ \t]{2,}", " ", txt).strip()
    return txt


def _reflow_pdf_lines(lines: list[str]) -> str:
    """Rejoins soft PDF mid-sentence line wraps while preserving bullets, lists, and headings."""
    out: list[str] = []
    for line in lines:
        if not line:
            continue
        is_bullet = bool(re.match(r"^(?:- |\* |\d+[.)]\s+|#{1,6}\s+)", line))
        if not out:
            out.append(line)
            continue
        prev = out[-1]
        prev_is_bullet = bool(re.match(r"^(?:- |\* |\d+[.)]\s+)", prev))
        # Join wrapped continuation if previous line didn't finish a sentence and current isn't a new block
        ends_terminal = prev.endswith((".", "!", "?", ":", ";", "…", '"', "»", ")"))
        starts_cont = bool(line) and (line[0].islower() or line[0] in ("(", ",", ")", "]", ";", "/"))
        if not is_bullet and (starts_cont or (not ends_terminal and len(prev) >= 42 and not prev_is_bullet)):
            if prev.endswith("-") and len(prev) > 2 and prev[-2].isalpha():
                out[-1] = prev[:-1] + line
            else:
                out[-1] = prev + " " + line
        else:
            out.append(line)

    # Group consecutive prose vs bullets with clean spacing
    formatted: list[str] = []
    for idx, ln in enumerate(out):
        if idx > 0:
            cur_list = ln.startswith(("- ", "* ")) or bool(re.match(r"^\d+[.)]\s+", ln))
            prev_list = out[idx - 1].startswith(("- ", "* ")) or bool(re.match(r"^\d+[.)]\s+", out[idx - 1]))
            if not (cur_list and prev_list):
                formatted.append("")
        formatted.append(ln)
    return "\n".join(formatted).strip()


def _strip_running_pdf_chrome(raw_pages: list[tuple[int, list[str]]]) -> list[tuple[int, list[str]]]:
    """Removes repeating page headers/footers detected across multiple PDF pages."""
    if len(raw_pages) < 3:
        return raw_pages

    def _is_chrome_line(ln: str) -> bool:
        return bool(ln) and len(ln) <= 105 and not ln.startswith(("- ", "* ", "#"))

    freq: dict[str, int] = {}
    for _, lines in raw_pages:
        non_empty = [ln for ln in lines if ln]
        edge_lines = non_empty[:2] + (non_empty[-2:] if len(non_empty) >= 5 else [])
        seen_on_page: set[str] = set()
        for ln in edge_lines:
            if _is_chrome_line(ln):
                sig = re.sub(r"\d+", "#", ln).lower().strip()
                if sig and sig not in seen_on_page:
                    seen_on_page.add(sig)
                    freq[sig] = freq.get(sig, 0) + 1
    threshold = max(3, int(len(raw_pages) * 0.35))
    chrome_sigs = {sig for sig, count in freq.items() if count >= threshold}
    if not chrome_sigs:
        return raw_pages

    cleaned_pages: list[tuple[int, list[str]]] = []
    for p_idx, lines in raw_pages:
        kept: list[str] = []
        n_lines = len(lines)
        for i, ln in enumerate(lines):
            at_edge = i < 2 or (n_lines >= 5 and i >= n_lines - 2)
            if at_edge and _is_chrome_line(ln):
                sig = re.sub(r"\d+", "#", ln).lower().strip()
                if sig in chrome_sigs:
                    continue
            kept.append(ln)
        cleaned_pages.append((p_idx, kept))
    return cleaned_pages


class MediaProcessor:
    """Extracts complete text, OCR images, video keyframes, and audio transcripts."""

    def process_file(self, filename: str, raw_bytes: bytes, *, language: str = "es-ES") -> ExtractedMedia:
        ext = Path(filename).suffix.lower()

        if ext == ".pdf":
            return self._process_pdf(filename, raw_bytes)
        if ext in IMAGE_EXTENSIONS:
            return self._process_image(filename, raw_bytes)
        if ext in AUDIO_EXTENSIONS:
            return self._process_audio(filename, raw_bytes, language=language)
        if ext in VIDEO_EXTENSIONS:
            return self._process_video(filename, raw_bytes, language=language)
        if ext in OFFICE_EXTENSIONS:
            return self._process_office(filename, raw_bytes)
        if ext in {".html", ".htm"}:
            return self._process_html(filename, raw_bytes)

        # Format CSV/TSV into clean Markdown tables
        if ext in {".csv", ".tsv"}:
            raw_txt = raw_bytes.decode("utf-8", errors="replace")
            delimiter = "\t" if ext == ".tsv" else ","
            try:
                sample = raw_txt[:4096]
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|") if ext == ".csv" else None
                reader = csv.reader(StringIO(raw_txt), dialect or "excel") if dialect else csv.reader(StringIO(raw_txt), delimiter=delimiter)
                parsed_rows = [row for row in reader if any(cell.strip() for cell in row)]
            except Exception:
                parsed_rows = []
            if parsed_rows:
                table_md = _format_markdown_table(parsed_rows)
                return ExtractedMedia(
                    kind="office",
                    filename=filename,
                    text=table_md,
                    metadata={"rows": len(parsed_rows), "columns": max(len(r) for r in parsed_rows), "format": ext.lstrip(".").upper()},
                )

        # Fallback: text / markdown / code / json
        if b"\x00" in raw_bytes[:2048]:
            raise ValueError(f"Formato binario no compatible todavía: {ext}.")
        text = raw_bytes.decode("utf-8", errors="replace")
        return ExtractedMedia(
            kind="text",
            filename=filename,
            text=text,
            metadata={"chars": len(text), "extension": ext},
        )

    def _process_pdf(self, filename: str, raw_bytes: bytes) -> ExtractedMedia:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(raw_bytes))
        pdf_meta: dict[str, Any] = {"pages": len(reader.pages)}
        if reader.metadata:
            for k, field_name in [("/Title", "title"), ("/Author", "author"), ("/Subject", "subject")]:
                if reader.metadata.get(k):
                    pdf_meta[field_name] = str(reader.metadata[k])[:160]

        raw_pages: list[tuple[int, list[str]]] = []
        raw_page_imgs: list[tuple[int, bytes]] = []

        for idx, page in enumerate(reader.pages, start=1):
            raw_txt = (page.extract_text() or "").strip()
            cleaned_lines = [cl for cl in (_clean_pdf_line(ln) for ln in raw_txt.splitlines()) if cl]
            if cleaned_lines:
                raw_pages.append((idx, cleaned_lines))
            # On scanned or diagram-heavy pages (< 60 selectable chars), extract largest page image (up to 30 pages)
            if len(raw_page_imgs) < 30 and len(raw_txt) < 60:
                try:
                    imgs = getattr(page, "images", []) or []
                    if imgs:
                        best_img = max(imgs, key=lambda im: len(getattr(im, "data", b"")))
                        raw_page_imgs.append((idx, best_img.data))
                except Exception:
                    pass

        pages_text: list[str] = []
        for idx, page_lines in _strip_running_pdf_chrome(raw_pages):
            reflowed = _reflow_pdf_lines(page_lines)
            if reflowed:
                pages_text.append(f"### Página {idx}\n\n{reflowed}")

        image_urls: list[str] = []
        image_labels: list[str] = []
        scanned_pages: list[int] = []
        if raw_page_imgs:
            def _encode_one(item: tuple[int, bytes]) -> tuple[int, str]:
                p_idx, img_bytes = item
                d_url, _ = _image_bytes_to_data_url(img_bytes, max_edge=1300, quality=84)
                return p_idx, d_url

            if len(raw_page_imgs) == 1:
                encoded = [_encode_one(raw_page_imgs[0])]
            else:
                with ThreadPoolExecutor(max_workers=min(4, len(raw_page_imgs))) as pool:
                    encoded = list(pool.map(_encode_one, raw_page_imgs))
            for p_idx, d_url in encoded:
                image_urls.append(d_url)
                image_labels.append(f"Página {p_idx}")
                scanned_pages.append(p_idx)

        full_text = "\n\n".join(pages_text)
        warnings: list[str] = []
        if not full_text.strip() and not image_urls:
            warnings.append("El PDF no contiene texto seleccionable ni imágenes extraíbles.")
        elif scanned_pages:
            pdf_meta["vision_ocr_pages"] = scanned_pages

        return ExtractedMedia(
            kind="pdf",
            filename=filename,
            text=full_text,
            image_data_urls=image_urls,
            image_labels=image_labels,
            metadata=pdf_meta,
            warnings=warnings,
        )

    def _process_image(self, filename: str, raw_bytes: bytes) -> ExtractedMedia:
        ext = Path(filename).suffix.lower()
        if ext == ".svg":
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(raw_bytes.decode("utf-8", errors="replace"), "lxml")
            svg_txt = "\n".join(ln.strip() for ln in soup.get_text("\n").splitlines() if ln.strip())
            return ExtractedMedia(
                kind="image",
                filename=filename,
                text=svg_txt or f"Archivo vectorial SVG: {filename}",
                metadata={"format": "SVG"},
            )

        data_url, meta = _image_bytes_to_data_url(raw_bytes, max_edge=1536, quality=88)
        return ExtractedMedia(
            kind="image",
            filename=filename,
            text="",
            image_data_urls=[data_url],
            image_labels=[filename],
            metadata=meta,
        )

    def _convert_to_wav_16k(self, src_path: Path, wav_path: Path) -> bool:
        import imageio_ffmpeg

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [
            ffmpeg_exe,
            "-y",
            "-i",
            str(src_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "wav",
            str(wav_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        return proc.returncode == 0 and wav_path.exists() and wav_path.stat().st_size > 100

    def _transcribe_wav_segments(self, wav_path: Path, *, language: str = "es-ES") -> tuple[str, float, list[str]]:
        import speech_recognition as sr

        segments: list[tuple[int, float, float, bytes]] = []
        warnings: list[str] = []

        with wave.open(str(wav_path), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            n_frames = wf.getnframes()
            duration = n_frames / float(framerate or 16000)
            chunk_frames = int(framerate * 45)

            offset_frames = 0
            seg_idx = 0
            while offset_frames < n_frames:
                frames = wf.readframes(chunk_frames)
                if not frames:
                    break
                start_sec = offset_frames / float(framerate)
                end_sec = min(duration, (offset_frames + chunk_frames) / float(framerate))
                offset_frames += chunk_frames

                seg_buf = BytesIO()
                with wave.open(seg_buf, "wb") as seg_wf:
                    seg_wf.setnchannels(n_channels)
                    seg_wf.setsampwidth(sampwidth)
                    seg_wf.setframerate(framerate)
                    seg_wf.writeframes(frames)
                segments.append((seg_idx, start_sec, end_sec, seg_buf.getvalue()))
                seg_idx += 1

        def _worker(seg: tuple[int, float, float, bytes]) -> tuple[int, str, str]:
            idx, start_sec, end_sec, raw_seg = seg
            recognizer = sr.Recognizer()
            try:
                with sr.AudioFile(BytesIO(raw_seg)) as source:
                    audio_data = recognizer.record(source)
                piece = recognizer.recognize_google(audio_data, language=language).strip()
                if piece:
                    return idx, f"[{_format_ts(start_sec)} - {_format_ts(end_sec)}] {piece}", ""
                return idx, "", ""
            except sr.UnknownValueError:
                return idx, "", ""
            except sr.RequestError as exc:
                return idx, "", f"Servicio de transcripción de audio no disponible: {exc}"
            except Exception as exc:
                return idx, "", f"Error en segmento {_format_ts(start_sec)}: {exc}"

        transcript_map: dict[int, str] = {}
        workers = min(3, max(1, len(segments)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for idx, line, warn in pool.map(_worker, segments):
                if line:
                    transcript_map[idx] = line
                if warn and warn not in warnings:
                    warnings.append(warn)

        ordered = [transcript_map[i] for i in sorted(transcript_map.keys())]
        return "\n".join(ordered), round(duration, 2), warnings

    def _process_audio(self, filename: str, raw_bytes: bytes, *, language: str = "es-ES") -> ExtractedMedia:
        ext = Path(filename).suffix.lower() or ".audio"
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / f"input{ext}"
            wav_path = Path(tmpdir) / "audio16k.wav"
            src.write_bytes(raw_bytes)

            already_16k = False
            if ext == ".wav":
                try:
                    with wave.open(str(src), "rb") as wf:
                        if wf.getnchannels() == 1 and wf.getframerate() == 16000 and wf.getsampwidth() == 2:
                            already_16k = True
                            wav_path = src
                except Exception:
                    already_16k = False

            if not already_16k:
                ok = self._convert_to_wav_16k(src, wav_path)
                if not ok:
                    raise ValueError(f"No se pudo decodificar el archivo de audio '{filename}'.")

            transcript, duration, warnings = self._transcribe_wav_segments(wav_path, language=language)
            if not transcript:
                warnings.append("No se detectó habla comprensible en el audio.")

            return ExtractedMedia(
                kind="audio",
                filename=filename,
                text=transcript,
                metadata={"duration_seconds": duration, "format": ext.lstrip(".")},
                warnings=warnings,
            )

    def _process_video(self, filename: str, raw_bytes: bytes, *, language: str = "es-ES") -> ExtractedMedia:
        import cv2

        ext = Path(filename).suffix.lower() or ".mp4"
        image_urls: list[str] = []
        image_labels: list[str] = []
        warnings: list[str] = []
        transcript = ""
        meta: dict[str, Any] = {"format": ext.lstrip(".")}

        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / f"video{ext}"
            wav_path = Path(tmpdir) / "track.wav"
            src.write_bytes(raw_bytes)

            # 1. Extract evenly spaced visual keyframes via OpenCV
            cap = cv2.VideoCapture(str(src))
            if cap.isOpened():
                total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                duration = round(total_frames / fps, 2) if fps > 0 and total_frames > 0 else 0.0
                meta.update({"width": w, "height": h, "fps": round(fps, 2), "duration_seconds": duration})

                if total_frames > 0:
                    sample_count = min(6, max(1, total_frames))
                    fractions = [0.08, 0.24, 0.42, 0.58, 0.74, 0.90][:sample_count]
                    for frac in fractions:
                        target_idx = min(total_frames - 1, max(0, int(total_frames * frac)))
                        cap.set(cv2.CAP_PROP_POS_FRAMES, target_idx)
                        ok_frame, frame = cap.read()
                        if not ok_frame or frame is None:
                            continue
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        pil_img = Image.fromarray(rgb)
                        buf = BytesIO()
                        if max(pil_img.size) > 1280:
                            pil_img.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                        pil_img.save(buf, format="JPEG", quality=84)
                        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                        ts_label = _format_ts(target_idx / fps) if fps > 0 else f"Frame {target_idx}"
                        image_urls.append(f"data:image/jpeg;base64,{b64}")
                        image_labels.append(f"Fotograma {ts_label}")
                cap.release()
            else:
                warnings.append("OpenCV no pudo abrir los fotogramas del vídeo.")

            # 2. Extract and transcribe audio track if present
            try:
                if self._convert_to_wav_16k(src, wav_path):
                    transcript, audio_dur, aud_warn = self._transcribe_wav_segments(wav_path, language=language)
                    warnings.extend(aud_warn)
                    if not meta.get("duration_seconds") and audio_dur:
                        meta["duration_seconds"] = audio_dur
            except Exception as exc:
                warnings.append(f"No se pudo extraer pista de audio del vídeo: {exc}")

        return ExtractedMedia(
            kind="video",
            filename=filename,
            text=transcript,
            image_data_urls=image_urls,
            image_labels=image_labels,
            metadata=meta,
            warnings=warnings,
        )

    def _process_office(self, filename: str, raw_bytes: bytes) -> ExtractedMedia:
        ext = Path(filename).suffix.lower()
        if ext == ".pptx":
            from pptx import Presentation

            prs = Presentation(BytesIO(raw_bytes))
            slides_md: list[str] = []
            for idx, slide in enumerate(prs.slides, start=1):
                parts: list[str] = []
                for shape in slide.shapes:
                    if getattr(shape, "has_text_frame", False) and shape.text_frame:
                        txt = shape.text_frame.text.strip()
                        if txt:
                            parts.append(txt)
                    elif getattr(shape, "has_table", False) and shape.table:
                        tbl_rows = [
                            [c.text.strip() for c in row.cells]
                            for row in shape.table.rows
                        ]
                        tbl_md = _format_markdown_table(tbl_rows)
                        if tbl_md:
                            parts.append(tbl_md)
                if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                    notes = slide.notes_slide.notes_text_frame.text.strip()
                    if notes:
                        parts.append(f"Notas del orador: {notes}")
                if parts:
                    slides_md.append(f"### Diapositiva {idx}\n\n" + "\n\n".join(parts))
            return ExtractedMedia(
                kind="office",
                filename=filename,
                text="\n\n".join(slides_md),
                metadata={"slides": len(prs.slides), "format": "PPTX"},
            )

        if ext == ".docx":
            with zipfile.ZipFile(BytesIO(raw_bytes)) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            body = root.find(f"{{{w_ns}}}body")
            blocks: list[str] = []

            def _para_text(p_elem: ET.Element) -> str:
                return "".join(t.text for t in p_elem.findall(f".//{{{w_ns}}}t") if t.text).strip()

            container = body if body is not None else root
            for child in list(container):
                if child.tag == f"{{{w_ns}}}p":
                    joined = _para_text(child)
                    if not joined:
                        continue
                    p_pr = child.find(f"{{{w_ns}}}pPr")
                    style_val = ""
                    is_list = False
                    if p_pr is not None:
                        p_style = p_pr.find(f"{{{w_ns}}}pStyle")
                        if p_style is not None:
                            style_val = (p_style.attrib.get(f"{{{w_ns}}}val") or "").lower()
                        is_list = p_pr.find(f"{{{w_ns}}}numPr") is not None or "list" in style_val
                    if "heading1" in style_val or "titulo1" in style_val or style_val == "title":
                        blocks.append(f"# {joined}")
                    elif "heading2" in style_val or "titulo2" in style_val or style_val == "subtitle":
                        blocks.append(f"## {joined}")
                    elif "heading" in style_val or "titulo" in style_val:
                        blocks.append(f"### {joined}")
                    elif is_list:
                        blocks.append(f"- {joined}")
                    else:
                        blocks.append(joined)
                elif child.tag == f"{{{w_ns}}}tbl":
                    tbl_rows: list[list[str]] = []
                    for tr in child.findall(f"./{{{w_ns}}}tr"):
                        cells_row = []
                        for tc in tr.findall(f"./{{{w_ns}}}tc"):
                            cell_txt = " ".join(_para_text(p) for p in tc.findall(f".//{{{w_ns}}}p") if _para_text(p))
                            cells_row.append(cell_txt)
                        if any(cells_row):
                            tbl_rows.append(cells_row)
                    tbl_md = _format_markdown_table(tbl_rows)
                    if tbl_md:
                        blocks.append(tbl_md)

            if not blocks:
                for p in root.findall(f".//{{{w_ns}}}p"):
                    joined = _para_text(p)
                    if joined:
                        blocks.append(joined)
            return ExtractedMedia(
                kind="office",
                filename=filename,
                text="\n\n".join(blocks),
                metadata={"paragraphs": len(blocks), "format": "DOCX"},
            )

        if ext == ".xlsx":
            with zipfile.ZipFile(BytesIO(raw_bytes)) as zf:
                shared: list[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    s_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in s_root:
                        txt = "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t"))
                        shared.append(txt)
                sheet_files = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                sheets_out: list[str] = []
                for idx, sf in enumerate(sheet_files, start=1):
                    sh_root = ET.fromstring(zf.read(sf))
                    rows_out: list[list[str]] = []
                    for row in sh_root.iter():
                        if not row.tag.endswith("}row"):
                            continue
                        vals: list[str] = []
                        for c in row:
                            if not c.tag.endswith("}c"):
                                continue
                            c_type = c.attrib.get("t", "")
                            v_node = next((ch for ch in c if ch.tag.endswith("}v")), None)
                            if v_node is not None and v_node.text is not None:
                                if c_type == "s":
                                    try:
                                        vals.append(shared[int(v_node.text)])
                                    except Exception:
                                        vals.append(v_node.text)
                                else:
                                    vals.append(v_node.text)
                        if any(v.strip() for v in vals):
                            rows_out.append(vals)
                    if rows_out:
                        tbl_md = _format_markdown_table(rows_out)
                        sheets_out.append(f"### Hoja {idx}\n\n{tbl_md}")
            return ExtractedMedia(
                kind="office",
                filename=filename,
                text="\n\n".join(sheets_out),
                metadata={"sheets": len(sheet_files), "format": "XLSX"},
            )

        raise ValueError(f"Documento de oficina no soportado: {ext}")

    def _process_html(self, filename: str, raw_bytes: bytes) -> ExtractedMedia:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(raw_bytes.decode("utf-8", errors="replace"), "lxml")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else Path(filename).stem
        text = "\n".join(ln.strip() for ln in soup.get_text("\n").splitlines() if ln.strip())
        return ExtractedMedia(
            kind="html",
            filename=filename,
            text=f"# {title}\n\n{text}",
            metadata={"title": title, "format": "HTML"},
        )
