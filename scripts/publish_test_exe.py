"""Build a permanent personal EXE, verify a real project, then register its open command."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from build_exe import CONFIG_FILES, NAME, ROOT, build_environment
from build_offline import MODELS, build_info, canonical_code, digest, offline_runtime_files, verify_sources
from verify_offline_installer import verify_application
from launcher import register_sfeproj
from release_pixel_check import run_pixel_checks, validate_pixel_checks
from launcher.release_evidence import runtime_digest

RELEASES = ROOT / "dist" / "工程关联"
EVIDENCE = "工程关联核验.json"
# These seven pre-existing optional/legacy modules were absent from the verified
# desktop release. Any extra omission, including a new module, is an error.
OPTIONAL_SOURCES = {
    "app/cli.py", "app/gui/dialogs/semantic_capture_dialog.py", "app/gui/preview/__init__.py",
    "app/lines/__init__.py", "app/utils/geometry.py", "app/v3/scale.py", "app/vlm/autofix.py",
}


def check_module_coverage(sources, root=ROOT):
    expected = {p.relative_to(root).as_posix() for p in (root / "app").rglob("*.py")}
    missing = expected.difference(sources, OPTIONAL_SOURCES)
    if missing:
        raise ValueError("EXE 缺少当前应用模块：" + ", ".join(sorted(missing)))


def checked_exe(path, destination=None):
    exe = Path(path).resolve(strict=True)
    release = Path(destination).resolve() if destination is not None else exe.parent.parent
    if (exe.name != NAME + ".exe" or exe.parent.name != NAME or release.parent != RELEASES
            or not re.fullmatch(r"\d{8}-\d{6}(?:-\d{6})?", release.name)):
        raise ValueError(f"请选择 {RELEASES} 的独立时间戳目录内的真实主程序：{exe}")
    if destination is not None:
        stage = exe.parent.parent
        if stage == ROOT / ".tmp" or not stage.is_relative_to(ROOT / ".tmp") or release.exists():
            raise ValueError(f"候选程序应位于项目临时目录，发布目录必须为全新路径：{exe} → {release}")
    newer = [proof.parent.name for proof in RELEASES.glob("*/" + EVIDENCE)
             if re.fullmatch(r"\d{8}-\d{6}(?:-\d{6})?", proof.parent.name)
             and proof.parent.name > release.name]
    if newer:
        raise ValueError(f"已有更新的已核验发布目录：{RELEASES / max(newer)}")
    return exe


def checked_project(path):
    project = Path(path).resolve(strict=True)
    if project.suffix.lower() != ".sfeproj" or not project.is_file():
        raise ValueError(f"请选择现有 .sfeproj 文件：{project}")
    return project


def checked_sources(exe):
    import yaml
    from app.core.config_manager import _model_connection
    from PyInstaller.archive.readers import CArchiveReader

    sources = verify_sources(exe)
    check_module_coverage(sources)
    try:
        settings = yaml.safe_load((ROOT / "config/user.yaml").read_text("utf-8"))
        expected = _model_connection(settings.get("llm", {}))
    except (AttributeError, yaml.YAMLError):
        raise ValueError("个人版模型配置格式无效") from None
    archive = CArchiveReader(str(exe)).open_embedded_archive("PYZ.pyz")
    if not expected or "sfe_personal_model" not in archive.toc:
        raise ValueError("缺少个人版内置模型配置")
    # Compare instructions without executing a module from the candidate EXE.
    code = compile(f"MODEL = {expected!r}\n", "", "exec", dont_inherit=True)
    if canonical_code(archive.extract("sfe_personal_model")) != canonical_code(code):
        raise ValueError("个人版内置模型配置与当前构建输入不符")
    for name in CONFIG_FILES:
        reference = digest(ROOT / "config" / name)
        for config in (exe.parent / "config", exe.parent / "_internal/config"):
            if digest(config / name) != reference:
                raise ValueError(f"打包配置与当前源码不符：{name}")
    prompts = ROOT / "docs/prompts"
    bundle = exe.parent / "_internal/docs/prompts"
    if file_hashes(prompts) != file_hashes(bundle):
        raise ValueError("打包提示词与当前源码不符")
    return sources


def file_hashes(directory):
    if not directory.is_dir():
        raise FileNotFoundError(directory)
    return {p.relative_to(directory).as_posix(): digest(p)
            for p in directory.rglob("*") if p.is_file()}


def release_build_info(exe, sources):
    models = {role: exe.parent / "ocr-models" / role / "inference.pdiparams" for role in MODELS}
    return build_info(exe, sources, models)


def carry_preferences(previous, exe):
    if previous is None or previous == exe or previous.name.casefold() != (NAME + ".exe").casefold():
        return
    old = previous.parent / "config/user.yaml"
    new = exe.parent / "config/user.yaml"
    if old.is_file():
        with tempfile.NamedTemporaryFile(dir=new.parent, delete=False) as f:
            temp = Path(f.name)
        try:
            shutil.copyfile(old, temp)
            os.replace(temp, new)
        finally:
            temp.unlink(missing_ok=True)


def copy_active_preferences(exe):
    # Read the executable Windows currently resolves. For a workspace handler
    # (pythonw) or an unassociated extension, there is no previous EXE profile.
    command = register_sfeproj._shell_open_command()
    if command:
        old = Path(register_sfeproj._shell_association_string(2))
        if old.is_file() and register_sfeproj._command_opens_project(command, old):
            carry_preferences(old.resolve(), exe)


def prepare_existing(exe, project, work, *, destination=None):
    """Complete a freshly built onedir without rebuilding it or changing Windows associations."""
    if destination is None:
        raise ValueError('回归核验只能准备临时目录里的候选，禁止改写已发布目录。')
    exe, project = checked_exe(exe, destination), checked_project(project)
    work = Path(work).resolve()
    if not work.is_relative_to(ROOT / ".tmp"):
        raise ValueError("核验临时目录必须位于项目 .tmp 下")
    if exe.parent.parent != work / "candidate":
        raise ValueError(f"候选必须放在本次工作目录的 candidate 子目录：{work}")
    work.mkdir(exist_ok=True, parents=True)
    sources = checked_sources(exe)
    if (exe.parent / "_internal/icuuc.dll").exists():
        raise ValueError("检测到与 Windows ICU 冲突的 DLL，请重建主程序")
    resources = offline_runtime_files(exe.parent, Path.home() / ".paddleocr/whl")
    for relative, source in resources.items():
        dest = exe.parent / relative
        if dest != source:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
    manifest = release_build_info(exe, sources)
    (exe.parent / "build-info.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    scientific = run_pixel_checks(exe, exe.parent.parent)
    # Run the real packaged GUI through argv in the offscreen Qt backend.
    smoke = Path(tempfile.mkdtemp(dir=work))
    proof = verify_application(exe, project, smoke)
    copy_active_preferences(exe)
    proof.update(app_sources=sources, build_id=manifest["build_id"], runtime_sha256=runtime_digest(exe.parent),
                 personal_profile_verified=True, project=str(project), pixel_regression=scientific)
    destination = Path(destination).resolve()
    final_exe = destination / NAME / exe.name
    proof.update(tested_exe_path=str(exe), real_exe_path=str(final_exe),
                 actual_log=str(final_exe.parent / "logs" / "sfe.log"))
    receipt = exe.parent.parent / EVIDENCE
    temporary = receipt.with_suffix(".tmp")
    temporary.write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(receipt)
    with register_sfeproj._registration_lock():
        checked_exe(exe, destination)
        validate_pixel_checks(exe, exe.parent.parent, scientific)
        destination.parent.mkdir(parents=True, exist_ok=True)
        exe.parent.parent.rename(destination)
    return destination / EVIDENCE


def activate_existing(exe, project):
    exe, project = checked_exe(exe), checked_project(project)
    proof = json.loads((exe.parent.parent / EVIDENCE).read_text("utf-8"))
    sources = checked_sources(exe)
    manifest = release_build_info(exe, sources)
    if (proof.get("real_exe_path") != str(exe) or proof.get("exe_sha256") != digest(exe)
            or proof.get("project_sha256") != digest(project)
            or not proof.get("normal_project_restore") or proof.get("check_env_exit_code") != 0
            or proof.get("personal_profile_verified") is not True
            or proof.get("app_sources") != sources or proof.get("build_id") != manifest["build_id"]
            or json.loads((exe.parent / "build-info.json").read_text("utf-8")) != manifest
            or proof.get("runtime_sha256") != runtime_digest(exe.parent)):
        raise ValueError("发布证据、工程、当前源码或运行文件已有变化，请重新准备此版本")
    def before_write():
        copy_active_preferences(exe)
    return register_sfeproj.register_release_executable(exe, project, before_write=before_write)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare-only", action="store_true", help="仅构建和核验，保留当前工程关联")
    modes.add_argument("--activate-existing", type=Path, metavar="EXE", help="重新验证并激活已准备好的成品")
    parser.add_argument("--project", required=True, type=Path, help="用于恢复核验的真实 .sfeproj 工程")
    args = parser.parse_args(argv)
    project = checked_project(args.project)
    exe = args.activate_existing
    if exe is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        output = RELEASES / stamp
        work = ROOT / ".tmp" / ("assoc_" + stamp)
        work.mkdir(parents=True)
        env = build_environment()
        env.update(PYINSTALLER_CONFIG_DIR=str(work / "pyi"), TMP=str(work), TEMP=str(work),
                   PYTHONDONTWRITEBYTECODE="1")
        # Exercise the same XLSX writer as Save Project. These portable cases
        # cover the fixed layout, cross-source pairing and wide-table order.
        contract = "tests/test_paper_sheet_format.py::"
        subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "--basetemp", str(work / "pytest"),
                        contract + "test_mixed_sources_match_conditions_not_positions",
                        contract + "test_wide_table_expands_each_group_before_the_next_group",
                        contract + "test_numeric_conditions_and_literal_sample_codes"],
                       cwd=ROOT, env=env, check=True)
        staging = work / "candidate"
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "build_exe.py"), "--windowed", "--personal",
                        "--distpath", str(staging), "--workpath", str(work / "appwork")],
                       cwd=ROOT, env=env, check=True)
        built_exe = staging / NAME / (NAME + ".exe")
        print(prepare_existing(built_exe, project, work, destination=output), flush=True)
        exe = output / NAME / built_exe.name
    if not args.prepare_only:
        print(json.dumps(activate_existing(exe, project), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
