"""Resolve GAIA metadata into verified, local attachment files before capture."""

import hashlib
from pathlib import Path
import shutil
import zipfile

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".flac", ".ogg"}
TEXT_EXTENSIONS = {".txt", ".csv", ".json", ".md", ".log", ".xml", ".html", ".htm", ".py", ".ipynb"}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".doc", ".docs", ".xlsx", ".xls"}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | TEXT_EXTENSIONS | DOCUMENT_EXTENSIONS | {".zip"}


def values(value):
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if item]
    raise ValueError(f"Unsupported attachment metadata type: {type(value).__name__}")


def attachment_specs(row):
    names = values(row.get("file_name") or row.get("file_names"))
    paths = values(row.get("file_path") or row.get("file_paths"))
    if names and paths and len(names) != len(paths):
        raise ValueError("Attachment file_name/file_path counts do not match")
    if names or paths:
        return [{"name": name, "path": paths[index] if paths else None}
                for index, name in enumerate(names or [Path(path).name for path in paths])]
    specs = []
    for item in row.get("attachments") or []:
        if isinstance(item, str):
            specs.append({"name": Path(item).name, "path": item})
        elif isinstance(item, dict):
            path = item.get("file_path") or item.get("path")
            name = item.get("file_name") or item.get("name") or (Path(path).name if path else None)
            if not name:
                raise ValueError("Attachment entry has neither a file name nor a path")
            specs.append({"name": name, "path": path})
        else:
            raise ValueError("Invalid attachments entry")
    return specs


def within_snapshot(path, root):
    path = Path(path)
    if not path.absolute().is_relative_to(root):
        return False
    resolved = path.resolve()
    if resolved.is_relative_to(root):
        return True
    if root.parent.name == "snapshots":
        repository = root.parent.parent
        if resolved.is_relative_to(repository / "blobs"):
            return True
        hub = repository.parent
        if hub.name == "hub" and repository.name.startswith("datasets--"):
            return resolved.is_relative_to(hub / "blobs")
        return False
    return False

def resolve_attachment(spec, snapshot_root, split="test"):
    root = Path(snapshot_root).resolve()
    name = str(spec["name"])
    name_path = Path(name)
    if not name_path.is_absolute() and ".." in name_path.parts:
        raise ValueError(f"Invalid attachment name: {name}")
    candidates = []
    if spec.get("path"):
        supplied = Path(spec["path"])
        candidates.append(supplied if supplied.is_absolute() else root / supplied)
    candidates.extend([root / "2023" / split / name_path.name, root / name])
    for candidate in candidates:
        if candidate.is_file() and within_snapshot(candidate, root):
            return candidate
    matches = list((root / "2023" / split).rglob(name_path.name)) if (root / "2023" / split).exists() else []
    matches = [path for path in matches if path.is_file() and within_snapshot(path, root)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous attachment in {split}: {name}")
    raise FileNotFoundError(f"GAIA attachment not found in snapshot: {name}")


def stage_attachments(row, snapshot_root, destination, split="test", allow_missing=False):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    manifest = []

    def register(source, display_name, parent=None, depth=0):
        extension = Path(display_name).suffix.lower()
        if extension not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"Unsupported attachment type {extension or '(no extension)'}: {display_name}")
        number = len(manifest) + 1
        folder = destination / str(number)
        folder.mkdir()
        target = folder / Path(display_name).name
        shutil.copyfile(source, target)
        digest = hashlib.sha256()
        with target.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        entry = {"id": f"attachment_{number}", "name": display_name, "path": str(target),
                 "extension": extension, "size_bytes": target.stat().st_size,
                 "sha256": digest.hexdigest(), "parent_id": parent}
        manifest.append(entry)
        if extension == ".zip":
            if depth >= 5:
                raise ValueError(f"Nested ZIP depth exceeds five levels: {display_name}")
            with zipfile.ZipFile(target) as archive:
                for item in archive.infolist():
                    if item.is_dir():
                        continue
                    member = Path(item.filename.replace("\\", "/"))
                    if member.is_absolute() or ".." in member.parts:
                        raise ValueError(f"Invalid ZIP member path: {item.filename}")
                    extracted = folder / "unpacked" / member
                    extracted.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item) as source_handle, extracted.open("wb") as output:
                        shutil.copyfileobj(source_handle, output)
                    register(extracted, f"{display_name}/{item.filename}", entry["id"], depth + 1)
    for spec in attachment_specs(row):
        try:
            source = resolve_attachment(spec, snapshot_root, split)
        except FileNotFoundError:
            if not allow_missing:
                raise
            number = len(manifest) + 1
            manifest.append({
                "id": f"attachment_{number}",
                "name": str(spec["name"]),
                "reference": str(spec.get("path") or spec["name"]),
                "status": "unavailable",
            })
            continue
        register(source, source.name)
    return manifest
