"""Check a stable release and stage the authenticated, bounded Windows x64 ZIP."""
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zipfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from release_channel import PUBLIC_KEY, VERSION

PRODUCT = "EveryTime-Windows-x64"
MANIFEST = PRODUCT + ".json"
ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CHANNEL = "update-channel.json"
PROGRAM = ("_internal", "EveryTimeReport.exe", "EveryTimeUpdate.exe", "使用说明.txt", "version.txt", "EveryTime.exe")
MAX_ZIP = 512 * 1024**2
MAX_EXPANDED = 1536 * 1024**2


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,5})(?:\.(?:0|[1-9]\d{0,5})){2}", value, re.ASCII):
        raise ValueError("版本号应为三段数字，例如 4.0.1")
    return tuple(map(int, value.split(".")))


def package_name(ver):
    version(ver)
    return f"EveryTime-v{ver}-Windows-x64.zip"


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class Release:
    product: str
    version: str
    size: int
    sha256: str
    notes: str

    @property
    def newer(self):
        return version(self.version) > version(VERSION)


def normalize(address):
    url = address.strip().rstrip("/")
    if not url:
        return ""
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or
            parts.query or parts.fragment or re.search(r"[\s\\]", url)):
        raise ValueError("请填写公开 HTTPS 下载目录或 GitHub 仓库，不要附带密码或查询参数。")
    if parts.hostname == "github.com" and not re.fullmatch(r"/[\w.-]+/[\w.-]+", parts.path):
        raise ValueError("请填写 GitHub 仓库首页地址。")
    if url.endswith("/" + MANIFEST):
        return url.rsplit("/", 1)[0]
    return url


def channel(root=ROOT):
    path = root / CHANNEL
    if not path.exists():
        return ""
    try:
        return normalize(json.loads(path.read_text(encoding="utf-8-sig"))["base_url"])
    except (OSError, KeyError, ValueError, AttributeError, TypeError) as exc:
        raise ValueError("请检查 update-channel.json 中的 base_url。") from exc


def location(base, ver=None):
    base = normalize(base)
    if not base:
        raise ValueError("尚未设置更新地址。")
    if urlsplit(base).hostname == "github.com":
        base += f"/releases/download/v{ver}" if ver else "/releases/latest/download"
    return base + "/" + (package_name(ver) if ver else MANIFEST)


def verify(raw):
    try:
        envelope = json.loads(raw)
        data = envelope["release"]
        signature = base64.b64decode(envelope["signature"], validate=True)
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY, validate=True))
        key.verify(signature, canonical(data))
        result = Release(**data)
        version(result.version)
        if (result.product != PRODUCT or type(result.size) is not int or not 0 < result.size <= MAX_ZIP
                or not re.fullmatch("[0-9a-f]{64}", result.sha256) or
                not isinstance(result.notes, str) or len(result.notes) > 2000):
            raise ValueError
        return result
    except (InvalidSignature, KeyError, TypeError, ValueError) as exc:
        raise ValueError("更新清单无效或签名不匹配，已停止更新。") from exc


def fetch(url, timeout):
    try:
        response = urlopen(Request(url, headers={"User-Agent": PRODUCT + "/" + VERSION,
                                                  "Cache-Control": "no-cache"}), timeout=timeout)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError("发布渠道尚未提供此版本的更新文件。") from exc
        raise ValueError(f"更新服务返回 {exc.code}，请稍后重试。") from exc
    except (URLError, TimeoutError) as exc:
        raise ValueError("无法连接更新服务，请检查网络后重试。") from exc
    dest = urlsplit(response.url)
    if dest.scheme != "https" or not dest.hostname:
        response.close()
        raise ValueError("更新下载地址无效")
    return response


def check(base):
    with fetch(location(base), 10) as response:
        raw = response.read(32769)
    if len(raw) > 32768:
        raise ValueError("更新清单过大")
    return verify(raw), raw


def validate_file(path, release):
    if path.stat().st_size != release.size:
        raise ValueError("文件大小不符，下载可能中断。")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != release.sha256:
            raise ValueError("安装包校验失败，请重新下载。")


def inspect_zip(archive):
    seen, total, files = set(), 0, []
    if len(archive.infolist()) > 12000:
        raise ValueError("安装包条目过多")
    for item in archive.infolist():
        name = item.filename.removesuffix("/")
        parts = name.split("/")
        if (parts[0] != "EveryTime" or any(
                p in ("", ".", "..") or p.endswith((" ", ".")) or os.path.isreserved(p) or
                "\\" in p or ":" in p for p in parts)
                or (item.external_attr >> 16) & 0o170000 == 0o120000
                or name.casefold() in seen):
            raise ValueError("安装包包含不安全或重复的路径")
        seen.add(name.casefold())
        if item.is_dir():
            continue
        if not ((len(parts) == 2 and parts[1] in (*PROGRAM[1:], CHANNEL)) or
                (len(parts) >= 3 and parts[1] == "_internal")):
            raise ValueError("安装包包含未知文件")
        total += item.file_size
        if total > MAX_EXPANDED:
            raise ValueError("解压体积过大")
        files.append((item, Path(*parts[1:])))
    names = {p.as_posix() for _, p in files}
    if not set(PROGRAM[1:]).issubset(names) or "_internal/base_library.zip" not in names:
        raise ValueError("程序文件不完整")
    return files, total


def stage(root, base, raw, progress, stopped):
    release = verify(raw)
    if not release.newer:
        raise ValueError("无需更新或版本已过期")
    if not (root / "EveryTimeUpdate.exe").is_file():
        raise ValueError("缺少更新程序，请重新解压完整安装包。")
    try:
        folder = Path(tempfile.mkdtemp(dir=root, prefix=".et-update-"))
    except OSError as exc:
        raise ValueError("当前目录不可写。请将完整程序移至自己的可写目录。") from exc
    try:
        if shutil.disk_usage(root).free < release.size * 2:
            raise ValueError("剩余磁盘空间不足")
        (folder / MANIFEST).write_bytes(raw)
        path = folder / "package.zip"
        count = 0
        start = time.monotonic()
        with fetch(location(base, release.version), 20) as response, path.open("xb") as f:
            while chunk := response.read(256 * 1024):
                if stopped.is_set():
                    raise InterruptedError("已取消下载")
                count += len(chunk)
                if count > release.size or time.monotonic() - start > 1800:
                    raise ValueError("下载超出大小或时间限制")
                f.write(chunk)
                progress(count * 100 // release.size)
        validate_file(path, release)
        with zipfile.ZipFile(path) as archive:
            _, size = inspect_zip(archive)
        if shutil.disk_usage(root).free < size + 40 * 1024**2:
            raise ValueError("磁盘空间不足，无法解压更新。")
        shutil.copyfile(root / "EveryTimeUpdate.exe", folder / "apply.exe")
        if stopped.is_set():
            raise InterruptedError("已取消下载")
        return folder
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
