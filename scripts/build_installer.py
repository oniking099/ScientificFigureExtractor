"""打包图形在线安装器 SFE安装器.exe（windowed onefile，无控制台）。

用法：python scripts/build_installer.py
前置：config/release_token.txt 存在（一行 GitHub 细粒度 PAT，仅本仓库 Contents 只读）。
产物：项目根目录 SFE安装器.exe（token 已内嵌，临时模块打包后自动删除）

PAT 创建指引（GitHub 网页 → Settings → Developer settings → Fine-grained tokens）：
  Repository access: 仅 oniking099/ScientificFigureExtractor
  Permissions: Contents → Read-only
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN_FILE = ROOT / "config" / "release_token.txt"
SECRET_MODULE = ROOT / "launcher" / "_installer_secret.py"


def read_token() -> str:
    if not TOKEN_FILE.exists():
        print(f"[缺前置] 未找到 {TOKEN_FILE}")
        print("请创建 GitHub 细粒度 PAT（仅本仓库 Contents 只读）后，把 token 粘贴进该文件（单行）。")
        return ""
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        print(f"[缺前置] {TOKEN_FILE} 内容为空")
        return ""
    return token


def main() -> int:
    token = read_token()
    if not token:
        return 1

    # 临时密钥模块：PyInstaller 静态分析期 import 进 exe，打包后立即删除（.gitignore 已排除）
    SECRET_MODULE.write_text(
        '"""构建时自动生成，勿提交。"""\n\nGITHUB_TOKEN = "' + token + '"\n',
        encoding="utf-8",
    )
    try:
        print(">> PyInstaller onefile windowed SFE安装器")
        result = subprocess.run(
            [sys.executable, "-m", "PyInstaller",
             "--noconfirm", "--clean", "--onefile", "--windowed",
             "--name", "SFE安装器",
             "--distpath", str(ROOT),
             "--workpath", str(ROOT / "build" / "installer"),
             "--specpath", str(ROOT / "build" / "installer"),
             str(ROOT / "launcher" / "installer_gui.py")],
            cwd=str(ROOT),
        )
        if result.returncode != 0:
            return result.returncode
    finally:
        SECRET_MODULE.unlink(missing_ok=True)

    out = ROOT / "SFE安装器.exe"
    size_mb = out.stat().st_size / (1 << 20) if out.exists() else 0
    print(f"打包完成: {out}（{size_mb:.1f} MB，已内嵌发布凭证）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
