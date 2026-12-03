"""Verify the delivered EXE and embedded application without changing Windows defaults."""
import json
import marshal
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

from PyInstaller.archive.readers import CArchiveReader
from build_offline import ROOT, OUT, canonical_code, digest

sys.path.insert(0,str(ROOT))
from launcher.offline_installer import install_payload


def verify(setup, original, work):
    archive = CArchiveReader(str(setup))
    pyz = archive.open_embedded_archive('PYZ.pyz')
    for file, code in [('offline_installer.py', marshal.loads(archive.extract('offline_installer'))),
                       ('register_sfeproj.py', pyz.extract('launcher.register_sfeproj'))]:
        src = ROOT/'launcher'/file
        assert canonical_code(code) == canonical_code(compile(src.read_bytes(), str(src), 'exec', dont_inherit=True))
    assert not any('installer_secret' in key for key in pyz.toc)
    assert any(key.endswith('init.tcl') for key in archive.toc) and any(key.endswith('tk.tcl') for key in archive.toc)
    for file in ('payload.json','payload.zip'):
        (work/file).write_bytes(archive.extract(file))
    exe = install_payload(work/'payload.zip',work/'payload.json',work/'自选 安装位置')
    info = json.loads((exe.parent/'build-info.json').read_text('utf8'))
    assert digest(exe) == info['exe_sha256']
    proof = verify_application(exe, original, work)
    if not proof["offline_ocr"]:
        raise ValueError("安装包离线 OCR 核验需要含可识别 PDF 原文的工程")
    return {'setup_sha256':digest(setup),'bytes':setup.stat().st_size,'build_id':info['build_id'], **proof}


def verify_application(exe, original, work):
    """Open a copy via the actual EXE argument, then exercise its offline OCR."""
    profile = work/'全新用户'
    profile.mkdir()
    env = {**os.environ, 'QT_QPA_PLATFORM':'offscreen', 'USERPROFILE':str(profile),
           'PATH':str(Path(os.environ['SystemRoot'])/'System32')+os.pathsep+os.environ['SystemRoot'],
           'HTTP_PROXY':'http://127.0.0.1:9','HTTPS_PROXY':'http://127.0.0.1:9',
           'LOCALAPPDATA':str(profile/'Local'), 'APPDATA':str(profile/'Roaming')}
    for key in ('PYTHONPATH','PYTHONHOME','VIRTUAL_ENV'):
        env.pop(key,None)
    for key in ('APPDATA','LOCALAPPDATA'):
        Path(env[key]).mkdir()
    folder = work/'接收 工程'
    folder.mkdir()
    project = folder/original.name
    shutil.copyfile(original,project)
    if zipfile.is_zipfile(project):
        with zipfile.ZipFile(project) as saved:
            manifest = json.loads(saved.read("manifest.json"))
    else:
        manifest = json.loads(project.read_text("utf-8"))
    target_count = len(manifest["targets"])
    log = exe.parent/'logs/sfe.log'
    def launch(args):
        return subprocess.Popen([str(exe),*map(str,args)],env=env,cwd=folder,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    # Exercise normal project argv -> main window -> load_project_file in the shipped binary.
    proc=launch([project])
    try:
        deadline=time.monotonic()+100
        done=f'工程恢复完成 path={project} targets={target_count}'
        while time.monotonic()<deadline:
            contents=log.read_text('utf8',errors='replace') if log.is_file() else ''
            if done in contents:
                break
            if proc.poll() is not None or f'工程恢复失败 path={project}' in contents:
                raise RuntimeError(f'安装版恢复失败，检查 {log}')
            time.sleep(.5)
        else:
            raise TimeoutError(f'工程恢复超时，检查 {log}')
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=20)
    # Use the actual original from the project only after argv recovery has finished.
    pdf = work/'原文.pdf'
    if zipfile.is_zipfile(project):
        with zipfile.ZipFile(project) as z:
            for name in ('rendered.pdf', 'source.pdf'):
                if name in z.namelist():
                    pdf.write_bytes(z.read(name))
                    break
    if not pdf.is_file():
        pdf = Path(manifest.get("document_path") or "")
    args = ['--check-env']
    if pdf.is_file() and pdf.suffix.lower() == '.pdf':
        args.extend(['--document', pdf])
    log_offset = log.stat().st_size
    with launch(args) as check:
        try:
            if check.wait(timeout=180):
                raise RuntimeError(f'安装版 OCR 自检失败，检查 {log}')
        except subprocess.TimeoutExpired:
            check.kill()
            raise
    with log.open('rb') as stream:
        stream.seek(log_offset if log.stat().st_size >= log_offset else 0)
        contents = stream.read().decode('utf8', errors='replace')
    ocr_line = ''
    if len(args) > 1:
        ocr_line=next(line for line in contents.splitlines() if 'OCR 自检 engine=paddleocr items=' in line)
    assert digest(project)==digest(original)
    return {'project_sha256':digest(project),'exe_sha256':digest(exe),'real_exe_path':str(exe),
            'normal_project_restore':done,'offline_ocr':ocr_line,'actual_log':str(log),
            'check_env_exit_code':check.returncode,
            'desktop_double_click':'待用户确认'}


if __name__=='__main__':
    setup=OUT/'SFE-V4-离线安装.exe'
    original=next((ROOT/'测试产物/人工验收/20261031_09_V4离线安装与跨机恢复/工程8跨机样本').glob('*.sfeproj'))
    work=Path(tempfile.mkdtemp(dir=ROOT/'.tmp',prefix='AZ_成品核验_'))
    print('核验目录',work,flush=True)
    report=verify(setup,original,work)
    receipt=ROOT/'测试产物/开发回归/20261031_AZ/离线安装成品核验.json'
    receipt.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(receipt)
