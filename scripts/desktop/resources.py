"""Verify the installed runtime against its signed bundle resource inventory."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath

from layout import LayoutError


def verify(root):
    root = Path(root).resolve()
    manifest = root / "resource-manifest.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise LayoutError("manifest_missing", "安装资源清单缺失，请重新安装应用。")
    try:
        document = json.loads(manifest.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise LayoutError("manifest_invalid", "安装资源清单无法读取。") from None
    entries = document.get("files") if isinstance(document, dict) else None
    if (not isinstance(document, dict) or document.get("schema_version") != 1
            or not isinstance(entries, list) or not entries):
        raise LayoutError("manifest_invalid", "安装资源清单格式不受支持。")
    seen = set()
    total = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise LayoutError("manifest_invalid", "资源条目格式错误。")
        relative = entry.get("path", "")
        if (not isinstance(relative, str) or not relative or "\\" in relative or "\x00" in relative
                or PurePosixPath(relative).is_absolute()
                or any(part in ("", ".", "..") for part in relative.split("/"))
                or relative in seen):
            raise LayoutError("manifest_path_unsafe", "资源清单包含无效路径。")
        seen.add(relative)
        path = root / relative
        # Ancestors must be real directories; symlink entries are allowed only
        # as explicitly recorded leaves pointing to another bundled resource.
        if any(parent.is_symlink() for parent in path.parents if parent != root and root in parent.parents):
            raise LayoutError("manifest_path_unsafe", "资源目录包含意外链接：" + relative)
        if "link" in entry:
            if (not path.is_symlink() or os.readlink(path) != entry["link"]
                    or not path.exists() or not path.resolve().is_relative_to(root)):
                raise LayoutError("manifest_link_mismatch", "资源链接不匹配：" + relative)
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size != entry.get("size"):
            raise LayoutError("manifest_size_mismatch", "资源缺失或大小不匹配：" + relative)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != entry.get("sha256"):
            raise LayoutError("manifest_hash_mismatch", "资源内容校验失败：" + relative)
        total += path.stat().st_size
    return {"files_verified": len(entries), "bytes_verified": total, "version": document.get("version")}
