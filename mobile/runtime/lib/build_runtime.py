#!/usr/bin/env python3
"""Build the bundled Linux runtime used by the Android local cc-haha server.

The build is cross-architecture: it never executes binaries from the target
rootfs. Bun 1.4.3 (host architecture) installs production dependencies for
linux/<target cpu>, the resulting tree plus Ubuntu Base, the cc-haha server,
sharp, ripgrep and Termux proot are packed into a single .tar.xz.

Layout of runtime/out/<abi>:
  assets/runtime/manifest.json
  assets/runtime/rootfs-<abi>.tar.xz
  assets/runtime/licenses/*
  jniLibs/<abi>/lib{proot,proot-loader,talloc,android-shmem}.so
  build-report.json
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Iterable

RUNTIME_DIR = Path(__file__).resolve().parents[1]
MOBILE_DIR = RUNTIME_DIR.parent
REPO_DIR = MOBILE_DIR.parent

CACHE_DIR = Path(os.environ.get("CC_HAHA_RUNTIME_CACHE", RUNTIME_DIR / ".cache"))
WORK_DIR = Path(os.environ.get("CC_HAHA_RUNTIME_WORK", RUNTIME_DIR / ".work"))
OUT_DIR = Path(os.environ.get("CC_HAHA_RUNTIME_OUT", RUNTIME_DIR / "out"))

BUN_VERSION = "1.4.3"
UBUNTU_VERSION = "24.04.5"
PROOT_VERSION = "5.1.107.105"
TALLOC_VERSION = "2.6.0"
ANDROID_SHMEM_VERSION = "0.7"
RIPGREP_VERSION = "15.1.0"
SHARP_VERSION = "0.34.5"
SOURCE_DATE_EPOCH = int(os.environ.get("SOURCE_DATE_EPOCH", "1767225600"))
RUNTIME_SCHEMA = 1

UBUNTU_PINS = {
    "ubuntu-base-24.04.5-base-arm64.tar.gz": "a91d5a93010193712d346d761372b7c9db6dfcf093893161c64ca107f05914f2",
    "ubuntu-base-24.04.5-base-amd64.tar.gz": "e77b6f10c2590cef872b33ee9f635a0e3fd1f57fb074c0e52b5c7f56147a0c86",
}
BUN_PINS = {
    "bun-linux-aarch64.zip": "efa9813da5ed72423bf847f916e8d2c47c0d776add972354026a75e10da9aa21",
    "bun-linux-x64.zip": "3e730528d89775f03f87f05c06787c4df4099d0a37f3f252e7b829cb23816e18",
}
TERMUX_PINS = {
    "proot_5.1.107.105_aarch64.deb": "da329490a50b9708d3be17357013cb3cd1c20b84c1849b51d437cb19ea2b1439",
    "proot_5.1.107.105_x86_64.deb": "34ffe5451db21351365202c4932b0713d668628c34aad4a04046fe2dacc9e388",
    "libtalloc_2.6.0_aarch64.deb": "9e1a28ccd53d96cf3f45ee51275f006f642cada4ee551dc38a1a96d4978d753d",
    "libtalloc_2.6.0_x86_64.deb": "55769ac31bb6ff4ac4ef3df9e12d4d78a48ac788047d3b45581bdcf577c93fff",
    "libandroid-shmem_0.7_aarch64.deb": "0da3a24d558b93c92bcf8d611e0826a99ff96e396b148e6cdf33b47c47c57ff6",
    "libandroid-shmem_0.7_x86_64.deb": "ffa9e4c87467b158b148d0ff92dda796aa038276c2075af3269cdcdb06f25797",
}
RIPGREP_PINS = {
    "ripgrep-15.1.0-aarch64-unknown-linux-gnu.tar.gz": "2b661c6ef508e902f388e9098d9c4c5aca72c87b55922d94abdba830b4dc885e",
    "ripgrep-15.1.0-x86_64-unknown-linux-musl.tar.gz": "1c9297be4a084eea7ecaedf93eb03d058d6faae29bbc57ecdaf5063921491599",
}


@dataclass(frozen=True)
class Abi:
    name: str
    ubuntu: str
    termux: str
    bun_asset: str
    bun_cpu: str
    sharp_suffix: str
    ripgrep_asset: str
    ripgrep_triple: str


ABIS = {
    "arm64-v8a": Abi(
        name="arm64-v8a",
        ubuntu="arm64",
        termux="aarch64",
        bun_asset="bun-linux-aarch64.zip",
        bun_cpu="arm64",
        sharp_suffix="linux-arm64",
        ripgrep_asset="ripgrep-15.1.0-aarch64-unknown-linux-gnu.tar.gz",
        ripgrep_triple="aarch64-unknown-linux-gnu",
    ),
    "x86_64": Abi(
        name="x86_64",
        ubuntu="amd64",
        termux="x86_64",
        bun_asset="bun-linux-x64.zip",
        bun_cpu="x64",
        sharp_suffix="linux-x64",
        ripgrep_asset="ripgrep-15.1.0-x86_64-unknown-linux-musl.tar.gz",
        ripgrep_triple="x86_64-unknown-linux-musl",
    ),
}


def log(message: str) -> None:
    print(f"[cc-haha runtime] {message}", file=sys.stderr, flush=True)


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    raise SystemExit(f"[cc-haha runtime] error: {message}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(urls: Iterable[str], dest: Path, expected: str | None, label: str | None = None) -> Path:
    """Download to dest, verifying the expected sha256. Existing valid files are reused."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and (not expected or sha256_file(dest) == expected):
        return dest
    errors: list[str] = []
    for url in urls:
        if not url:
            continue
        log(f"download {label or dest.name} <- {url}")
        temp = dest.with_name(dest.name + ".part")
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "cc-haha-local-runtime-builder/1"},
            )
            with urllib.request.urlopen(request, timeout=120) as response, temp.open("wb") as out:
                shutil.copyfileobj(response, out, 1024 * 1024)
            actual = sha256_file(temp)
            if expected and actual != expected:
                raise RuntimeError(f"sha256 mismatch: got {actual}, expected {expected}")
            temp.replace(dest)
            return dest
        except Exception as error:  # try the next mirror
            errors.append(f"{url}: {error}")
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
    raise RuntimeError("download failed for %s\n%s" % (label or dest.name, "\n".join(errors)))


def normalize_member(name: str) -> str | None:
    cleaned = name.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    if not cleaned or cleaned == ".":
        return None
    parts = [part for part in cleaned.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"unsafe archive member path: {name!r}")
    return "/".join(parts)


def remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        for child in path.iterdir():
            remove_path(child)
        path.rmdir()


def chmod_path(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def extract_tarfile(tar: tarfile.TarFile, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for member in tar:
        rel = normalize_member(member.name)
        if rel is None:
            continue
        target = dest / rel
        if member.isdir():
            if target.is_symlink() or target.is_file():
                target.unlink()
            target.mkdir(parents=True, exist_ok=True)
            chmod_path(target, member.mode & 0o7777)
        elif member.issym():
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink() or target.exists():
                remove_path(target)
            target.symlink_to(member.linkname)
        elif member.islnk():
            link_rel = normalize_member(member.linkname)
            if link_rel is None:
                continue
            source = dest / link_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink() or target.exists():
                remove_path(target)
            if source.exists():
                try:
                    os.link(source, target)
                except OSError:
                    shutil.copy2(source, target)
            else:
                continue
        elif member.isfile():
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink() or target.is_dir():
                remove_path(target)
            source = tar.extractfile(member)
            if source is None:
                continue
            with source, target.open("wb") as out:
                shutil.copyfileobj(source, out, 1024 * 1024)
            chmod_path(target, member.mode & 0o7777)


def extract_tar_bytes(data: bytes, suffix: str, dest: Path) -> None:
    if suffix.endswith(".zst"):
        zstd = shutil.which("zstd")
        if not zstd:
            raise RuntimeError("zstd is required to unpack zstd-compressed .deb archives")
        with tempfile.TemporaryDirectory(prefix="cc-haha-zst-") as temp_dir:
            archive = Path(temp_dir) / "data.tar.zst"
            archive.write_bytes(data)
            process = subprocess.Popen(
                [zstd, "-dc", str(archive)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            assert process.stdout is not None
            try:
                with tarfile.open(fileobj=process.stdout, mode="r|") as tar:
                    extract_tarfile(tar, dest)
            finally:
                _, stderr = process.communicate()
            if process.returncode != 0:
                raise RuntimeError(f"zstd failed: {stderr.decode(errors='replace')}")
        return
    if suffix.endswith(".xz"):
        with lzma.open(io.BytesIO(data), "rb") as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
            extract_tarfile(tar, dest)
        return
    if suffix.endswith(".gz"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
            extract_tarfile(tar, dest)
        return
    if suffix.endswith(".tar"):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            extract_tarfile(tar, dest)
        return
    raise RuntimeError(f"unsupported .deb data member: {suffix}")


def ar_members(path: Path) -> Iterable[tuple[str, bytes]]:
    data = path.read_bytes()
    if not data.startswith(b"!<arch>\n"):
        raise RuntimeError(f"not an ar archive: {path}")
    offset = 8
    while offset + 60 <= len(data):
        header = data[offset : offset + 60]
        offset += 60
        name = header[:16].decode("utf-8", errors="replace").strip().rstrip("/")
        try:
            size = int(header[48:58].decode("ascii").strip())
        except ValueError as error:
            raise RuntimeError(f"invalid ar header in {path}") from error
        payload = data[offset : offset + size]
        offset += size + (size & 1)
        if name and not name.startswith("#1/"):
            yield name, payload


def extract_deb(deb: Path, dest: Path) -> None:
    for name, payload in ar_members(deb):
        if name.startswith("data.tar"):
            extract_tar_bytes(payload, name, dest)
            return
    raise RuntimeError(f"no data.tar member in {deb}")


# ---------------------------------------------------------------------------
# Ubuntu package index resolution (only for optional extras such as git)
# ---------------------------------------------------------------------------


@dataclass
class DebPackage:
    name: str
    version: str
    filename: str
    sha256: str
    depends: str
    predepends: str
    provides: str


class UbuntuRepo:
    def __init__(self, abi: Abi):
        self.abi = abi
        self.mirrors = (
            "https://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports"
            if abi.ubuntu == "arm64"
            else "https://mirrors.tuna.tsinghua.edu.cn/ubuntu"
        )
        self.fallback = (
            "https://ports.ubuntu.com/ubuntu-ports"
            if abi.ubuntu == "arm64"
            else "http://archive.ubuntu.com/ubuntu"
        )
        self.index_dir = CACHE_DIR / "ubuntu" / "index"
        self._records: dict[str, DebPackage] | None = None
        self._providers: dict[str, DebPackage] | None = None
        self.loaded_components: list[str] = []

    def _load_component(self, component: str) -> None:
        if self._records is None:
            self._records = {}
            self._providers = {}
        assert self._providers is not None
        file_name = f"noble-{self.abi.ubuntu}-{component}-Packages.xz"
        dest = self.index_dir / file_name
        if not dest.exists():
            urls = [
                f"{mirror}/dists/noble/{component}/binary-{self.abi.ubuntu}/Packages.xz"
                for mirror in (self.mirrors, self.fallback)
            ]
            fetch(urls, dest, None, label=f"Ubuntu {component} index")
        current: dict[str, str] = {}

        def finish() -> None:
            if not current.get("Package"):
                return
            package = DebPackage(
                name=current.get("Package", ""),
                version=current.get("Version", ""),
                filename=current.get("Filename", ""),
                sha256=current.get("SHA256", ""),
                depends=current.get("Depends", ""),
                predepends=current.get("Pre-Depends", ""),
                provides=current.get("Provides", ""),
            )
            if package.name not in self._records or self._records[package.name].version < package.version:
                self._records[package.name] = package
            for item in package.provides.split(","):
                virtual = item.strip().split("(")[0].split(":")[0].strip()
                if virtual and virtual not in self._providers:
                    self._providers[virtual] = package

        with lzma.open(dest, "rt", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if not line.strip():
                    finish()
                    current = {}
                    continue
                if line[0] in " \t" or ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip()
                if key in ("Package", "Version", "Filename", "SHA256", "Depends", "Pre-Depends", "Provides"):
                    current[key] = value.strip()
        finish()
        self.loaded_components.append(component)

    def lookup(self, name: str) -> DebPackage | None:
        assert self._records is not None and self._providers is not None
        if name in self._records:
            return self._records[name]
        if name in self._providers:
            return self._providers[name]
        if "universe" not in self.loaded_components:
            self._load_component("universe")
            if name in self._records:
                return self._records[name]
            if name in self._providers:
                return self._providers[name]
        return None

    def ensure(self) -> None:
        if self._records is None:
            self._load_component("main")

    def deb_url(self, package: DebPackage) -> list[str]:
        path = package.filename.lstrip("/")
        return [
            f"{mirror}/{path}"
            for mirror in (self.mirrors, self.fallback)
        ]


def installed_base_packages(rootfs: Path) -> set[str]:
    status = rootfs / "var/lib/dpkg/status"
    result: set[str] = set()
    if not status.is_file():
        return result
    for line in status.read_text(errors="replace").splitlines():
        if line.startswith("Package: "):
            result.add(line[len("Package: ") :].strip())
    return result


def dependency_groups(text: str) -> list[list[str]]:
    groups: list[list[str]] = []
    for raw_group in text.split(","):
        alternatives: list[str] = []
        for raw_alt in raw_group.split("|"):
            alt = re.sub(r"\([^)]*\)", "", raw_alt)
            alt = re.sub(r"\[[^\]]*\]", "", alt)
            alt = re.sub(r"<[^>]*>", "", alt)
            name = alt.strip().split(":")[0].strip()
            if name:
                alternatives.append(name)
        if alternatives:
            groups.append(alternatives)
    return groups


def resolve_ubuntu_packages(rootfs: Path, abi: Abi, wanted: list[str]) -> dict[str, DebPackage]:
    base = installed_base_packages(rootfs)
    repo = UbuntuRepo(abi)
    repo.ensure()
    selected: dict[str, DebPackage] = {}
    processed: set[str] = set()
    queue: list[str] = list(wanted)
    while queue:
        name = queue.pop(0)
        if name in base or name in processed:
            continue
        package = repo.lookup(name)
        if package is None:
            raise RuntimeError(f"Ubuntu package not found for {abi.ubuntu}: {name}")
        if package.name in base:
            processed.add(name)
            continue
        processed.add(name)
        selected[package.name] = package
        for group in dependency_groups(f"{package.predepends}, {package.depends}"):
            if any(alt in base or alt in processed or alt in selected for alt in group):
                continue
            choice: DebPackage | None = None
            for alt in group:
                candidate = repo.lookup(alt)
                if candidate is not None:
                    choice = candidate
                    break
            if choice is None:
                raise RuntimeError(
                    f"dependency {group[0]!r} of Ubuntu package {package.name} is unavailable"
                )
            if choice.name not in base and choice.name not in processed and choice.name not in selected:
                queue.append(choice.name)
    return selected


def install_ubuntu_packages(rootfs: Path, abi: Abi, wanted: list[str]) -> dict[str, str]:
    if not wanted:
        return {}
    log(f"resolving Ubuntu packages for {abi.ubuntu}: {' '.join(wanted)}")
    packages = resolve_ubuntu_packages(rootfs, abi, wanted)
    repo = UbuntuRepo(abi)
    versions: dict[str, str] = {}
    for name in sorted(packages):
        package = packages[name]
        dest = CACHE_DIR / "ubuntu" / "debs" / package.filename.replace("/", "_")
        fetch(repo.deb_url(package), dest, package.sha256, label=f"Ubuntu {name} {package.version}")
        log(f"unpack Ubuntu package {name} {package.version}")
        extract_deb(dest, rootfs)
        versions[name] = package.version
    return versions


# ---------------------------------------------------------------------------
# Host Bun and dependency installation
# ---------------------------------------------------------------------------


def host_bun_asset() -> str:
    machine = os.uname().machine
    if machine in ("aarch64", "arm64"):
        return "bun-linux-aarch64.zip"
    return "bun-linux-x64.zip"


def ensure_bun_zip(asset: str) -> Path:
    dest = CACHE_DIR / "bun" / BUN_VERSION / asset
    urls = [
        f"https://github.com/oven-sh/bun/releases/download/bun-v{BUN_VERSION}/{asset}",
    ]
    return fetch(urls, dest, BUN_PINS[asset], label=asset)


def extract_bun(asset: str, dest_binary: Path) -> str:
    archive = ensure_bun_zip(asset)
    dest_binary.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as zipped:
        candidate = next(
            (name for name in zipped.namelist() if name.endswith("/bun")),
            None,
        )
        if candidate is None:
            raise RuntimeError(f"bun binary not found in {archive}")
        with zipped.open(candidate) as source, dest_binary.open("wb") as out:
            shutil.copyfileobj(source, out, 1024 * 1024)
    chmod_path(dest_binary, 0o755)
    return sha256_file(dest_binary)


def host_bun() -> Path:
    dest_dir = CACHE_DIR / "bun" / BUN_VERSION / "host"
    binary = dest_dir / "bun"
    marker = dest_dir / "asset.txt"
    asset = host_bun_asset()
    if binary.is_file() and marker.is_file() and marker.read_text().strip() == asset:
        return binary
    extract_bun(asset, binary)
    marker.write_text(asset + "\n")
    log(f"host bun {BUN_VERSION} ({asset}) ready")
    return binary


def install_dependencies(abi: Abi, work: Path) -> Path:
    prefix = work / "deps"
    remove_path(prefix)
    prefix.mkdir(parents=True)
    for name in ("package.json", "bun.lock", "bunfig.toml"):
        shutil.copy2(REPO_DIR / name, prefix / name)
    bun = host_bun()
    command = [
        str(bun),
        "install",
        "--production",
        "--frozen-lockfile",
        "--ignore-scripts",
        f"--os=linux",
        f"--cpu={abi.bun_cpu}",
    ]
    log("running " + " ".join(command))
    started = time.time()
    with tempfile.TemporaryFile(mode="w+b") as output:
        result = subprocess.run(command, cwd=prefix, stdout=output, stderr=subprocess.STDOUT)
        output.seek(0)
        text = output.read().decode(errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"bun install failed:\n{text[-4000:]}")
    log(f"bun install finished in {time.time() - started:.1f}s")

    modules = prefix / "node_modules"
    img_dir = modules / "@img"
    keep = {
        f"sharp-{abi.sharp_suffix}",
        f"sharp-libvips-{abi.sharp_suffix}",
    }
    if img_dir.is_dir():
        for child in sorted(img_dir.iterdir()):
            if child.name.startswith("sharp-") and child.name not in keep:
                log(f"removing non-target sharp package @img/{child.name}")
                remove_path(child)
    for required in (
        modules / "sharp" / "package.json",
        modules / "@img" / f"sharp-{abi.sharp_suffix}" / "lib" / f"sharp-{abi.sharp_suffix}.node",
        modules / "@img" / f"sharp-libvips-{abi.sharp_suffix}" / "lib",
    ):
        if not required.exists():
            raise RuntimeError(f"target dependency missing after bun install: {required}")

    # Types and source maps are never read by Bun at runtime.
    for path in list(modules.rglob("*")):
        if not path.is_file():
            continue
        if path.name.endswith((".d.ts", ".d.mts", ".d.cts", ".map", ".tsbuildinfo")):
            path.unlink()
    return modules


# ---------------------------------------------------------------------------
# cc-haha tree, ripgrep, Termux jniLibs
# ---------------------------------------------------------------------------

EXCLUDED_DIR_NAMES = {"__tests__", "__fixtures__", "__snapshots__", "node_modules", ".git"}
EXCLUDED_SUFFIXES = (
    ".test.ts",
    ".test.tsx",
    ".test.js",
    ".test.jsx",
    ".test.mjs",
    ".test.cjs",
    ".spec.ts",
    ".spec.tsx",
    ".spec.js",
)


def copy_cc_haha(rootfs: Path) -> int:
    dest = rootfs / "opt" / "cc-haha"
    dest.mkdir(parents=True, exist_ok=True)
    for directory in ("bin", "stubs", "adapters"):
        shutil.copytree(REPO_DIR / directory, dest / directory, symlinks=True)
    for name in ("preload.ts", "package.json", "bunfig.toml", "tsconfig.json", "LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.md"):
        source = REPO_DIR / name
        if source.is_file():
            shutil.copy2(source, dest / name)

    copied = 0
    src_root = REPO_DIR / "src"
    for current, dirs, files in os.walk(src_root):
        dirs[:] = sorted(name for name in dirs if name not in EXCLUDED_DIR_NAMES)
        relative = Path(current).relative_to(src_root)
        (dest / "src" / relative).mkdir(parents=True, exist_ok=True)
        for name in sorted(files):
            if name == ".DS_Store" or name.endswith(EXCLUDED_SUFFIXES):
                continue
            source = Path(current) / name
            target = dest / "src" / relative / name
            if source.is_symlink():
                target.symlink_to(os.readlink(source))
            else:
                shutil.copy2(source, target)
            copied += 1
    chmod_path(dest / "bin" / "claude-haha", 0o755)
    chmod_path(dest / "bin" / "cc-haha", 0o755)
    return copied


def install_ripgrep(abi: Abi, rootfs: Path) -> str:
    asset = abi.ripgrep_asset
    dest = CACHE_DIR / "ripgrep" / RIPGREP_VERSION / asset
    fetch(
        [f"https://github.com/BurntSushi/ripgrep/releases/download/{RIPGREP_VERSION}/{asset}"],
        dest,
        RIPGREP_PINS[asset],
        label=asset,
    )
    target = rootfs / "usr" / "local" / "bin" / "rg"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest, mode="r:gz") as archive:
        member = next(
            (item for item in archive.getmembers() if item.isfile() and item.name.endswith("/rg")),
            None,
        )
        if member is None:
            raise RuntimeError(f"rg binary not found in {asset}")
        source = archive.extractfile(member)
        assert source is not None
        with source, target.open("wb") as out:
            shutil.copyfileobj(source, out, 1024 * 1024)
    chmod_path(target, 0o755)
    return sha256_file(target)


def patch_dynstr(path: Path, old: str, new: str) -> None:
    data = bytearray(path.read_bytes())
    old_bytes = old.encode() + b"\x00"
    if len(new) > len(old):
        raise ValueError("replacement string is longer than the original")
    new_bytes = new.encode() + b"\x00" * (len(old_bytes) - len(new))
    occurrences = data.count(old_bytes)
    if occurrences != 1:
        raise RuntimeError(f"expected one {old!r} in {path}, found {occurrences}")
    index = data.find(old_bytes)
    data[index : index + len(old_bytes)] = new_bytes
    path.write_bytes(data)


def build_jnilibs(abi: Abi, work: Path, assets_dir: Path) -> dict[str, dict[str, object]]:
    termux_repo = "https://packages.termux.dev/apt/termux-main"
    deb_names = {
        "proot": f"proot_{PROOT_VERSION}_{abi.termux}.deb",
        "libtalloc": f"libtalloc_{TALLOC_VERSION}_{abi.termux}.deb",
        "libandroid-shmem": f"libandroid-shmem_{ANDROID_SHMEM_VERSION}_{abi.termux}.deb",
    }
    pools = {"proot": "p", "libtalloc": "libt", "libandroid-shmem": "liba"}
    deb_paths: dict[str, Path] = {}
    for package, name in deb_names.items():
        dest = CACHE_DIR / "termux" / name
        url = f"{termux_repo}/pool/main/{pools[package]}/{package}/{name}"
        deb_paths[package] = fetch([url], dest, TERMUX_PINS[name], label=name)

    unpacked = work / "termux-debs"
    remove_path(unpacked)
    for deb in deb_paths.values():
        extract_deb(deb, unpacked)
    prefix = unpacked / "data" / "data" / "com.termux" / "files" / "usr"
    jni_dir = OUT_DIR / abi.name / "jniLibs" / abi.name
    remove_path(jni_dir)
    jni_dir.mkdir(parents=True, exist_ok=True)

    talloc_source = next(
        (path for path in sorted((prefix / "lib").glob("libtalloc.so.*")) if path.is_file() and not path.is_symlink()),
        None,
    )
    if talloc_source is None:
        raise RuntimeError("libtalloc.so.* not found in Termux libtalloc package")
    mapping = {
        "libproot.so": prefix / "bin" / "proot",
        "libproot-loader.so": prefix / "libexec" / "proot" / "loader",
        "libtalloc.so": talloc_source,
        "libandroid-shmem.so": prefix / "lib" / "libandroid-shmem.so",
    }
    sources = {
        "libproot.so": f"termux-main {deb_names['proot']}:usr/bin/proot",
        "libproot-loader.so": f"termux-main {deb_names['proot']}:usr/libexec/proot/loader",
        "libtalloc.so": f"termux-main {deb_names['libtalloc']}:usr/lib/{talloc_source.name}",
        "libandroid-shmem.so": f"termux-main {deb_names['libandroid-shmem']}:usr/lib/libandroid-shmem.so",
    }
    for name, source in mapping.items():
        if not source.is_file():
            raise RuntimeError(f"missing Termux binary {source}")
        target = jni_dir / name
        shutil.copy2(source, target)
        chmod_path(target, 0o755)
        original_sha = sha256_file(target)
        if name in ("libproot.so", "libtalloc.so"):
            patch_dynstr(target, "libtalloc.so.2", "libtalloc.so")
        log(f"jniLib {name}: {target.stat().st_size} bytes")

    licenses_dir = assets_dir / "licenses"
    licenses_dir.mkdir(parents=True, exist_ok=True)
    for package in deb_names:
        copyright_file = unpacked / "data" / "data" / "com.termux" / "files" / "usr" / "share" / "doc" / package / "copyright"
        if copyright_file.is_file():
            shutil.copy2(copyright_file, licenses_dir / f"{package}-copyright.txt")

    result: dict[str, dict[str, object]] = {}
    for name, source in mapping.items():
        target = jni_dir / name
        entry: dict[str, object] = {
            "sha256": sha256_file(target),
            "bytes": target.stat().st_size,
            "source": sources[name],
        }
        result[name] = entry
    return result


# ---------------------------------------------------------------------------
# Rootfs finish and tar packing
# ---------------------------------------------------------------------------


def prepare_rootfs_skeleton(rootfs: Path, abi: Abi, version_info: dict[str, object]) -> None:
    for relative in (
        "root",
        "root/.l2s",
        "root/.cc-haha",
        "root/.claude",
        "tmp",
        "var/lib/cc-haha/empty",
        "var/lib/cc-haha/shm",
        "opt/cc-haha",
        "usr/local/bin",
        "etc/ssl/certs",
    ):
        (rootfs / relative).mkdir(parents=True, exist_ok=True)
    chmod_path(rootfs / "tmp", 0o1777)
    chmod_path(rootfs / "var/lib/cc-haha/shm", 0o1777)
    chmod_path(rootfs / "root", 0o700)
    chmod_path(rootfs / "root/.l2s", 0o700)
    chmod_path(rootfs / "root/.cc-haha", 0o700)

    resolv = rootfs / "etc" / "resolv.conf"
    if resolv.is_symlink():
        resolv.unlink()
    resolv.parent.mkdir(parents=True, exist_ok=True)
    resolv.write_text("nameserver 1.1.1.1\nnameserver 8.8.8.8\n")

    hosts = rootfs / "etc" / "hosts"
    if hosts.is_file() or not hosts.exists():
        text = hosts.read_text(errors="replace") if hosts.is_file() else ""
        if "localhost" not in text:
            hosts.write_text(text + ("\n" if text and not text.endswith("\n") else "") + "127.0.0.1 localhost\n")

    host_ca = Path("/etc/ssl/certs/ca-certificates.crt")
    if host_ca.is_file():
        shutil.copy2(host_ca, rootfs / "etc/ssl/certs/ca-certificates.crt")
        cert_pem = rootfs / "etc/ssl/cert.pem"
        if cert_pem.is_symlink() or cert_pem.exists():
            remove_path(cert_pem)
        cert_pem.symlink_to("certs/ca-certificates.crt")

    host_zoneinfo = Path("/usr/share/zoneinfo")
    if host_zoneinfo.is_dir() and not (rootfs / "usr/share/zoneinfo/UTC").exists():
        target = rootfs / "usr/share/zoneinfo"
        remove_path(target)
        shutil.copytree(host_zoneinfo, target, symlinks=True)

    (rootfs / "etc/cc-haha").mkdir(parents=True, exist_ok=True)
    (rootfs / "etc/cc-haha/runtime.json").write_text(
        json.dumps(version_info, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )


def archive_rootfs(rootfs: Path, output: Path) -> tuple[str, int, int]:
    """Pack rootfs deterministically. Returns (sha256, compressed bytes, uncompressed bytes)."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(output.name + ".part")
    if temp.exists():
        temp.unlink()
    uncompressed_files = 0
    uncompressed_bytes = 0
    inode_map: dict[tuple[int, int], str] = {}

    with lzma.LZMAFile(temp, "wb", preset=6) as compressed:
        with tarfile.open(fileobj=compressed, mode="w|", format=tarfile.PAX_FORMAT) as tar:

            def add_directory(path: Path, rel: str) -> None:
                info = tar.gettarinfo(str(path), arcname=rel)
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                info.mtime = SOURCE_DATE_EPOCH
                tar.addfile(info)

            def add_tree(path: Path, rel: str) -> None:
                nonlocal uncompressed_files, uncompressed_bytes
                entries = sorted(path.iterdir(), key=lambda item: item.name)
                for entry in entries:
                    child_rel = f"{rel}/{entry.name}" if rel else entry.name
                    if entry.is_symlink():
                        info = tar.gettarinfo(str(entry), arcname=child_rel)
                        info.uid = info.gid = 0
                        info.uname = info.gname = "root"
                        info.mtime = SOURCE_DATE_EPOCH
                        tar.addfile(info)
                        continue
                    if entry.is_dir():
                        add_directory(entry, child_rel)
                        add_tree(entry, child_rel)
                        continue
                    if not entry.is_file():
                        continue
                    stat_result = entry.stat()
                    if stat_result.st_nlink > 1:
                        key = (stat_result.st_dev, stat_result.st_ino)
                        if key in inode_map:
                            info = tar.gettarinfo(str(entry), arcname=child_rel)
                            info.type = tarfile.LNKTYPE
                            info.linkname = inode_map[key]
                            info.size = 0
                            info.uid = info.gid = 0
                            info.uname = info.gname = "root"
                            info.mtime = SOURCE_DATE_EPOCH
                            tar.addfile(info)
                            continue
                        inode_map[key] = child_rel
                    info = tar.gettarinfo(str(entry), arcname=child_rel)
                    info.uid = info.gid = 0
                    info.uname = info.gname = "root"
                    info.mtime = SOURCE_DATE_EPOCH
                    with entry.open("rb") as handle:
                        tar.addfile(info, handle)
                    uncompressed_files += 1
                    uncompressed_bytes += stat_result.st_size

            add_tree(rootfs, "")
    digest = sha256_file(temp)
    temp.replace(output)
    return digest, output.stat().st_size, uncompressed_bytes


def launch_template() -> dict[str, object]:
    guest_env = [
        "HOME=/root",
        "USER=root",
        "LOGNAME=root",
        "SHELL=/bin/sh",
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG=C.UTF-8",
        "LC_ALL=C.UTF-8",
        "TERM=xterm-256color",
        "TMPDIR=/tmp",
        "XDG_DATA_DIRS=/usr/local/share:/usr/share:/system",
        "NODE_OPTIONS=--dns-result-order=ipv4first",
        "CC_HAHA_SKIP_DOTENV=1",
        "CC_HAHA_RIPGREP_PATH=/usr/local/bin/rg",
        "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt",
        "CC_HAHA_LOCAL_PORT={PORT}",
    ]
    argv = [
        "{NATIVE_LIB_DIR}/libproot.so",
        "--kill-on-exit",
        "--link2symlink",
        "--sysvipc",
        "-L",
        "-0",
        "--rootfs={ROOTFS}",
        "--cwd=/root",
        "-b",
        "/dev",
        "-b",
        "/dev/urandom:/dev/random",
        "-b",
        "/proc",
        "-b",
        "/proc/self/fd:/dev/fd",
        "-b",
        "/proc/self/fd/0:/dev/stdin",
        "-b",
        "/proc/self/fd/1:/dev/stdout",
        "-b",
        "/proc/self/fd/2:/dev/stderr",
        "-b",
        "/sys",
        "-b",
        "/system",
        "-b",
        "/apex",
        "-b",
        "{ROOTFS}/var/lib/cc-haha/empty:/sys/fs/selinux",
        "-b",
        "{ROOTFS}/var/lib/cc-haha/shm:/dev/shm",
        "/usr/bin/env",
        "-i",
        *guest_env,
        "{GUEST_ENV}",
        "/bin/sh",
        "-c",
        "umask 022; echo $$ > /tmp/cc-haha-server.pid; "
        "exec /usr/local/bin/bun /opt/cc-haha/bin/claude-haha "
        "server start --host 127.0.0.1 --port {PORT} --no-adapters",
    ]
    return {
        "argv": argv,
        "env": {
            "PROOT_LOADER": "{NATIVE_LIB_DIR}/libproot-loader.so",
            "PROOT_TMP_DIR": "{TMP}",
            "PROOT_L2S_DIR": "{ROOTFS}/root/.l2s",
            "LD_LIBRARY_PATH": "{NATIVE_LIB_DIR}",
        },
        "placeholders": {
            "{NATIVE_LIB_DIR}": "applicationInfo.nativeLibraryDir",
            "{ROOTFS}": "filesDir/local-runtime/rootfs",
            "{TMP}": "cacheDir/local-runtime-tmp",
            "{PORT}": "loopback port selected by the app",
            "{GUEST_ENV}": "standalone argv element replaced by KEY=VALUE pairs",
        },
    }


def build_abi(abi_name: str) -> None:
    abi = ABIS[abi_name]
    log(f"building {abi.name} (Ubuntu {abi.ubuntu}, Bun {abi.bun_cpu}, proot {abi.termux})")
    work = WORK_DIR / abi.name
    remove_path(work)
    work.mkdir(parents=True)

    base_archive_name = f"ubuntu-base-{UBUNTU_VERSION}-base-{abi.ubuntu}.tar.gz"
    base_archive = CACHE_DIR / "ubuntu" / UBUNTU_VERSION / base_archive_name
    fetch(
        [
            f"https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release/{base_archive_name}",
            f"https://mirrors.tuna.tsinghua.edu.cn/ubuntu-cdimage/ubuntu-base/releases/24.04/release/{base_archive_name}",
        ],
        base_archive,
        UBUNTU_PINS[base_archive_name],
        label=base_archive_name,
    )

    rootfs = work / "rootfs"
    rootfs.mkdir(parents=True)
    log(f"extracting {base_archive_name}")
    with tarfile.open(base_archive, mode="r:gz") as archive:
        extract_tarfile(archive, rootfs)

    extra_packages = os.environ.get("CC_HAHA_RUNTIME_PACKAGES", "git tzdata").split()
    extra_versions = install_ubuntu_packages(rootfs, abi, extra_packages)

    bun_sha = extract_bun(abi.bun_asset, rootfs / "usr/local/bin/bun")
    log(f"Bun {BUN_VERSION} ({abi.bun_asset}) installed: {bun_sha}")

    rg_sha = install_ripgrep(abi, rootfs)
    log(f"ripgrep {RIPGREP_VERSION} installed: {rg_sha}")

    modules = install_dependencies(abi, work)
    log("copying installed node_modules and cc-haha server tree")
    shutil.copytree(modules, rootfs / "opt/cc-haha/node_modules", symlinks=True)
    copied_files = copy_cc_haha(rootfs)
    log(f"copied {copied_files} cc-haha source files")

    assets_dir = OUT_DIR / abi.name / "assets" / "runtime"
    remove_path(assets_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)
    jni_info = build_jnilibs(abi, work, assets_dir)

    mobile_package = json.loads((MOBILE_DIR / "package.json").read_text())
    root_package = json.loads((REPO_DIR / "package.json").read_text())
    version_info = {
        "mobile": mobile_package.get("version", "0.0.0"),
        "cc-haha": root_package.get("version", "0.0.0"),
        "bun": BUN_VERSION,
        "ubuntu": UBUNTU_VERSION,
        "proot": PROOT_VERSION,
        "talloc": TALLOC_VERSION,
        "android-shmem": ANDROID_SHMEM_VERSION,
        "ripgrep": RIPGREP_VERSION,
        "sharp": SHARP_VERSION,
        "extraPackages": extra_versions,
    }
    prepare_rootfs_skeleton(rootfs, abi, version_info)

    archive_name = f"rootfs-{abi.name}.tar.xz"
    archive_path = assets_dir / archive_name
    log("packing rootfs (tar.xz)")
    started = time.time()
    archive_sha, archive_bytes, uncompressed_bytes = archive_rootfs(rootfs, archive_path)
    log(
        f"packed {archive_bytes / 1024 / 1024:.1f} MiB in {time.time() - started:.1f}s "
        f"(sha256 {archive_sha[:16]}…)"
    )

    runtime_version = f"cc-haha-{mobile_package.get('version', '0.0.0')}-{abi.name}-{archive_sha[:12]}"
    manifest = {
        "schema": RUNTIME_SCHEMA,
        "runtimeVersion": runtime_version,
        "abi": abi.name,
        "archive": archive_name,
        "archiveSha256": archive_sha,
        "archiveBytes": archive_bytes,
        "uncompressedBytes": uncompressed_bytes,
        "versions": version_info,
        "launch": launch_template(),
        "health": {
            "path": "/health",
            "verifyPath": "/api/h5-access/verify",
            "tokenEnv": "CC_HAHA_LOCAL_ACCESS_TOKEN",
        },
        "stop": {"pidFile": "/tmp/cc-haha-server.pid"},
        "jniLibs": jni_info,
    }
    manifest_path = assets_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

    report = {
        "abi": abi.name,
        "runtimeVersion": runtime_version,
        "archive": archive_name,
        "archiveSha256": archive_sha,
        "archiveBytes": archive_bytes,
        "uncompressedBytes": uncompressed_bytes,
        "sourceFiles": copied_files,
        "versions": version_info,
        "inputs": {
            "ubuntuBaseSha256": sha256_file(base_archive),
            "bunSha256": bun_sha,
            "ripgrepSha256": rg_sha,
            "jniLibs": jni_info,
        },
    }
    (OUT_DIR / abi.name / "build-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )

    index_path = OUT_DIR / "manifest.json"
    index: dict[str, object] = {"schema": RUNTIME_SCHEMA, "abis": {}}
    if index_path.is_file():
        try:
            existing = json.loads(index_path.read_text())
            if isinstance(existing.get("abis"), dict):
                index["abis"] = existing["abis"]
        except (json.JSONDecodeError, AttributeError):
            pass
    index["abis"][abi.name] = {  # type: ignore[index]
        "runtimeVersion": runtime_version,
        "archiveSha256": archive_sha,
        "archiveBytes": archive_bytes,
        "versions": version_info,
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n")

    if os.environ.get("CC_HAHA_KEEP_WORK") != "1":
        remove_path(work)
    log(f"done {abi.name}: {manifest_path}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "abi",
        nargs="*",
        choices=[*ABIS.keys()],
        help="target Android ABI (default: arm64-v8a)",
    )
    args = parser.parse_args(argv)
    targets = args.abi or ["arm64-v8a"]
    for target in targets:
        build_abi(target)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(130)
