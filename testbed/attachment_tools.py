"""Local file tools; visual outputs are attached to the next model observation."""

import csv
import io
import json
import os
from pathlib import Path
import subprocess
import zipfile

from PIL import Image
from smolagents import Tool

from attachment_manifest import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, TEXT_EXTENSIONS


def decode_text(path):
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        from charset_normalizer import from_bytes
        best = from_bytes(raw).best()
        if best is None:
            raise ValueError(f"Cannot determine text encoding for {Path(path).name}")
        return str(best)


class AttachmentStore:
    def __init__(self, manifest):
        available_entries = [
            entry for entry in manifest
            if entry.get("status", "available") == "available"
        ]
        self.entries = {
            entry["id"]: entry for entry in available_entries
        }
        self.pending_images = []
        self.transcriber = None
        self.text_cache = {}
        if any(entry["extension"] in AUDIO_EXTENSIONS for entry in available_entries):
            from faster_whisper import WhisperModel
            self.transcriber = WhisperModel(
                os.getenv("WHISPER_MODEL", "base"), device="cpu", compute_type="int8", cpu_threads=4,
            )

    def get(self, attachment_id):
        try:
            entry = self.entries[attachment_id]
        except KeyError:
            raise ValueError(f"Unknown attachment ID {attachment_id}; use the IDs in the prompt") from None
        if not Path(entry["path"]).is_file():
            raise FileNotFoundError(f"Attachment is missing: {entry['name']}")
        return entry

    def initial_images(self):
        images = []
        for entry in self.entries.values():
            if entry["extension"] in IMAGE_EXTENSIONS:
                with Image.open(entry["path"]) as image:
                    images.append(image.convert("RGB").copy())
        return images

    def attach_visual_observations(self, step, agent):
        if self.pending_images:
            step.observations_images = list(step.observations_images or []) + self.pending_images
            self.pending_images = []

    def read(self, attachment_id):
        if attachment_id in self.text_cache:
            return self.text_cache[attachment_id]
        entry = self.get(attachment_id)
        path, extension = Path(entry["path"]), entry["extension"]
        if extension == ".csv":
            text = decode_text(path)
            try:
                dialect = csv.Sniffer().sniff(text[:8192])
            except csv.Error:
                dialect = csv.excel
            rows = list(csv.reader(io.StringIO(text), dialect))
            result = "\n".join(f"row {index}: {json.dumps(row, ensure_ascii=False)}" for index, row in enumerate(rows, 1))
        elif extension in {".json", ".ipynb"}:
            result = json.dumps(json.loads(decode_text(path)), ensure_ascii=False, indent=2)
        elif extension in TEXT_EXTENSIONS:
            result = decode_text(path)
        elif extension == ".pdf":
            import pymupdf
            with pymupdf.open(path) as document:
                result = "\n\n".join(f"--- Page {index + 1} ---\n{page.get_text()}" for index, page in enumerate(document))
                result += "\nUse view_attachment_image for scanned text, figures, or layout."
        elif extension in {".docx", ".docs"} and zipfile.is_zipfile(path):
            from docx import Document
            document = Document(str(path))
            pieces = [paragraph.text for paragraph in document.paragraphs]
            for index, table in enumerate(document.tables, 1):
                pieces.append(f"Table {index}")
                pieces.extend(json.dumps([cell.text for cell in row.cells], ensure_ascii=False) for row in table.rows)
            result = "\n".join(pieces)
        elif extension in {".doc", ".docs"}:
            result = subprocess.check_output(["antiword", "-m", "UTF-8.txt", str(path)], text=True, encoding="utf-8", errors="strict", timeout=60)
        elif extension == ".xlsx":
            from openpyxl import load_workbook
            formulas = load_workbook(path, read_only=True, data_only=False)
            cached = load_workbook(path, read_only=True, data_only=True)
            pieces = []
            try:
                for sheet in formulas:
                    pieces.append(f"Sheet: {sheet.title}")
                    for row in sheet:
                        cells = []
                        for cell in row:
                            if cell.value is not None:
                                cells.append({"cell": cell.coordinate, "value": str(cell.value),
                                              "cached_value": str(cached[sheet.title][cell.coordinate].value) if cell.data_type == "f" else None})
                        if cells:
                            pieces.append(json.dumps(cells, ensure_ascii=False))
                result = "\n".join(pieces)
            finally:
                formulas.close()
                cached.close()
        elif extension == ".xls":
            import xlrd
            workbook = xlrd.open_workbook(str(path))
            result = "\n".join(f"Sheet: {sheet.name}\n" + "\n".join(json.dumps(sheet.row_values(index), ensure_ascii=False) for index in range(sheet.nrows)) for sheet in workbook.sheets())
        elif extension == ".zip":
            with zipfile.ZipFile(path) as archive:
                result = "ZIP contents (already staged separately with their own attachment IDs):\n" + "\n".join(archive.namelist())
        elif extension in IMAGE_EXTENSIONS:
            result = "This image is included directly in the model's initial input. Use view_attachment_image to inspect it again."
        elif extension in AUDIO_EXTENSIONS:
            result = "Use transcribe_attachment_audio to obtain the speech transcript."
        else:
            raise ValueError(f"No reader for {entry['name']}")
        self.text_cache[attachment_id] = result
        return result


class ReadAttachment(Tool):
    name = "read_attachment"
    description = "Read local attachment text, spreadsheet cells, Word paragraphs/tables, PDF text, or ZIP listing. Output is paginated by character offsets."
    inputs = {
        "attachment_id": {"type": "string", "description": "Attachment ID from the prompt."},
        "start": {"type": "integer", "description": "Zero-based character offset, default 0.", "nullable": True},
        "limit": {"type": "integer", "description": "Characters to return, default 12000; maximum 30000.", "nullable": True},
    }
    output_type = "string"

    def __init__(self, store):
        self.store = store
        super().__init__()

    def forward(self, attachment_id: str, start: int = 0, limit: int = 12000) -> str:
        start, limit = 0 if start is None else start, 12000 if limit is None else limit
        if start < 0 or not 1 <= limit <= 30000:
            raise ValueError("start must be nonnegative; limit must be 1-30000")
        text = self.store.read(attachment_id)
        end = min(len(text), start + limit)
        return f"Characters {start}-{end} of {len(text)}. Continue with start={end} if needed.\n" + text[start:end]


class ViewAttachmentImage(Tool):
    name = "view_attachment_image"
    description = "Send an attachment image or a rendered PDF page to the vision model in the next observation. PDF page numbers, image frames, and embedded DOCX/XLSX image indices start at 1."
    inputs = {
        "attachment_id": {"type": "string", "description": "Image, PDF, DOCX, or XLSX attachment ID."},
        "page": {"type": "integer", "description": "PDF page, image frame, or embedded-image index, default 1.", "nullable": True},
    }
    output_type = "string"

    def __init__(self, store):
        self.store = store
        super().__init__()

    def forward(self, attachment_id: str, page: int = 1) -> str:
        entry = self.store.get(attachment_id)
        page = 1 if page is None else page
        if entry["extension"] == ".pdf":
            import pymupdf
            with pymupdf.open(entry["path"]) as document:
                if not 1 <= page <= len(document):
                    raise ValueError(f"PDF page must be 1-{len(document)}")
                pixmap = document[page - 1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False)
                image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        elif entry["extension"] in IMAGE_EXTENSIONS:
            with Image.open(entry["path"]) as opened:
                if not 1 <= page <= getattr(opened, "n_frames", 1):
                    raise ValueError("Image frame is outside the available frame range")
                opened.seek(page - 1)
                image = opened.convert("RGB").copy()
        elif entry["extension"] in {".docx", ".docs", ".xlsx"} and zipfile.is_zipfile(entry["path"]):
            prefix = "xl/media/" if entry["extension"] == ".xlsx" else "word/media/"
            with zipfile.ZipFile(entry["path"]) as archive:
                names = sorted(name for name in archive.namelist() if name.startswith(prefix) and not name.endswith("/"))
                if not 1 <= page <= len(names):
                    raise ValueError(f"Embedded image index must be 1-{len(names)}")
                with Image.open(io.BytesIO(archive.read(names[page - 1]))) as opened:
                    image = opened.convert("RGB").copy()
        else:
            raise ValueError("This tool accepts images, PDF pages, or embedded DOCX/XLSX images")
        self.store.pending_images.append(image)
        return f"Image from {attachment_id}, page {page}, attached to the next model observation."


class TranscribeAttachmentAudio(Tool):
    name = "transcribe_attachment_audio"
    description = "Transcribe speech in a local audio attachment using a preloaded CPU Whisper model. Returns timestamped text; does not interpret music or other non-speech sounds."
    inputs = {"attachment_id": {"type": "string", "description": "Audio attachment ID."}}
    output_type = "string"

    def __init__(self, store):
        self.store = store
        super().__init__()

    def forward(self, attachment_id: str) -> str:
        entry = self.store.get(attachment_id)
        if entry["extension"] not in AUDIO_EXTENSIONS or self.store.transcriber is None:
            raise ValueError("Select an audio attachment")
        if attachment_id not in self.store.text_cache:
            segments, info = self.store.transcriber.transcribe(entry["path"], beam_size=5)
            self.store.text_cache[attachment_id] = f"Detected language: {info.language}\n" + "\n".join(
                f"[{segment.start:.2f}-{segment.end:.2f}s] {segment.text}" for segment in segments)
        return ReadAttachment(self.store).forward(attachment_id)


def attachment_prompt(manifest, vision=True):
    if not manifest:
        return ""
    lines = ["\n\nAttachments for this task:"]
    image_number = 0
    for entry in manifest:
        if entry.get("status") == "unavailable":
            lines.append(
                f"{entry['id']}: attachment unavailable; original reference: "
                f"{entry['reference']}. Use the available attachments only."
            )
            continue
        detail = f"{entry['id']}: ({entry['extension']}, {entry['size_bytes']} bytes)"
        if entry["extension"] in IMAGE_EXTENSIONS and vision:
            image_number += 1
            detail += f" — supplied directly as input image {image_number}"
        lines.append(detail)
    return "\n".join(lines)


def initial_attachment_prompt(store, preview_limit=12000):
    """Put document/data contents in the initial prompt; retain full tool access."""
    sections = []
    for entry in store.entries.values():
        if entry["extension"] in IMAGE_EXTENSIONS | AUDIO_EXTENSIONS:
            continue
        text = store.read(entry["id"])
        sections.append(f"\nAttachment contents: {entry['id']} \n{text[:preview_limit]}")
        if len(text) > preview_limit:
            sections.append(f"Preview ends at character {preview_limit} of {len(text)}. "
                            f"Use read_attachment with attachment_id={entry['id']} "
                            f"and start={preview_limit} to continue.")
    return "\n".join(sections)