"""mtime + SHA-256 incremental ZIP backup and chain restore."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import zipfile

MANIFEST = "__zhiyuan_backup__.json"


def file_sha256(path: Path, block_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(block_size), b""):
            digest.update(block)
    return digest.hexdigest()


class IncrementalZipBackup:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    @staticmethod
    def _read_manifest(archive: Path | None) -> dict:
        if archive is None:
            return {"files": {}}
        with zipfile.ZipFile(archive) as bundle:
            return json.loads(bundle.read(MANIFEST))

    def create(self, output: str | Path, previous: str | Path | None = None) -> dict:
        output = Path(output).resolve()
        previous_path = Path(previous).resolve() if previous else None
        old = self._read_manifest(previous_path)
        files = {}
        changed = []
        candidates = sorted(path for path in self.root.rglob("*") if path.is_file())
        for path in candidates:
            if path == output or path == previous_path or path.name.endswith(".tmp"):
                continue
            relative = path.relative_to(self.root).as_posix()
            stat = path.stat()
            prior = old.get("files", {}).get(relative)
            if prior and prior["size"] == stat.st_size and prior["mtime_ns"] == stat.st_mtime_ns:
                digest = prior["sha256"]
                is_changed = False
            else:
                digest = file_sha256(path)
                is_changed = not prior or digest != prior["sha256"]
            files[relative] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": digest}
            if is_changed:
                changed.append((relative, path))
        deleted = sorted(set(old.get("files", {})) - set(files))
        manifest = {
            "format": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "base": previous_path.name if previous_path else None,
            "files": files,
            "changed": [item[0] for item in changed],
            "deleted": deleted,
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_suffix(output.suffix + ".tmp")
        try:
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
                for relative, path in changed:
                    bundle.write(path, f"files/{relative}")
                bundle.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
            with zipfile.ZipFile(temporary) as bundle:
                if bundle.testzip() is not None:
                    raise OSError("ZIP 完整性校验失败")
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
        return manifest

    @classmethod
    def restore(cls, archive: str | Path, destination: str | Path) -> dict:
        archive = Path(archive).resolve()
        destination = Path(destination).resolve()
        visiting: set[Path] = set()

        def apply(current: Path):
            if current in visiting:
                raise ValueError("增量备份链存在循环")
            visiting.add(current)
            with zipfile.ZipFile(current) as bundle:
                manifest = json.loads(bundle.read(MANIFEST))
                base = manifest.get("base")
                if base:
                    base_path = (current.parent / base).resolve()
                    if base_path.parent != current.parent or not base_path.exists():
                        raise FileNotFoundError(f"缺少基础备份：{base}")
                    apply(base_path)
                for relative in manifest.get("deleted", []):
                    target = cls._safe_target(destination, relative)
                    target.unlink(missing_ok=True)
                for relative in manifest.get("changed", []):
                    target = cls._safe_target(destination, relative)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(f"files/{relative}") as source, target.open("wb") as sink:
                        shutil.copyfileobj(source, sink)
                    expected = manifest["files"][relative]
                    if file_sha256(target) != expected["sha256"]:
                        raise OSError(f"恢复后哈希不一致：{relative}")
                    os.utime(target, ns=(expected["mtime_ns"], expected["mtime_ns"]))
            visiting.remove(current)
            return manifest

        destination.mkdir(parents=True, exist_ok=True)
        return apply(archive)

    @staticmethod
    def _safe_target(root: Path, relative: str) -> Path:
        pure = PurePosixPath(relative)
        if pure.is_absolute() or ".." in pure.parts:
            raise ValueError("备份包含不安全路径")
        target = (root / Path(*pure.parts)).resolve()
        if target != root and root not in target.parents:
            raise ValueError("备份路径越界")
        return target
