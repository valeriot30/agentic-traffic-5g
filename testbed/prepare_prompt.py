"""Load one GAIA prompt (and stage its attachments) before packet capture starts."""

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path, PurePosixPath

REPO = "gaia-benchmark/GAIA"


def local_gaia_dir():
    """A local copy made with 'hf download gaia-benchmark/GAIA --repo-type dataset --local-dir GAIA'."""
    root = Path(os.environ.get("GAIA_DIR") or Path(__file__).with_name("GAIA")).expanduser()
    return root.resolve() if (root / "2023").is_dir() else None


def hf_token():
    token = os.environ.get("HF_TOKEN", "").strip()
    token_path = Path(os.environ.get("HF_TOKEN_FILE", "~/.cache/huggingface/token")).expanduser()
    if not token and token_path.exists():
        token = token_path.read_text(encoding="utf-8-sig").strip()
    if not token:
        from huggingface_hub import get_token
        token = get_token()
    if not token:
        sys.exit(
            "Hugging Face authentication is missing. GAIA is a gated dataset: accept its terms on "
            "huggingface.co/datasets/gaia-benchmark/GAIA, then run 'uv run hf auth login' "
            "or set HF_TOKEN. Or download it once into agent_gaia/GAIA (see README)."
        )
    return token


def load_rows(split, level, token=None, local_root=None):
    """Return the GAIA rows of one split, optionally restricted to one level (1-3)."""
    import pyarrow.parquet as pq
    from huggingface_hub import HfApi, hf_hub_download

    if local_root:
        files = {path.relative_to(local_root).as_posix() for path in local_root.rglob("*") if path.is_file()}
    else:
        files = set(HfApi(token=token).list_repo_files(REPO, repo_type="dataset"))
    per_level = [f"2023/{split}/metadata.level{n}.parquet" for n in ((level,) if level else (1, 2, 3))]
    combined = [f"2023/{split}/metadata.parquet", f"2023/{split}/metadata.jsonl"]
    if all(name in files for name in per_level):
        names = per_level
    else:
        names = [next((name for name in combined if name in files), None)]
        if names[0] is None:
            sys.exit(f"No GAIA metadata found for split '{split}'")
    rows = []
    for name in names:
        path = (local_root / name if local_root else
                hf_hub_download(repo_id=REPO, repo_type="dataset", filename=name, token=token))
        if name.endswith(".parquet"):
            rows.extend(pq.read_table(path).to_pylist())
        else:
            rows.extend(json.loads(line) for line in Path(path).read_text().splitlines() if line.strip())
    if level and names != per_level:
        rows = [row for row in rows if str(row.get("Level")) == str(level)]
    return rows


def prepare_gaia(index, split, level, attachment_dir):
    from huggingface_hub import snapshot_download
    from attachment_manifest import AUDIO_EXTENSIONS, attachment_specs, stage_attachments

    local_root = local_gaia_dir()
    token = None if local_root else hf_token()
    rows = load_rows(split, level, token, local_root)
    if not 0 <= index < len(rows):
        sys.exit(f"Index {index} is outside GAIA {split} (level {level or 'all'}): 0-{len(rows) - 1}")
    row = rows[index]
    manifest = []
    specs = attachment_specs(row)
    if specs:
        filenames = set()
        for spec in specs:
            name = PurePosixPath(str(spec["name"]).replace("\\", "/"))
            if name.is_absolute() or ".." in name.parts or any(c in str(name) for c in "*?[]"):
                raise ValueError(f"Invalid attachment name: {spec['name']}")
            path = PurePosixPath(str(spec.get("path") or f"2023/{split}/{name.name}"))
            if path.is_absolute() or ".." in path.parts or path.parts[:2] != ("2023", split):
                raise ValueError(f"Invalid GAIA {split} attachment path: {path}")
            if any(c in str(path) for c in "*?[]"):
                raise ValueError(f"Invalid GAIA {split} attachment path: {path}")
            filenames.update((str(path), f"2023/{split}/{name.name}"))
        snapshot_root = local_root or snapshot_download(
            repo_id=REPO, repo_type="dataset", allow_patterns=sorted(filenames), token=token,
        )
        manifest = stage_attachments(row, snapshot_root, attachment_dir, split=split)
    if any(entry.get("extension") in AUDIO_EXTENSIONS for entry in manifest):
        # Fill the cache here: the agent loads Whisper offline from the UE namespace.
        from faster_whisper import download_model
        download_model(os.getenv("WHISPER_MODEL", "base"))
    return {
        "prompt": row["Question"],
        "task_id": row.get("task_id"),
        "level": row.get("Level"),
        "expected_answer": row.get("Final answer"),
        "attachment_manifest": manifest,
        "attachment_metadata": {
            "file_name": row.get("file_name"),
            "file_path": row.get("file_path"),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=int)
    parser.add_argument("--attachment-dir", type=Path, required=True)
    parser.add_argument("--split", default="validation", choices=["validation", "test"])
    parser.add_argument("--level", type=int, choices=[1, 2, 3], default=None)
    parser.add_argument("--question", default=None, help="Use this prompt instead of GAIA (smoke tests)")
    args = parser.parse_args()
    with contextlib.redirect_stdout(sys.stderr):
        if args.question:
            prepared = {"prompt": args.question, "task_id": None, "level": None,
                        "expected_answer": None, "attachment_manifest": [], "attachment_metadata": {}}
        else:
            prepared = prepare_gaia(args.index, args.split, args.level, args.attachment_dir)
    print(json.dumps(prepared))


if __name__ == "__main__":
    main()
