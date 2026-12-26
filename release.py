"""Build signed release assets locally. Publishing is a separate, explicit action."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

import signing
import updater as up


ROOT = Path(__file__).resolve().parent
VER = up.VERSION
TAG = "v" + VER
OUT = ROOT / "releases" / TAG
ZIP = OUT / up.package_name(VER)
MANIFEST = OUT / up.MANIFEST
NOTES = OUT / "release_notes.txt"
SOURCE = OUT / f"EveryTime-{TAG}-source.zip"
# Never recursively copy the workspace. Files outside this list stay private.
SOURCE_FILES = (
    "app.py", "assistant_plan.py", "assistant_ui.py", "codex_client.py", "insights.py",
    "install_update.py", "planner.py", "release_channel.py", "release.py", "report_bridge.py",
    "research.py", "scheduling.py", "signing.py", "sticky_note.py", "timeline.py", "update_ui.py",
    "updater.py", "test_assistant.py", "test_connected.py", "test_daily_report.py", "test_desktop.py",
    "test_planning.py", "test_report_bridge.py", "test_updater.py", "EveryTime.spec", "everytime.ico",
    "update-channel.json", "release_notes.txt", "requirements.txt", "EveryTime-Codex.md",
    "BUILD.md", "LICENSE", "README.md", ".gitignore",
)


def source_files():
    for name in SOURCE_FILES:
        path = ROOT / name
        if name == "README.md" and (ROOT / "GitHub-README.md").is_file():
            path = ROOT / "GitHub-README.md"
        if path.is_symlink() or not path.is_file() or path.resolve().parent != ROOT:
            raise ValueError(f"请检查源码文件 {name}")
        data = path.read_bytes()
        if name != "everytime.ico":
            text = data.decode("utf-8-sig")
            if re.search(r"(?i)-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{16,}|[A-Z]:[\\/]Users[\\/]", text):
                raise ValueError(f"源码内可能含有个人路径或密钥，请核对 {name}")
        yield "EveryTime-" + TAG + "/" + name, data


def source():
    files = list(source_files())
    OUT.mkdir(exist_ok=True, parents=True)
    with zipfile.ZipFile(SOURCE, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files:
            archive.writestr(name, data)
    print("源码已整理，请在发布前核对内容", SOURCE)


def verify_source():
    with zipfile.ZipFile(SOURCE) as archive:
        files = dict(source_files())
        if archive.namelist() != list(files) or any(archive.read(n) != data for n, data in files.items()):
            raise ValueError("源码附件与当前项目不一致，请核对版本。")


def build():
    if OUT.exists():
        raise ValueError(f"{OUT} 已存在。为避免覆盖已发布版本，请先递增版本号。")
    key = signing.load()
    base = up.channel()
    notes = (ROOT / "release_notes.txt").read_text(encoding="utf-8-sig").strip()
    if not base or not 1 <= len(notes) <= 2000:
        raise ValueError("请检查更新地址和更新说明。")
    subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest", "discover"], cwd=ROOT, check=True)
    OUT.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="EveryTime-build-") as work:
        work = Path(work)
        dist = work / "dist"
        subprocess.run([sys.executable, "-m", "PyInstaller", "--log-level", "WARN",
                        "--distpath", dist, "--workpath", work / "work", "EveryTime.spec"], cwd=ROOT, check=True)
        bundle = dist / "EveryTime"
        shutil.copyfile(dist / "EveryTimeUpdate.exe", bundle / "EveryTimeUpdate.exe")
        shutil.copyfile(ROOT / "EveryTime-Codex.md", bundle / "使用说明.txt")
        (bundle / up.CHANNEL).write_text(json.dumps({"base_url":base}), encoding="utf-8")
        (bundle / "version.txt").write_text(VER,encoding="ascii")
        archive = work / ZIP.name
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    rel = path.relative_to(bundle)
                    if (rel.parts[0] not in (*up.PROGRAM, up.CHANNEL) or path.is_symlink() or
                            path.suffix.lower() in (".key",".dpapi",".sqlite",".sqlite3",".db",".pfx",".pem",".env",".log")
                            or path.name.lower() in ("auth.json","config.toml","signing.py","release.py")):
                        raise ValueError(f"疑似非分发文件 {rel}")
                    z.write(path, "EveryTime/" + rel.as_posix())
        with zipfile.ZipFile(archive) as z:
            up.inspect_zip(z)
            if z.testzip():
                raise ValueError("安装包文件损坏")
        with archive.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        release = dict(product=up.PRODUCT, version=VER, size=archive.stat().st_size, sha256=digest, notes=notes)
        signature = base64.b64encode(key.sign(up.canonical(release))).decode("ascii")
        data = up.canonical({"release":release, "signature":signature})
        up.validate_file(archive, up.verify(data))
        OUT.mkdir()
        shutil.copyfile(archive, ZIP)
        MANIFEST.write_bytes(data)
        NOTES.write_text(notes,encoding="utf-8")
        source()
        verify_source()
        print("已验证", ZIP, digest)


def verify():
    rel = up.verify(MANIFEST.read_bytes())
    if rel.version != VER or rel.notes != NOTES.read_text(encoding="utf-8"):
        raise ValueError("待发布版本与说明不匹配")
    up.validate_file(ZIP, rel)
    with zipfile.ZipFile(ZIP) as z:
        if json.loads(z.read("EveryTime/" + up.CHANNEL))["base_url"] != up.channel():
            raise ValueError("安装包的更新地址不一致")
    return rel


def publish():
    verify()
    verify_source()
    base = up.channel()
    if base != "https://github.com/RRC777/EveryTime":
        raise ValueError("请核对目标仓库")
    repo = base.removeprefix("https://github.com/")
    gh = Path(os.environ["LOCALAPPDATA"]) / "EveryTimePublisher/github-cli/bin/gh.exe"
    if not gh.is_file():
        gh = shutil.which("gh")
    if not gh:
        raise ValueError("请安装 GitHub CLI，或使用浏览器手动发布。")
    def run(*args):
        return subprocess.check_output([gh,*args],encoding="utf-8").strip()
    if run("api","user","--jq",".login").casefold() != repo.split("/")[0].casefold():
        raise ValueError("当前 GitHub 账号不符合发布仓库。")
    entries = json.loads(run("release","list","--repo",repo,"--json","tagName,isDraft,isPrerelease","--limit","100"))
    for item in entries:
        tag = item["tagName"]
        if tag == TAG or (not item["isDraft"] and not item["isPrerelease"]
                         and up.version(tag.removeprefix("v")) >= up.version(VER)):
            raise ValueError("存在同名或更高版本，已取消。")
    print(run("release","create",TAG,str(ZIP),str(MANIFEST),str(SOURCE),"--repo",repo,
              "--title","EveryTime " + VER + " · Windows x64","--notes-file",str(NOTES),"--latest"))


def online():
    local = verify()
    base = up.channel()
    remote, _ = up.check(base)
    if remote != local:
        raise ValueError("线上最新版本与本地发行包不符。")
    # A publisher verifies the current release. The app must still refuse same-version installs.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / ZIP.name
        with up.fetch(up.location(base, remote.version), 20) as response, path.open("xb") as f:
            while chunk := response.read(256 * 1024):
                if f.tell() + len(chunk) > remote.size:
                    raise ValueError("线上安装包超过签名清单的大小。")
                f.write(chunk)
        up.validate_file(path, remote)
        with zipfile.ZipFile(path) as archive:
            up.inspect_zip(archive)
            if archive.testzip() or archive.read("EveryTime/version.txt").decode("ascii") != VER:
                raise ValueError("线上安装包内容或版本有误。")
    print("线上清单、签名和匿名完整下载验证通过。", TAG)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=["build","verify","publish","online","source"])
    args = parser.parse_args()
    {"build":build, "verify":verify, "publish":publish, "online":online, "source":source}[args.action]()
