"""Consistent workspace backup with source attachments and verified restore."""

import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4
import zipfile


def file_hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def export_workspace(workspace, target):
    target = Path(target)
    temporary = target.with_name(f"{target.name}.{uuid4().hex}.tmp")
    snapshot = target.with_name(f"{target.name}.{uuid4().hex}.sqlite3")
    try:
        with workspace.connect() as source:
            destination = sqlite3.connect(snapshot)
            try:
                source.backup(destination)
            finally:
                destination.close()
        files = {}
        connection = sqlite3.connect(snapshot)
        try:
            for document, blocks in connection.execute("SELECT document,blocks FROM revisions"):
                record = json.loads(document)
                source_path = Path(record["path"])
                if source_path.is_file():
                    files[str(source_path)] = source_path
                for block in json.loads(blocks):
                    image = block.get("meta", {}).get("image_path")
                    if image and Path(image).is_file():
                        files[image] = Path(image)
            for citations, provided in connection.execute("SELECT citations,provided_sources FROM turns"):
                for payload in (citations, provided):
                    for source in json.loads(payload).values():
                        image = source.get("image_path")
                        if image and Path(image).is_file():
                            files[image] = Path(image)
        finally:
            connection.close()
        entries = [{"original": original, "name": f"files/{file_hash(path)}{path.suffix.lower()}",
                    "sha256": file_hash(path)} for original, path in files.items()]
        manifest = {"version": 1, "database_sha256": file_hash(snapshot), "files": entries}
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, "workspace.sqlite3")
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            written = set()
            for entry in entries:
                if entry["name"] not in written:
                    archive.write(files[entry["original"]], entry["name"])
                    written.add(entry["name"])
        temporary.replace(target)
        return str(target)
    finally:
        snapshot.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)


def restore_workspace(archive_path, destination):
    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError("恢复目标必须是一个新目录")
    destination.mkdir(parents=True)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ValueError("备份包含重复文件名")
            for name in names:
                if not (destination / name).resolve().is_relative_to(destination):
                    raise ValueError("备份包含越界路径")
            manifest = json.loads(archive.read("manifest.json"))
            if manifest.get("version") != 1:
                raise ValueError("不支持的备份版本")
            archive.extractall(destination)
        database = destination / "workspace.sqlite3"
        if file_hash(database) != manifest["database_sha256"]:
            raise ValueError("备份数据库校验失败")
        mapping = {}
        for entry in manifest["files"]:
            path = (destination / entry["name"]).resolve()
            if not path.is_relative_to(destination) or file_hash(path) != entry["sha256"]:
                raise ValueError("备份附件校验失败")
            mapping[entry["original"]] = str(path)
        db = sqlite3.connect(database)
        try:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("恢复数据库完整性检查失败")
            required = {"revisions", "library", "turns", "sessions"}
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not required.issubset(tables):
                raise ValueError("备份缺少必要工作区数据表")
            with db:
                for revision, document, blocks, chunks in db.execute("SELECT id,document,blocks,chunks FROM revisions").fetchall():
                    record = json.loads(document)
                    record["path"] = mapping.get(record["path"], record["path"])
                    collections = [json.loads(blocks), json.loads(chunks)]
                    for items in collections:
                        for item in items:
                            meta = item.get("meta", {})
                            if meta.get("image_path") in mapping:
                                meta["image_path"] = mapping[meta["image_path"]]
                    db.execute("UPDATE revisions SET document=?,blocks=?,chunks=? WHERE id=?", (
                        json.dumps(record, ensure_ascii=False), *(json.dumps(items, ensure_ascii=False) for items in collections), revision))
                for key, citations, provided in db.execute("SELECT id,citations,provided_sources FROM turns").fetchall():
                    payloads = [json.loads(citations), json.loads(provided)]
                    for payload in payloads:
                        for source in payload.values():
                            if source.get("image_path") in mapping:
                                source["image_path"] = mapping[source["image_path"]]
                    db.execute("UPDATE turns SET citations=?,provided_sources=? WHERE id=?", (
                        *(json.dumps(payload, ensure_ascii=False) for payload in payloads), key))
        finally:
            db.close()
        return str(database)
    except Exception:
        # The destination was created by this operation and contains only extracted backup data.
        shutil.rmtree(destination)
        raise
