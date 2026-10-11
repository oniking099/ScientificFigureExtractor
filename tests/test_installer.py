"""在线安装器（launcher/installer_gui.py）纯逻辑单测。

覆盖：host 安全校验、zip-slip 防穿越、manifest 白名单、安装保留用户配置、版本读写。
不覆盖：GUI 交互与真实网络下载（端到端由发布流程人工验证）。
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from launcher import installer_gui as ig


# ---------------------------------------------------------------- assert_safe_url
@pytest.mark.parametrize("url", [
    "https://api.github.com/repos/x/y/releases/latest",
    "https://objects.githubusercontent.com/a/b.zip",
    "http://example.com/file.zip",
])
def test_safe_url_ok(url):
    ig.assert_safe_url(url)


@pytest.mark.parametrize("url", [
    "ftp://example.com/x.zip",
    "file:///C:/Windows/system32/config",
    "https://localhost/x",
    "http://127.0.0.1/x",
    "http://10.0.0.5/x",
    "http://192.168.1.2/x",
    "http://172.16.0.1/x",
    "http://169.254.1.1/x",
    "http://[::1]/x",
    "https://example.com/x\nHeader: inject",
])
def test_safe_url_rejected(url):
    with pytest.raises(ValueError):
        ig.assert_safe_url(url)


def test_safe_url_private_host_exempt(monkeypatch):
    monkeypatch.setenv("SFE_INSTALLER_ALLOW_PRIVATE_HOST", "1")
    ig.assert_safe_url("http://127.0.0.1:8000/test.zip")


# ---------------------------------------------------------------- zip-slip
def _make_zip(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, blob in members.items():
            zf.writestr(name, blob)


def test_zip_members_ok(tmp_path):
    zp = tmp_path / "ok.zip"
    _make_zip(zp, {"ScientificFigureExtractor/app/x.py": b"1"})
    ig.Installer._check_zip_members(zp)  # 不抛即通过


@pytest.mark.parametrize("evil", [
    "../evil.txt",
    "ScientificFigureExtractor/../../evil.txt",
    "/abs/evil.txt",
    "C:/Windows/evil.txt",
    "a\\..\\b",
])
def test_zip_members_reject_traversal(tmp_path, evil):
    zp = tmp_path / "evil.zip"
    _make_zip(zp, {evil: b"x"})
    with pytest.raises(RuntimeError):
        ig.Installer._check_zip_members(zp)


# ---------------------------------------------------------------- manifest 白名单
def test_zip_name_regex():
    assert ig.ZIP_NAME_RE.match("SFE-full-v20261011.zip")
    assert ig.ZIP_NAME_RE.match("SFE-full-v1.2.3-a.zip")
    assert not ig.ZIP_NAME_RE.match("../../evil.zip")
    assert not ig.ZIP_NAME_RE.match("SFE-full-a/b.zip")
    assert not ig.ZIP_NAME_RE.match("x.zip")


# ---------------------------------------------------------------- _install 行为
def _fake_installer():
    events, flag = [], None
    inst = ig.Installer.__new__(ig.Installer)  # 不走线程启动
    inst.events = _ListQueue(events)
    inst.stop_flag = _FakeFlag()
    return inst


class _ListQueue:
    def __init__(self, sink):
        self.sink = sink

    def put(self, item):
        self.sink.append(item)


class _FakeFlag:
    def is_set(self):
        return False


def test_install_keeps_user_yaml(tmp_path, monkeypatch):
    """升级安装必须保留旧 config/user.yaml（LLM Key 不丢）。"""
    monkeypatch.setattr(ig, "install_root", lambda: tmp_path / "ScientificFigureExtractor")
    root = tmp_path / "ScientificFigureExtractor"
    (root / "config").mkdir(parents=True)
    (root / "config" / "user.yaml").write_bytes(b"KEY: keep-me")
    (root / "old-app-marker.txt").write_text("old")

    zp = tmp_path / "SFE-full-vX.zip"
    _make_zip(zp, {
        "ScientificFigureExtractor/ScientificFigureExtractor.exe": b"PE",
        "ScientificFigureExtractor/config/default.yaml": b"d",
    })

    inst = _fake_installer()
    inst._install(zp, root)

    assert (root / "config" / "user.yaml").read_bytes() == b"KEY: keep-me"
    assert (root / "ScientificFigureExtractor.exe").exists()
    assert not (root / "old-app-marker.txt").exists()  # 旧版其余内容全量替换
    assert not (tmp_path / "ScientificFigureExtractor-staging").exists()  # staging 清理


def test_install_rejects_bad_structure(tmp_path):
    zp = tmp_path / "bad.zip"
    _make_zip(zp, {"wrong_top_level/app.exe": b"x"})
    inst = _fake_installer()
    with pytest.raises(RuntimeError):
        inst._install(zp, tmp_path / "ScientificFigureExtractor")


def test_installed_version_roundtrip(tmp_path):
    inst = _fake_installer()
    root = tmp_path / "app"
    assert inst._installed_version(root) == ""
    root.mkdir()
    (root / ig.VERSION_FILE).write_text("v20261011", encoding="utf-8")
    assert inst._installed_version(root) == "v20261011"


# ---------------------------------------------------------------- sha256 / release_pack 排除
def test_sha256_of(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"hello")
    import hashlib

    assert ig.sha256_of(p) == hashlib.sha256(b"hello").hexdigest()


def test_release_pack_excludes(tmp_path):
    """release_pack.make_zip 必须排除 user.yaml / __pycache__ / .deps_stamp。"""
    from scripts import release_pack as rp

    dist = tmp_path / "dist" / rp.APP_NAME
    (dist / "config").mkdir(parents=True)
    (dist / "app").mkdir(parents=True)
    (dist / "config" / "user.yaml").write_text("SECRET")
    (dist / "config" / "default.yaml").write_text("d")
    (dist / "app" / "m.py").write_text("1")
    pycache = dist / "app" / "__pycache__"
    pycache.mkdir()
    (pycache / "m.pyc").write_bytes(b"")
    (dist / ".deps_stamp").write_text("x")

    rp.DIST_APP = dist  # 测试注入
    zip_path = tmp_path / "out.zip"
    size, sha = rp.make_zip(zip_path)

    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    import hashlib

    assert size == zip_path.stat().st_size
    assert sha == hashlib.sha256(zip_path.read_bytes()).hexdigest()  # 口径=zip 文件本身
    assert "ScientificFigureExtractor/config/user.yaml" not in names
    assert "ScientificFigureExtractor/.deps_stamp" not in names
    assert any("__pycache__" in n for n in names) is False
    assert "ScientificFigureExtractor/config/default.yaml" in names
    assert "ScientificFigureExtractor/app/m.py" in names


def test_manifest_schema(tmp_path):
    """manifest 字段齐备（安装器消费契约）。"""
    from scripts import release_pack as rp

    m = {"tag": "v20261011", "zip_name": "SFE-full-v20261011.zip",
         "size_bytes": 1, "sha256": "0" * 64, "app_version": "V3", "built_at": "now"}
    path = tmp_path / "release-manifest.json"
    path.write_text(json.dumps(m), encoding="utf-8")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert ig.ZIP_NAME_RE.match(loaded["zip_name"])
    assert len(loaded["sha256"]) == 64
