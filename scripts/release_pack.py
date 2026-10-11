"""一键发布：windowed onedir 打包 → zip → SHA256 manifest → GitHub Release 上传。

用法：python scripts/release_pack.py [--tag v20261011] [--skip-build]
前置：gh CLI 已认证（oniking099）；本脚本与打包均用当前 venv 解释器。

产物（上传为 release 附件，安装器按固定名消费）：
  SFE-full-{tag}.zip            # zip 顶层为 ScientificificFigureExtractor/
  release-manifest.json         # {"tag","zip_name","size_bytes","sha256",...}
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "ScientificFigureExtractor"
DIST_APP = ROOT / "dist" / APP_NAME
OUT_DIR = ROOT / "dist" / "release"
REPO = "oniking099/ScientificFigureExtractor"
MANIFEST_NAME = "release-manifest.json"

# 不进发布包的本机文件（用户 Key / 缓存 / 日志）
EXCLUDE_NAMES = {"user.yaml", ".deps_stamp"}
EXCLUDE_SUFFIXES = {".pyc"}
EXCLUDE_DIRS = {"__pycache__", "logs"}


def app_version() -> str:
    text = (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    import re

    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
    return m.group(1) if m else "?"


def build_windowed() -> int:
    print(">> 打包 windowed onedir…")
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_exe.py"), "--windowed"],
        cwd=str(ROOT),
    ).returncode


def make_zip(zip_path: Path) -> tuple[int, str]:
    """压 zip（顶层目录 APP_NAME/），返回 (size_bytes, zip 文件本身的 sha256)。"""
    if not DIST_APP.exists():
        raise SystemExit(f"[错误] 未找到 {DIST_APP}，请先打包")

    def keep(path: Path, is_dir: bool) -> bool:
        if is_dir:
            return path.name not in EXCLUDE_DIRS
        return path.name not in EXCLUDE_NAMES and path.suffix not in EXCLUDE_SUFFIXES

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(DIST_APP.rglob("*")):
            rel = path.relative_to(DIST_APP.parent)
            if not keep(path, path.is_dir()):
                print(f"   排除 {rel}")
                continue
            zf.write(path, rel)

    # 哈希必须对 zip 文件本身（安装器对下载文件做同口径校验）
    digest = hashlib.sha256()
    with zip_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return zip_path.stat().st_size, digest.hexdigest()


def publish(tag: str, zip_path: Path, manifest_path: Path) -> None:
    notes = (
        f"SFE {tag}（{app_version()} 代码线）自动发布。\n"
        f"- 程序包：{zip_path.name}（{zip_path.stat().st_size / (1 << 20):.0f} MB）\n"
        f"- 校验：见 {MANIFEST_NAME}\n"
        f"- 安装方式：把 SFE安装器.exe 发给使用者，双击即装。"
    )
    create = subprocess.run(
        ["gh", "release", "create", tag, str(zip_path), str(manifest_path),
         "--repo", REPO, "--title", f"SFE {tag}",
         "--notes", notes],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    if create.returncode == 0:
        print(f">> 已创建 release {tag} 并上传附件")
        return
    # 已存在该 tag → 覆盖上传附件
    upload = subprocess.run(
        ["gh", "release", "upload", tag, str(zip_path), str(manifest_path),
         "--repo", REPO, "--clobber"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    if upload.returncode != 0:
        raise SystemExit(
            f"[错误] 发布失败：\n{create.stderr}\n{upload.stderr}"
        )
    print(f">> release {tag} 已存在，附件已覆盖上传")


def main() -> int:
    parser = argparse.ArgumentParser(description="SFE 一键发布")
    parser.add_argument("--tag", default=time.strftime("v%Y%m%d"), help="如 v20261011")
    parser.add_argument("--skip-build", action="store_true", help="跳过打包（复用现有 dist）")
    args = parser.parse_args()

    if not args.skip_build:
        rc = build_windowed()
        if rc != 0:
            return rc

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = OUT_DIR / f"SFE-full-{args.tag}.zip"
    manifest_path = OUT_DIR / MANIFEST_NAME

    print(f">> 压缩 {zip_path.name} …")
    size, sha = make_zip(zip_path)

    import json

    manifest_path.write_text(json.dumps({
        "tag": args.tag,
        "zip_name": zip_path.name,
        "size_bytes": size,
        "sha256": sha,
        "app_version": app_version(),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f">> zip {size / (1 << 20):.0f} MB  sha256={sha[:16]}…")

    publish(args.tag, zip_path, manifest_path)
    print(f">> 完成。安装器（SFE安装器.exe）无需重发，拉取最新 release 即自动更新。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
