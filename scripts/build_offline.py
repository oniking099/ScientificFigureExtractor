"""Build the shareable Windows installer entirely from local, verified inputs."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import marshal
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import zipfile

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from build_exe import ROOT, NAME, build_environment

OUT = ROOT / 'dist' / 'AZ'
WORK = ROOT / '.tmp' / 'AZ构建'
MODELS = {'det':'det/en/en_PP-OCRv3_det_infer', 'rec':'rec/en/en_PP-OCRv4_rec_infer',
          'cls':'cls/ch_ppocr_mobile_v2.0_cls_infer'}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def canonical_code(code):
    """PyInstaller removes local filenames; compare actual compiled instructions."""
    consts = tuple(canonical_code(c) if isinstance(c, types.CodeType) else c for c in code.co_consts)
    return code.replace(co_filename='', co_consts=consts)


def verify_sources(executable):
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(executable))
    pyz = archive.open_embedded_archive('PYZ.pyz')
    sources = {'app.main': marshal.loads(archive.extract('main'))}
    for name in pyz.toc:
        if name == 'app' or name.startswith('app.'):
            sources[name] = pyz.extract(name)
    if not {'app.gui.workbench_window', 'app.gui.workbench_view',
            'app.workbench.project_store', 'app.ocr.ocr_engine'} <= sources.keys():
        raise ValueError('主程序缺少工作台、工程存储或 OCR 模块')
    hashes = {}
    for name, code in sources.items():
        path = ROOT.joinpath(*name.split('.'))
        path = path / '__init__.py' if path.is_dir() else path.with_suffix('.py')
        if not path.is_file() and code is None:  # implicit namespace
            continue
        raw = path.read_bytes()
        if canonical_code(compile(raw, str(path), 'exec', dont_inherit=True)) != canonical_code(code):
            raise ValueError(f'EXE 与当前源码不同，请重建：{name}')
        hashes[path.relative_to(ROOT).as_posix()] = hashlib.sha256(raw).hexdigest()
    return hashes


def build_info(executable, source_hashes, model_parameters):
    """Describe the actual program and models. The frozen OCR engine uses this manifest."""
    from app import APP_BUILD_DATE, APP_VERSION
    exe_hash = digest(executable)
    return dict(build_id=f"{APP_VERSION}-{APP_BUILD_DATE.replace('-', '')}-{exe_hash[:12]}",
                exe_sha256=exe_hash, app_sources=source_hashes,
                versions={p:metadata.version(p) for p in ('PyInstaller','PySide6','paddlepaddle','paddleocr')},
                models={role:{'name':model,'sha256':digest(model_parameters[role])}
                        for role,model in MODELS.items()})


def distributable_files(app):
    files = {}
    for file in app.rglob('*'):
        relative = file.relative_to(app)
        if ('__pycache__' in relative.parts or relative.parts[:2] == ('_internal', '.tmp')
                or not file.is_file()):
            continue
        files[relative.as_posix()] = file
    return files


def prepare_distributable(app, model_cache, evidence_parent):
    """Finish the private onedir, then measure the very bytes that will be archived."""
    from PyInstaller.utils.win32.winmanifest import read_manifest_from_executable
    from xml.etree import ElementTree
    from launcher.release_evidence import REPORT, STAMP, verify_stamp
    from release_pixel_check import run_pixel_checks

    executable = app / (NAME + '.exe')
    manifest_xml = ElementTree.fromstring(read_manifest_from_executable(str(executable)))
    if manifest_xml.findtext('.//{*}activeCodePage') != 'UTF-8':
        raise ValueError('主程序缺少 UTF-8 路径支持，请重新构建后再打包。')
    source_hashes = verify_sources(executable)
    files = distributable_files(app)
    if '_internal/icuuc.dll' in {name.lower() for name in files}:
        raise ValueError('程序目录带有覆盖 Windows ICU API 的第三方 DLL，请用 build_exe.py 的系统 DLL 优先环境重建。')
    if not {'config/default.yaml', 'config/metrics_vocab.txt'} <= files.keys():
        raise ValueError('主程序目录不完整，缺少初始配置')
    for name in files:
        parts = name.lower().split('/')
        if (any(w in parts for w in ('logs','tasks','.project_resources','user.yaml','release_token.txt'))
                or '_installer_secret' in name or name.endswith('.sfeproj')):
            raise ValueError(f'程序目录含有运行或私人文件，请使用新构建目录：{name}')
    for name, source in offline_runtime_files(app, model_cache).items():
        target = app / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source != target:
            shutil.copy2(source, target)
    info = build_info(executable, source_hashes,
                      {role: app / f'ocr-models/{role}/inference.pdiparams' for role in MODELS})
    (app / 'build-info.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf8')

    def members():
        return {name: digest(file) for name, file in distributable_files(app).items()
                if name not in (STAMP, REPORT)}

    expected = members()
    gate = run_pixel_checks(executable, evidence_parent)
    if members() != expected or verify_stamp(executable) != gate['stamp']:
        raise ValueError('回归核验期间候选程序、运行库或模型发生变化。')
    expected.update({name: digest(app / name) for name in (REPORT, STAMP)})
    return gate, expected


def check_archive(archive_path, expected, gate, prefix=''):
    """Compare every archive member against the measured private onedir."""
    from launcher.release_evidence import REPORT, STAMP, validate_portable

    with zipfile.ZipFile(archive_path) as archive:
        entries = [entry for entry in archive.infolist() if not entry.is_dir()]
        if (len(entries) != len(archive.infolist()) or len(entries) != len(expected)
                or {e.filename for e in entries} != {prefix + name for name in expected}):
            raise ValueError('发布包的成员清单与经过回归核验的候选目录不同。')
        for entry in entries:
            with archive.open(entry) as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != expected[entry.filename[len(prefix):]]:
                    raise ValueError(f'发布包文件与回归核验成品不同：{entry.filename}')
        stamp = json.loads(archive.read(prefix + STAMP))
        validate_portable(stamp, archive.read(prefix + REPORT), expected[NAME + '.exe'])
        if stamp != gate['stamp']:
            raise ValueError('包内回归报告与本次构建回执不同。')
        return sum(entry.file_size for entry in entries)


def prepare_payload(app, model_cache, uninstaller, work):
    from app import APP_VERSION

    staged = work / 'payload' / NAME
    shutil.copytree(app, staged)
    shutil.copy2(uninstaller, staged / 'SFE-V4-uninstall.exe')
    gate, expected = prepare_distributable(staged, model_cache, work)
    archive = work / 'payload.zip'
    with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as output:
        for name in sorted(expected):
            output.write(staged / name, name)
    unpacked = check_archive(archive, expected, gate)
    info = json.loads((staged / 'build-info.json').read_text('utf8'))
    manifest = work / 'payload.json'
    manifest.write_text(json.dumps(dict(build_id=info['build_id'], version=APP_VERSION, sha256=digest(archive),
                                        size_bytes=archive.stat().st_size, unpacked_bytes=unpacked,
                                        pixel_regression=gate['stamp']), indent=2), encoding='utf8')
    return archive, manifest, staged / (NAME + '.exe'), gate


def _reuse_installer_app(setup, work):
    """Recover the previous installer input when no standalone build cache remains."""
    from PyInstaller.archive.readers import CArchiveReader
    from launcher.offline_installer import _extract

    archive = CArchiveReader(str(setup))
    manifest = json.loads(archive.extract('payload.json'))
    payload = work / 'prior-payload.zip'
    payload.write_bytes(archive.extract('payload.zip'))
    if digest(payload) != manifest['sha256'] or payload.stat().st_size != manifest['size_bytes']:
        raise ValueError('已交付安装器的清单或程序包不同，无法复用。')
    app = work / 'reused' / NAME
    app.mkdir(parents=True)
    with zipfile.ZipFile(payload) as files:
        _extract(files, app, manifest['unpacked_bytes'], lambda _: None)
    # The installation inventory was just created by _extract in this private build directory.
    (app / '.sfe-installed-files.json').unlink()
    return app


def offline_runtime_files(app, model_cache):
    """Resources added to both a flat test release and an offline installer."""
    files = {}
    for role, model in MODELS.items():
        for suffix in ('pdmodel','pdiparams','pdiparams.info'):
            file = model_cache / model / ('inference.'+suffix)
            if not file.is_file():
                raise FileNotFoundError(file)
            files[f'ocr-models/{role}/{file.name}'] = file
    # PySide and shiboken ship these redistributables in private directories.
    # Paddle, PyMuPDF and pyclipper also import them outside those directories.
    internal = app / '_internal'
    for filename in ('MSVCP140.dll','MSVCP140_1.dll','MSVCP140_2.dll','VCOMP140.DLL'):
        if (internal / filename).is_file():
            continue
        match = next((p for p in internal.rglob(filename) if p.is_file()), None)
        if not match:
            raise FileNotFoundError(f'离线 CPU 运行依赖缺失：{filename}')
        files['_internal/'+filename] = match
    for distribution in ('paddlepaddle','paddleocr'):
        dist = metadata.distribution(distribution)
        license_path = next(p for p in dist.files if p.name == 'LICENSE' and '.dist-info' in str(p))
        files[f'licenses/{distribution}-LICENSE.txt'] = Path(dist.locate_file(license_path))
    return files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--reuse-app',action='store_true',help='复用并校验独立目录中已构建的主程序')
    parser.add_argument('--reuse-app-path', type=Path, help='复用指定已构建的主程序目录')
    parser.add_argument('--output', type=Path, help='独立输出目录')
    parser.add_argument('--model-cache',type=Path,default=Path.home()/'.paddleocr'/'whl')
    args=parser.parse_args()
    out = args.output.resolve() if args.output else OUT
    if not out.is_relative_to(ROOT):
        parser.error('输出目录必须在项目目录内')
    sys.path.insert(0,str(ROOT))
    WORK.mkdir(exist_ok=True,parents=True)
    work = Path(tempfile.mkdtemp(prefix='run-', dir=WORK))
    env=build_environment()
    env['PYINSTALLER_CONFIG_DIR']=str(work/'pyi')
    app=args.reuse_app_path.resolve() if args.reuse_app_path else out/'app'/NAME
    name='SFE-V4-离线安装'
    if args.reuse_app and not args.reuse_app_path and not app.is_dir():
        app = _reuse_installer_app(out / (name + '.exe'), work)
    if not args.reuse_app and not args.reuse_app_path:
        app = work / 'app-dist' / NAME
        subprocess.run([sys.executable, str(ROOT/'scripts/build_exe.py'), '--windowed',
                        '--distpath', str(app.parent), '--workpath', str(work/'app')], check=True,env=env)
    uninstaller_dir = work / 'uninstaller-dist'
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--windowed', '--onefile', '--noconfirm',
                    '--name', 'SFE-V4-uninstall', '--distpath', str(uninstaller_dir),
                    '--workpath', str(work/'uninstaller'), '--specpath', str(work/'uninstaller'),
                    '--paths', str(ROOT), '--noupx', str(ROOT/'launcher/uninstall_v4.py')],
                   cwd=ROOT, check=True, env=env)
    archive, manifest, executable, gate = prepare_payload(app, args.model_cache,
                                                          uninstaller_dir/'SFE-V4-uninstall.exe', work)
    manifest_bytes = manifest.read_bytes()
    payload_sha = json.loads(manifest_bytes)['sha256']
    subprocess.run([sys.executable,'-m','PyInstaller','--windowed','--onefile','--noconfirm',
                    '--name',name,'--distpath',str(work/'setup'),'--workpath',str(work/'installer'),
                    '--specpath',str(work/'installer'),'--paths',str(ROOT),'--noupx',
                    '--exclude-module','launcher._installer_secret','--exclude-module','launcher.installer_gui',
                    '--add-data',str(archive)+os.pathsep+'.','--add-data',str(manifest)+os.pathsep+'.',
                    str(ROOT/'launcher/offline_installer.py')],cwd=ROOT,check=True,env=env)
    from PyInstaller.archive.readers import CArchiveReader
    from launcher.register_sfeproj import _registration_lock
    from release_pixel_check import validate_pixel_checks
    setup = work / 'setup' / (name + '.exe')
    embedded = CArchiveReader(str(setup))
    if (embedded.extract('payload.json') != manifest_bytes
            or hashlib.sha256(embedded.extract('payload.zip')).hexdigest() != payload_sha):
        raise ValueError('最终离线安装器中的清单或程序包与回归核验成品不同。')
    with _registration_lock():
        validate_pixel_checks(executable, work, gate)
        out.mkdir(parents=True, exist_ok=True)
        delivered = setup.replace(out / setup.name)
    print(f'{delivered}  SHA256 {digest(delivered)}')


if __name__=='__main__':
    main()
