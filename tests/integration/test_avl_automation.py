"""【V4 批次0】AVL 自动化验证层集成测试（进程内 offscreen 冒烟）。

覆盖：
- QLocalServer 通信：state/call/screenshot 命令经 QLocalSocket 往返（防拆包协议）
- 判型人工兜底 automation 自动应答（§5.7：不弹窗、读 config、event 置位）
- box_select 忠实信号链 → 后台分析 → wait_analysis → stage==axis 全链
- stage_splitter §六 布局断言（最小宽 + 不可折叠）

客户端实现注记：Windows 命名管道由 Qt 以 overlapped 模式创建——纯 Python
文件句柄 write 会在服务端 accept 前死锁、read 报 EINVAL；必须用 QLocalSocket，
且等待期间主线程持续 processEvents（同进程场景信号只在泵时派发）。
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SERVER_NAME = "sfe_avl"
STATE = "LocalSocketState"          # PySide6 枚举名（非 SocketState）


def avl_send(payload: dict, timeout_s: float = 15.0) -> dict:
    """一条命令一条连接；回包以 b"\\n" 定界（大回包不受 4096 块截断影响）。"""
    from PySide6.QtNetwork import QLocalSocket
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    t0 = time.monotonic()
    while sock.state() != getattr(QLocalSocket, STATE).ConnectedState:
        app.processEvents()
        if time.monotonic() - t0 > 5:
            raise TimeoutError("AVL 连接超时")
        time.sleep(0.01)
    sock.write(json.dumps(payload).encode("utf-8"))
    sock.flush()
    buf = b""
    while time.monotonic() - t0 < timeout_s:
        app.processEvents()
        if sock.bytesAvailable():
            buf += bytes(sock.readAll())
        if buf.endswith(b"\n"):
            break
        time.sleep(0.01)
    sock.disconnectFromServer()
    sock.deleteLater()
    if not buf:
        raise TimeoutError(f"AVL 无响应：{payload.get('op')}")
    return json.loads(buf.decode("utf-8"))


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def make_window(qapp, **kwargs):
    from app.core.context import AppContext
    from app.gui.workbench_window import WorkbenchWindow

    ctx = AppContext.build(log_to_console=False)
    return WorkbenchWindow(ctx, **kwargs)


@pytest.fixture
def avl_window(qapp):
    from app.gui.automation import AutomationServer

    window = make_window(qapp)
    window.show()                     # state 判定依赖 stack.isVisible()
    server = AutomationServer(window)
    yield window
    server.shutdown()
    window.close()


# ------------------------------------------------------------------ 通信冒烟

def test_avl_state_call_screenshot(avl_window, tmp_path):
    state = avl_send({"op": "state"})
    assert state["stage"] == "document"          # 无目标 → stack 隐藏 → document
    assert state["document"]["page_count"] == 0
    assert state["pending_dialog"] == []

    # call 兜底命令（替代 §5.8 exec）：点路径 + 方法调用
    got = avl_send({"op": "call", "target": "w",
                    "action": "windowTitle"})
    assert got["ok"] is True and "工作台" in got["result"]

    # 非法路径拒绝（只暴露 w. 开头）
    bad = avl_send({"op": "call", "target": "open",
                    "action": "__set__", "args": [0]})
    assert "error" in bad

    shot = tmp_path / "avl_smoke.png"
    got = avl_send({"op": "screenshot", "path": str(shot)})
    assert got["ok"] is True and shot.exists() and shot.stat().st_size > 0

    unknown = avl_send({"op": "no_such_op"})
    assert "error" in unknown


def test_avl_half_packet_does_not_crash(avl_window):
    """防拆包：半包 JSON 不炸、不回应；随后完整包正常。"""
    from PySide6.QtNetwork import QLocalSocket
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    t0 = time.monotonic()
    while sock.state() != getattr(QLocalSocket, STATE).ConnectedState:
        app.processEvents()
        time.sleep(0.01)
    sock.write(b'{"op": "sta')          # 半包
    sock.flush()
    for _ in range(30):
        app.processEvents()
        time.sleep(0.01)
    sock.disconnectFromServer()
    sock.deleteLater()
    state = avl_send({"op": "state"})     # 服务器仍活着
    assert state["stage"] == "document"


# ------------------------------------------------------------------ 自动应答（§5.7）

def test_classify_fallback_auto_answer(qapp):
    window = make_window(qapp, automation=True)
    holder = {"event": threading.Event(), "kind": None}
    from app.workbench.models import ExtractionTarget

    target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 100, 100), kind="chart")
    window._on_classify_fallback(target, holder, {})
    assert holder["kind"] == "chart"                    # config 默认值
    assert holder["event"].is_set()                     # worker 不再等 30s


# ------------------------------------------------------------------ box_select 全链

def test_avl_box_select_to_axis_stage(avl_window, monkeypatch):
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points

    window = avl_window
    window._engine = FakeEngine(panels=[make_panel_with_points()])
    window.doc_page._engine = window._engine

    def fake_worker(target, manual):
        from app.workbench.v4_pipeline import post_process_target

        window._engine.analyze_target(target)
        post_process_target(target, engine=window._engine)   # 忠实：含后处理
        window._v4_analysis_ready.emit(target, manual, "ok")

    monkeypatch.setattr(window, "_v4_analysis_worker", fake_worker)

    got = avl_send({"op": "box_select", "x1": 100, "y1": 100,
                    "x2": 300, "y2": 260})
    assert got["ok"] is True and got.get("target_id")

    state = avl_send({"op": "wait_analysis", "timeout": 15})
    assert not state.get("timeout"), f"等待超时：{state}"
    assert state["stage"] == "axis", f"应到定标页，实际={state['stage']}"
    assert state["panel_count"] == 1

    panels = avl_send({"op": "get_panels"})["panels"]
    assert panels and panels[0]["points"] == 3   # 污染点(x=30)已被隔离剔除

    points = avl_send({"op": "get_points", "panel": 0})["points"]
    assert len(points) == 3
    assert all(p["x_value"] is not None for p in points)
    assert any(p.get("source") == "auto" or p.get("pixel_x") == 300
               for p in points)                   # 296 已吸附到 300

    warnings = avl_send({"op": "get_warnings"})["warnings"]
    assert any(w["code"] == "POINT_REMOVED_OUTSIDE" for w in warnings)


def test_avl_real_mouse_drag_point(avl_window, monkeypatch):
    """AVL mouse_drag 真事件命令：确认定标后在取点页真鼠标拖动点圈。"""
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points

    window = avl_window
    window._engine = FakeEngine(panels=[make_panel_with_points()])
    window.doc_page._engine = window._engine

    def fake_worker(target, manual):
        from app.workbench.v4_pipeline import post_process_target

        window._engine.analyze_target(target)
        post_process_target(target, engine=window._engine)
        window._v4_analysis_ready.emit(target, manual, "ok")

    monkeypatch.setattr(window, "_v4_analysis_worker", fake_worker)
    avl_send({"op": "box_select", "x1": 100, "y1": 100, "x2": 300, "y2": 260})
    avl_send({"op": "wait_analysis", "timeout": 15})
    state = avl_send({"op": "confirm_axis"})
    assert state["stage"] == "points"

    pts = avl_send({"op": "get_points", "panel": 0})["points"]
    assert pts
    p0 = pts[0]
    got = avl_send({"op": "mouse_drag",
                    "view": "w.points_page.image_view",
                    "x1": p0["pixel_x"], "y1": p0["pixel_y"],
                    "x2": p0["pixel_x"] + 20, "y2": p0["pixel_y"]})
    assert got.get("ok") is True
    pts2 = avl_send({"op": "get_points", "panel": 0})["points"]
    assert abs(pts2[0]["pixel_x"] - (p0["pixel_x"] + 20)) < 3, \
        f"真鼠标拖点未生效：{p0['pixel_x']} → {pts2[0]['pixel_x']}"


# ------------------------------------------------------------------ §六 布局断言

def test_stage_splitter_section6(qapp):
    window = make_window(qapp)
    sp = window.stage_splitter
    assert window.doc_page.minimumWidth() >= 180     # 文献纯预览下限
    assert window.stack.minimumWidth() >= 520        # 工作区下限（图+表格）
    assert sp.isCollapsible(0) is False
    assert sp.isCollapsible(1) is False
    # 【批次1b/c】工作图优先：目标列表最窄 + 文献预览宽 + 工作区大头
    assert window.target_list.maximumWidth() <= 200  # 定标/取点时仅切换用
    sizes = sp.sizes()
    if sizes and all(sizes):
        assert sizes[1] > sizes[0] * 2, \
            f"工作区应显著宽于文献栏：{sizes}"
    # 【批次1c】文献缩略图栏只在原文阶段显示（offscreen 未 show 时
    # isVisible 恒 False，用显式隐藏态 isHidden 判定）
    window._switch_stage("axis")
    assert window.doc_page.thumbnails.isHidden(), \
        "定标/取点阶段文献缩略栏应隐藏"
    window._switch_stage("document")
    assert not window.doc_page.thumbnails.isHidden(), \
        "原文阶段缩略栏应显示"


def test_refs_collapse_expand_states(qapp):
    """【批次1d 用户拍板③】定标/取点环节参考栏（目标+文献）默认收起可展开：
    原文阶段强制全显+开关禁用；axis↔points 互切保持用户选择。"""
    window = make_window(qapp)
    window.show()
    window._switch_stage("document")
    assert not window.btn_toggle_refs.isEnabled(), "原文阶段开关应禁用"
    assert not window.doc_page.isHidden()
    # 进定标页：默认收起
    window._switch_stage("axis")
    assert window._left_panel.isHidden() and window.doc_page.isHidden(), \
        "定标页参考栏应默认收起"
    # 一键展开：两栏回来 + 比例正常
    window.btn_toggle_refs.setChecked(True)
    assert not window._left_panel.isHidden()
    assert not window.doc_page.isHidden()
    sizes = window.stage_splitter.sizes()
    assert sizes[1] > sizes[0] * 2, f"展开后比例异常：{sizes}"
    # axis↔points 互切保持展开
    window._switch_stage("points")
    assert not window.doc_page.isHidden(), "互切不应改变展开状态"
    # 收起后互切保持收起
    window.btn_toggle_refs.setChecked(False)
    window._switch_stage("axis")
    assert window.doc_page.isHidden(), "互切不应改变收起状态"
    # 回原文：强制全显
    window._switch_stage("document")
    assert not window.doc_page.isHidden() and not window._left_panel.isHidden()
