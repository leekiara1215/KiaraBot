#!/usr/bin/env python3
"""Assemble a relocatable native beta from built, locked inputs; never use Docker.

This script only removes its own stage under build/beta-package. No user data or
installed application is modified. Run from a macOS arm64 build host.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile

if sys.version_info < (3, 11):
    raise SystemExit("Packaging requires Python 3.11+; use adapters/nonebot/.venv/bin/python")

import tomllib
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "build/beta-package"
VERSION = "0.1.0-beta.4"
MINIMUM_MACOS = "27.2"
APP_NAME = "KiaraBot Beta.app"
MACH_MAGIC = {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"}


def run(*argv, **kwargs):
    return subprocess.run([str(x) for x in argv], check=True, **kwargs)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_tree(source, target):
    if not source.is_dir():
        raise RuntimeError("required build input missing: %s" % source)
    shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".pytest_cache", ".DS_Store", "tests", "*.a", "*.la",
    ))


def extract_python(archive, runtime):
    lock = json.loads((ROOT / "deploy/desktop/python-runtime.lock.json").read_text())
    if not archive.exists():
        archive.parent.mkdir(parents=True, exist_ok=True)
        temporary = archive.with_suffix(".part")
        with urllib.request.urlopen(lock["url"], timeout=60) as response, temporary.open("wb") as out:
            shutil.copyfileobj(response, out)
        temporary.replace(archive)
    if archive.stat().st_size != lock["size"] or sha256(archive) != lock["sha256"]:
        raise RuntimeError("locked Python archive size/hash mismatch")
    with tarfile.open(archive) as package:
        for member in package.getmembers():
            destination = (runtime / member.name).resolve()
            if not destination.is_relative_to(runtime.resolve()):
                raise RuntimeError("Python archive path traversal")
            if member.isdev() or member.isfifo() or member.islnk():
                raise RuntimeError("unexpected Python archive entry")
            if member.issym():
                resolved = (destination.parent / member.linkname).resolve()
                if not resolved.is_relative_to(runtime.resolve()):
                    raise RuntimeError("Python archive symlink escape")
        package.extractall(runtime)


def macho_files(root):
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) in MACH_MAGIC:
                yield path


def dependencies(path):
    output = run("/usr/bin/otool", "-L", path, capture_output=True, text=True).stdout
    return [line.strip().split(" (compatibility", 1)[0]
            for line in output.splitlines()[1:] if " (compatibility" in line]


def minimum_system(path):
    output = run("/usr/bin/otool", "-l", path, capture_output=True, text=True).stdout
    versions = [line.split()[1] for line in output.splitlines() if line.strip().startswith("minos ")]
    return max(versions, key=lambda value: tuple(map(int, value.split("."))), default="13.0")


def version_tuple(value):
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (3 - len(parts))


def relocate_and_sign(runtime, mappings):
    binaries = list(macho_files(runtime))
    evidence = []
    for binary in binaries:
        edits = []
        for dependency in dependencies(binary):
            if not dependency.startswith("/") or dependency.startswith(("/usr/lib/", "/System/Library/")):
                continue
            original = Path(dependency).resolve()
            relocated = None
            for source, target in mappings:
                if original.is_relative_to(source):
                    relocated = target / original.relative_to(source)
                    break
            if relocated is None or not relocated.is_file():
                raise RuntimeError("unbundled dynamic library: %s -> %s" % (binary, dependency))
            replacement = "@loader_path/" + os.path.relpath(relocated, binary.parent)
            run("/usr/bin/install_name_tool", "-change", dependency, replacement, binary,
                capture_output=True)
            edits.append({"from": dependency, "to": replacement})
        if binary.suffix == ".dylib":
            run("/usr/bin/install_name_tool", "-id", "@rpath/" + binary.name, binary,
                capture_output=True)
        run("/usr/bin/codesign", "--force", "--sign", "-", binary, capture_output=True)
        remaining = dependencies(binary)
        if any(item.startswith("/") and not item.startswith(("/usr/lib/", "/System/Library/"))
               for item in remaining):
            raise RuntimeError("non-system absolute dependency remains: %s" % binary)
        evidence.append({"path": str(binary.relative_to(runtime)), "dependencies": remaining,
                         "minimum_macos": minimum_system(binary), "relocations": edits})
    return evidence


def manifest(runtime):
    entries = []
    for path in sorted(runtime.rglob("*")):
        relative = path.relative_to(runtime).as_posix()
        if path.is_symlink():
            if not path.resolve().is_relative_to(runtime.resolve()) or not path.exists():
                raise RuntimeError("broken or escaping bundle symlink: %s" % relative)
            entries.append({"path": relative, "link": os.readlink(path)})
        elif path.is_file() and relative != "resource-manifest.json":
            entries.append({"path": relative, "size": path.stat().st_size, "sha256": sha256(path)})
    (runtime / "resource-manifest.json").write_text(json.dumps({
        "schema_version": 1, "version": VERSION, "files": entries,
    }, indent=2) + "\n")


def rust_licenses(destination):
    """Preserve license notices from the exact crate sources used on this host."""
    lock_path = ROOT / "launcher/desktop/Cargo.lock"
    lock = tomllib.loads(lock_path.read_text())
    sources = ROOT / "build/cargo-home/registry/src"
    inventory = []
    for package in lock["package"]:
        if not package.get("source", "").startswith("registry+"):
            continue
        identity = package["name"] + "-" + package["version"]
        matches = list(sources.glob("*/" + identity))
        if not matches:
            continue  # Other platform dependencies are locked but not built.
        source = matches[0]
        metadata = tomllib.loads((source / "Cargo.toml").read_text())["package"]
        notices = [path for path in source.iterdir() if path.is_file() and
                   path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE"))]
        if metadata.get("license-file"):
            notice = (source / metadata["license-file"]).resolve()
            if not notice.is_relative_to(source.resolve()) or not notice.is_file():
                raise RuntimeError("invalid crate license path: " + identity)
            notices.append(notice)
        target = destination / "rust" / identity
        target.mkdir(parents=True)
        for notice in set(notices):
            shutil.copy2(notice, target / notice.name)
        shutil.copy2(source / "Cargo.toml", target / "Cargo.toml")
        if (source / "README.md").is_file():
            shutil.copy2(source / "README.md", target / "README.md")
        # Preserve the exact published source when its notices live in source
        # headers, and for the MPL-covered component's corresponding source.
        if not notices or "MPL" in metadata.get("license", ""):
            archives = list((sources.parent / "cache").glob("*/" + identity + ".crate"))
            if not archives or sha256(archives[0]) != package.get("checksum"):
                raise RuntimeError("locked crate source archive missing: " + identity)
            shutil.copy2(archives[0], target / (identity + ".crate"))
        inventory.append({"crate": identity, "license": metadata.get("license"),
                          "notices": sorted({path.name for path in notices}),
                          "source": "https://crates.io/crates/" + package["name"] + "/" + package["version"],
                          "checksum": package.get("checksum")})
    if not inventory:
        raise RuntimeError("Rust dependency license sources are missing")
    (destination / "rust-inventory.json").write_text(json.dumps(inventory, indent=2) + "\n")
    shutil.copy2(lock_path, destination / "desktop-Cargo.lock")


def stage_runtime():
    runtime = WORK / "runtime"
    if runtime.exists():
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True)
    bin_dir = runtime / "build/full-locked/bin"
    bin_dir.mkdir(parents=True)
    for service in ("identity", "runtime", "scheduler", "model", "control", "plugin-host", "identity-bootstrap"):
        shutil.copy2(ROOT / "build/full-locked/bin" / ("kiarabot-" + service), bin_dir)
    initializer = runtime / "build/full-locked/infrastructure/postgres"
    initializer.mkdir(parents=True)
    shutil.copy2(ROOT / "build/full-locked/infrastructure/postgres/kiarabot-pg-initialize", initializer)
    for binary in list(bin_dir.iterdir()) + list(initializer.iterdir()):
        run("/usr/bin/strip", "-S", "-x", binary, capture_output=True)
    mappings = []
    for source, target in (
        (ROOT / "build/pg-16.4-install", runtime / "build/pg-16.4-install"),
        (ROOT / "build/openssl-3.5.0-install", runtime / "build/openssl-3.5.0-install"),
    ):
        copy_tree(source, target)
        mappings.append((source.resolve(), target))
    for relative in ("scripts/desktop", "scripts/deploy", "panel/dist", "sdk/python/src",
                     "sdk/python/build/generated", "adapters/nonebot/src", "adapters/nonebot/generated",
                     "plugins", "deploy/desktop"):
        copy_tree(ROOT / relative, runtime / relative)
    native = runtime / "native"
    native.mkdir()
    run("/usr/bin/clang", "-std=c11", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-O2",
        ROOT / "scripts/desktop/native_qq_host.c", "-o", native / "kiarabot-qq-host")
    extract_python(ROOT / "build/downloads/python-3.11.18-macos-arm64.tar.gz", runtime)
    requirements = WORK / "requirements.txt"
    uv = shutil.which("uv") or "/opt/homebrew/bin/uv"
    run(uv, "export", "--project", ROOT / "adapters/nonebot", "--locked", "--no-dev",
        "--no-emit-project", "--format", "requirements-txt", "--output-file", requirements,
        stdout=subprocess.DEVNULL)
    run(uv, "pip", "install", "--python", runtime / "python/bin/python3", "--system",
        "--require-hashes", "--only-binary", ":all:", "-r", requirements)
    for path in runtime.rglob("__pycache__"):
        shutil.rmtree(path)
    license_dir = runtime / "licenses"
    license_dir.mkdir()
    for name in ("LICENSE.md", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, license_dir)
    # These libraries were built from the pinned source trees beside their
    # install prefixes. Installed headers alone do not carry the full licenses.
    for prefix, source, filename, destination in (
        ("pg-16.4-install", "postgresql-16.4", "COPYRIGHT", "PostgreSQL-COPYRIGHT"),
        ("openssl-3.5.0-install", "openssl-openssl-3.5.0", "LICENSE.txt", "OpenSSL-LICENSE.txt"),
    ):
        source_file = (ROOT / "build" / prefix).resolve().parent / source / filename
        shutil.copy2(source_file, license_dir / destination)
    shutil.copy2(requirements, license_dir / "python-requirements.txt")
    for component in ("sdk/python", "adapters/nonebot"):
        shutil.copy2(ROOT / component / "uv.lock", license_dir / (component.replace("/", "-") + ".lock"))
    rust_licenses(license_dir)
    # Preserve the complete license tree from the exact installed vcpkg ports.
    ports = ROOT / "build/architecture-installed/arm64-osx/share"
    for port in sorted(ports.iterdir()):
        if port.is_dir():
            for candidate in port.rglob("copyright*"):
                target = license_dir / "vcpkg" / candidate.relative_to(ports)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate, target)
    streaming = ROOT / "build/full-locked/third-party-licenses"
    if streaming.is_dir():
        copy_tree(streaming, license_dir / "model-streaming")
    source_sha = run("git", "-C", ROOT, "rev-parse", "HEAD", capture_output=True, text=True).stdout.strip()
    clean = not run("git", "-C", ROOT, "status", "--porcelain", capture_output=True,
                    text=True).stdout.strip()
    (runtime / "release.json").write_text(json.dumps({
        "schema_version": 1, "product_id": "dev.kiarabot.beta", "version": VERSION,
        "platform": "macos-arm64", "source_commit": source_sha, "source_tree_clean": clean,
        "signing": "ad-hoc-not-notarized",
        "python": "3.11.18", "postgresql": "16.4", "openssl": "3.5.0",
    }, indent=2) + "\n")
    evidence = relocate_and_sign(runtime, mappings)
    ceiling = version_tuple(MINIMUM_MACOS)
    if any(version_tuple(entry["minimum_macos"]) > ceiling
           for entry in evidence):
        raise RuntimeError("bundled binary requires a newer macOS than the declared minimum")
    (WORK / "dynamic-libraries.json").write_text(json.dumps(evidence, indent=2) + "\n")
    manifest(runtime)
    print("Runtime staged:", runtime)
    return runtime


def bundle(runtime):
    release = json.loads((runtime / "release.json").read_text())
    current_sha = run("git", "-C", ROOT, "rev-parse", "HEAD", capture_output=True, text=True).stdout.strip()
    if (release.get("source_tree_clean") is not True or release.get("source_commit") != current_sha
            or release.get("version") != VERSION):
        raise RuntimeError("commit source changes and restage the current version before packaging")
    if run("git", "-C", ROOT, "status", "--porcelain", capture_output=True, text=True).stdout.strip():
        raise RuntimeError("commit source changes before creating a distributable DMG")
    # Reject a reused staging tree if any resource changed after its inventory.
    run(runtime / "python/bin/python3", "-B", "-c",
        "import sys; sys.path.insert(0, sys.argv[1]); import resources; resources.verify(sys.argv[2])",
        runtime / "scripts/desktop", runtime)
    image_dir = WORK / "image"
    if image_dir.exists():
        shutil.rmtree(image_dir)
    contents = image_dir / APP_NAME / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    binary = ROOT / "build/tauri-target/release/kiarabot-desktop"
    shutil.copy2(binary, contents / "MacOS/kiarabot-desktop")
    shutil.copytree(runtime, contents / "Resources/runtime", symlinks=True)
    shutil.copy2(ROOT / "launcher/desktop/icons/icon.icns", contents / "Resources/icon.icns")
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump({
            "CFBundleDisplayName": "KiaraBot Beta", "CFBundleName": "KiaraBot Beta",
            "CFBundleIdentifier": "dev.kiarabot.beta", "CFBundleExecutable": "kiarabot-desktop",
            "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "0.1.0",
            "CFBundleIconFile": "icon.icns",
            "CFBundleVersion": "4", "LSMinimumSystemVersion": MINIMUM_MACOS,
            "NSHighResolutionCapable": True, "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        }, stream)
    guides = contents / "Resources/使用说明"
    guides.mkdir()
    guide = ROOT / "docs/macos-beta-user-guide.md"
    (guides / "使用说明.md").write_text(
        guide.read_text().replace("(modules/desktop-qq.md)", "(QQ组件说明.md)"))
    shutil.copy2(ROOT / "docs/modules/desktop-qq.md", guides / "QQ组件说明.md")
    run("/usr/bin/codesign", "--force", "--sign", "-", contents.parent, capture_output=True)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", contents.parent)
    dmg = WORK / ("KiaraBot-%s-macos-arm64.dmg" % VERSION)
    with tempfile.TemporaryDirectory(prefix=".installer-", dir=WORK) as temporary:
        installer = Path(temporary)
        environment = installer / "venv"
        run("uv", "venv", "--python", sys.executable, environment)
        python = environment / "bin/python"
        run("uv", "pip", "install", "--python", python, "--require-hashes", "--only-binary", ":all:",
            "-r", ROOT / "scripts/package/dmg-requirements.txt")
        staged_dmg = installer / dmg.name
        run(python, "-B", ROOT / "scripts/package/dmg_layout.py", image_dir, staged_dmg, APP_NAME)
        staged_dmg.replace(dmg)
    dmg.with_suffix(".dmg.sha256").write_text(sha256(dmg) + "  " + dmg.name + "\n")
    print("Installable beta:", dmg)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-only", action="store_true")
    parser.add_argument("--reuse-runtime", action="store_true")
    args = parser.parse_args()
    runtime = WORK / "runtime" if args.reuse_runtime else stage_runtime()
    if not args.runtime_only:
        bundle(runtime)


if __name__ == "__main__":
    main()
