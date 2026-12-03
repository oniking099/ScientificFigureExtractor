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
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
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


def build_windowed(dist, work) -> int:
    print(">> 打包 windowed onedir…")
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_exe.py"), "--windowed",
         "--distpath", str(dist), "--workpath", str(work)],
        cwd=str(ROOT),
    ).returncode


def make_zip(zip_path: Path, app=None, *, members=None) -> tuple[int, str]:
    """压 zip（顶层目录 APP_NAME/），返回 (size_bytes, zip 文件本身的 sha256)。"""
    app = app if app is not None else DIST_APP
    if not app.is_dir():
        raise SystemExit(f"[错误] 未找到 {app}，请先打包")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        if members is None:
            members = (path.relative_to(app) for path in app.rglob("*")
                       if path.is_file() and not EXCLUDE_DIRS.intersection(path.relative_to(app).parts)
                       and path.name not in EXCLUDE_NAMES and path.suffix not in EXCLUDE_SUFFIXES)
        for name in sorted(members):
            zf.write(app / name, Path(APP_NAME) / name)

    # 哈希必须对 zip 文件本身（安装器对下载文件做同口径校验）
    digest = hashlib.sha256()
    with zip_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return zip_path.stat().st_size, digest.hexdigest()


def publish(tag: str, zip_path: Path, manifest_path: Path, *, executable=None, evidence_parent=None,
            gate=None, expected=None) -> None:
    from build_offline import check_archive, digest, distributable_files

    if not all((executable, evidence_parent, gate, expected)):
        raise ValueError("缺少本次 ZIP 对应的候选程序及科学回归证据。")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tag):
        raise ValueError("发布标签无效。")
    # Pass private copies to gh. Another builder may legitimately replace the input archive.
    upload = Path(tempfile.mkdtemp(prefix='upload-', dir=evidence_parent))
    archive = upload / f"SFE-full-{tag}.zip"
    manifest = upload / MANIFEST_NAME
    shutil.copyfile(zip_path, archive)
    shutil.copyfile(manifest_path, manifest)
    record = json.loads(manifest.read_bytes())
    if (record.get('tag') != tag or record.get('zip_name') != archive.name
            or record.get('size_bytes') != archive.stat().st_size or record.get('sha256') != digest(archive)
            or record.get('pixel_regression') != gate['stamp']):
        raise ValueError('ZIP、清单及回归报告不属于同一次发布。')
    check_archive(archive, expected, gate, APP_NAME + '/')
    measured = Path(executable).parent
    if {name: digest(file) for name, file in distributable_files(measured).items()} != expected:
        raise ValueError('出包时的候选成员与冻结的回归副本不同。')
    from release_pixel_check import validate_pixel_checks
    from launcher.register_sfeproj import _registration_lock
    notes = (
        f"SFE {tag}（{app_version()} 代码线）自动发布。\n"
        f"- 程序包：{archive.name}（{archive.stat().st_size / (1 << 20):.0f} MB）\n"
        f"- 校验：见 {MANIFEST_NAME}\n"
        f"- 安装方式：把 SFE安装器.exe 发给使用者，双击即装。"
    )
    with _registration_lock():
        validate_pixel_checks(executable, evidence_parent, gate)
        create = subprocess.run(
            ["gh", "release", "create", tag, str(archive), str(manifest), "--draft",
             "--repo", REPO, "--title", f"SFE {tag}", "--notes", notes],
            cwd=str(ROOT), capture_output=True, text=True)
        publish_draft = True
        if create.returncode:
            existing = subprocess.run(["gh", "release", "view", tag, "--repo", REPO, "--json", "tagName,isDraft"],
                                      cwd=str(ROOT), capture_output=True, text=True)
            if existing.returncode or json.loads(existing.stdout).get('tagName') != tag:
                raise SystemExit(f"创建发布失败：{create.stderr}")
            # Preserve updates to an existing tag. Upload the manifest last so
            # an installer cannot accept an archive with the wrong digest.
            for asset in (archive, manifest):
                uploaded = subprocess.run(["gh", "release", "upload", tag, str(asset), "--repo", REPO, "--clobber"],
                                          cwd=str(ROOT), capture_output=True, text=True)
                if uploaded.returncode:
                    raise SystemExit(f"已核验的附件上传失败：{uploaded.stderr}")
            publish_draft = json.loads(existing.stdout).get('isDraft') is True
        if publish_draft:
            activate = subprocess.run(["gh", "release", "edit", tag, "--draft=false", "--repo", REPO],
                                      cwd=str(ROOT), capture_output=True, text=True)
            if activate.returncode:
                raise SystemExit(f"草稿已保留，正式发布失败：{activate.stderr}")
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        archive.replace(OUT_DIR / archive.name)
        manifest.replace(OUT_DIR / manifest.name)


def main() -> int:
    parser = argparse.ArgumentParser(description="SFE 一键发布")
    parser.add_argument("--tag", default=time.strftime("v%Y%m%d"), help="如 v20261011")
    parser.add_argument("--skip-build", action="store_true", help="跳过打包（复用现有 dist）")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.tag):
        parser.error("发布标签无效")
    scratch = ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='public-release-', dir=scratch))
    app = work / 'candidate' / APP_NAME
    built = DIST_APP
    if not args.skip_build:
        built = work / 'app-dist' / APP_NAME
        rc = build_windowed(built.parent, work / 'build')
        if rc != 0:
            return rc
    shutil.copytree(built, app, ignore=shutil.ignore_patterns(*EXCLUDE_NAMES, *EXCLUDE_DIRS, '*.pyc'))
    from build_offline import prepare_distributable
    gate, expected = prepare_distributable(app, Path.home() / ".paddleocr/whl", work)
    zip_path = work / f"SFE-full-{args.tag}.zip"
    manifest_path = work / MANIFEST_NAME

    print(f">> 压缩 {zip_path.name} …")
    size, sha = make_zip(zip_path, app, members=expected)

    manifest_path.write_text(json.dumps({
        "tag": args.tag,
        "zip_name": zip_path.name,
        "size_bytes": size,
        "sha256": sha,
        "app_version": app_version(),
        "pixel_regression": gate["stamp"],
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f">> zip {size / (1 << 20):.0f} MB  sha256={sha[:16]}…")

    publish(args.tag, zip_path, manifest_path, executable=app / (APP_NAME + ".exe"),
            evidence_parent=work, gate=gate, expected=expected)
    print(f">> 完成。安装器（SFE安装器.exe）无需重发，拉取最新 release 即自动更新。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
