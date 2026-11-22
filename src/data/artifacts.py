"""Publish a set of immutable files by atomically moving their directory."""

import tempfile
from time import sleep
from pathlib import Path


def persist_artifacts(root: Path, artifact_id: str, files: dict[str, bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / artifact_id
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as stage:
        bundle = Path(stage) / "bundle"
        bundle.mkdir()
        for name, body in files.items():
            (bundle / name).write_bytes(body)
        for attempt in range(5):
            try:
                bundle.rename(target)
                break
            except OSError as error:
                if target.is_dir():
                    break
                # Windows scanners can briefly deny a directory rename after file writes.
                if attempt == 4 or getattr(error, "winerror", None) not in (5, 32, 33):
                    raise
                sleep(0.08 * (attempt + 1))
    for name, expected in files.items():
        if (target / name).read_bytes() != expected:
            raise ValueError(f"已有归档 {artifact_id} 的 {name} 与当前内容不符。")
    return target
