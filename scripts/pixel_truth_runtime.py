"""Start a headless regression worker using the unmodified onedir EXE and its own runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile

from build_offline import MODELS


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run_release(exe, model_cache, fixture, output, temp_root):
    # This driver is a separate short-lived process. Have multiprocessing use
    # the documented Windows frozen-child protocol, with no host venv in the
    # search path that the packaged interpreter receives.
    source_install = exe.parent
    source_runtime = source_install / "_internal"
    output.mkdir(parents=True, exist_ok=False)
    manifest = source_install / "build-info.json"
    exe_sha = digest(exe)
    info = json.loads(manifest.read_text("utf-8-sig")) if manifest.exists() else {}
    if info and info.get("exe_sha256") != exe_sha:
        raise ValueError("成品 EXE 与 build-info.json 的摘要不符")
    if not (source_runtime / "base_library.zip").is_file():
        raise ValueError("成品缺少对应的 _internal 运行库")
    temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pixel_truth_", dir=temp_root) as scratch:
        work = Path(scratch)
        runtime = source_runtime
        models = {}
        bundled = (source_install / "ocr-models").is_dir()
        for role, location in MODELS.items():
            original = (source_install / "ocr-models" / role) if bundled else model_cache / location
            destination = original
            if not (bundled and info):
                destination = work / "ocr-models" / role
                destination.mkdir(parents=True)
            hashes = {}
            for filename in ("inference.pdmodel", "inference.pdiparams", "inference.pdiparams.info"):
                if destination != original:
                    shutil.copyfile(original / filename, destination / filename)
                hashes[filename] = digest(destination / filename)
            if info and info["models"][role]["sha256"] != hashes["inference.pdiparams"]:
                raise ValueError("实际离线 OCR 模型与成品清单不符：" + role)
            models[role] = dict(source=str(original), hashes=hashes)
        build_id = info.get("build_id", "onedir-" + exe_sha[:12])
        (work / "build-info.json").write_text(json.dumps(info or dict(build_id=build_id, exe_sha256=exe_sha)),
                                              encoding="utf-8")
        identity = dict(build_id=build_id, exe_path=str(exe), exe_sha256=exe_sha, models=models,
                        runtime=str(source_runtime), manifest_source="bundled" if info else "isolated_model_descriptor")
        (output / "identity.json").write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
        # Never load an operator profile or globally installed Python package.
        # Ordinary build_exe onedirs may have the redistributables only in
        # bundled subdirectories. The normal installer stages these same DLLs.
        dll_dirs = []
        for dll in ("MSVCP140.dll", "MSVCP140_1.dll", "MSVCP140_2.dll", "VCOMP140.DLL"):
            if not (runtime / dll).is_file():
                path = next(source_runtime.rglob(dll), None)
                if path is None:
                    raise FileNotFoundError("成品缺少运行依赖：" + dll)
                dll_dirs.append(str(path.parent))
        cache = work / "profile"
        cache.mkdir()
        for key in ("HOME", "USERPROFILE", "TMP", "TEMP", "XDG_CACHE_HOME", "MPLCONFIGDIR", "PADDLE_HOME"):
            os.environ[key] = str(cache)
        os.environ.update(PYTHONDONTWRITEBYTECODE="1", PYINSTALLER_RESET_ENVIRONMENT="1", QT_QPA_PLATFORM="offscreen",
                          OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                          TQDM_DISABLE="1", NO_ALBUMENTATIONS_UPDATE="1")
        os.environ["PATH"] = os.pathsep.join([*dll_dirs, str(runtime), os.environ.get("SystemRoot", "") + r"\System32"])
        # Freeze-support is already used by the product for its packaged
        # extraction workers. Execute the observation script as that child,
        # never app code from the checkout or third-party code from the venv.
        sys.frozen = True
        sys.executable = sys._base_executable = str(exe)
        import multiprocessing
        import multiprocessing.popen_spawn_win32
        multiprocessing.set_executable(str(exe))
        # The measured process only receives a private input directory with
        # the paper and human actions, physically separate from the oracle.
        sample = work / "sample"
        sample.mkdir()
        for filename in ("source.pdf", "actions.json"):
            shutil.copyfile(fixture / filename, sample / filename)
            if digest(sample / filename) != digest(fixture / filename):
                raise ValueError("离线操作输入复制后内容不同：" + filename)
        args = dict(source=str(sample / "source.pdf"), actions=str(sample / "actions.json"),
                    output=str(output), packaged=True, model_install=None if bundled and info else str(work))
        script = Path(__file__).with_name("pixel_truth_replay.py").resolve()
        proc = multiprocessing.get_context("spawn").Process(
            target=runpy.run_path, args=(str(script), {"worker_args": args}, "__pixel_truth_worker__"))
        current_path = sys.path[:]
        try:
            sys.path[:] = [str(runtime / "base_library.zip"), str(runtime)]
            proc.start()
        finally:
            sys.path[:] = current_path
        proc.join(150)
        if proc.is_alive():
            proc.terminate()
            proc.join(10)
            raise TimeoutError("单个成品的离线重放超过 150 秒")
        if proc.exitcode != 0 or not (output / "replay.json").is_file():
            raise RuntimeError(f"成品子进程退出码 {proc.exitcode}。详见 {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("exe", "fixture", "output", "temp-root"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--model-cache", type=Path, default=Path.home() / ".paddleocr" / "whl")
    opts = parser.parse_args()
    run_release(opts.exe.resolve(strict=True), opts.model_cache.resolve(), opts.fixture.resolve(strict=True),
                opts.output.resolve(), opts.temp_root.resolve())
