"""Publisher only. The installer contains the public verification key, never this file."""
import argparse
import base64
from getpass import getpass
import os
from pathlib import Path
import win32crypt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import release_channel

FILE = Path(os.environ["LOCALAPPDATA"]) / "EveryTimePublisher" / "release-key.dpapi"


def public(key):
    return base64.b64encode(key.public_key().public_bytes_raw()).decode("ascii")


def store(key):
    FILE.parent.mkdir(exist_ok=True, parents=True)
    protected = win32crypt.CryptProtectData(key.private_bytes_raw(), "EveryTime publisher", None, None, None, 1)
    with FILE.open("xb") as f:
        f.write(protected)


def load():
    if not FILE.exists():
        raise ValueError("请先从加密备份还原原发布密钥。")
    key = Ed25519PrivateKey.from_private_bytes(win32crypt.CryptUnprotectData(
        FILE.read_bytes(), None, None, None, 1)[1])
    if public(key) != release_channel.PUBLIC_KEY:
        raise ValueError("发布密钥与软件中的公钥不匹配")
    return key


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="operation", required=True)
    actions.add_parser("init")
    for name in ("backup","restore"):
        actions.add_parser(name).add_argument("file",type=Path)
    args = parser.parse_args()
    if args.operation == "init":
        if release_channel.PUBLIC_KEY or FILE.exists():
            parser.error("已配置签名，禁止覆盖。")
        key = Ed25519PrivateKey.generate()
        store(key)
        path = Path(release_channel.__file__)
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('PUBLIC_KEY = ""', f'PUBLIC_KEY = "{public(key)}"'), encoding="utf-8")
        print("本机已配置发布签名。")
        return
    password = getpass("备份密码（输入不显示）").encode()
    if args.operation == "backup":
        if len(password) < 12 or password != getpass("再次输入密码").encode():
            parser.error("密码不足 12 字节或输入不一致")
        data = load().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.BestAvailableEncryption(password))
        with args.file.open("xb") as f:
            f.write(data)
    else:
        key = serialization.load_pem_private_key(args.file.read_bytes(), password)
        if not isinstance(key, Ed25519PrivateKey) or public(key) != release_channel.PUBLIC_KEY:
            parser.error("不是当前软件的发布密钥")
        store(key)


if __name__ == "__main__":
    main()
