"""【V4 批次0】AVL 自动化验证层（V4 方案第二部分 §五）。

QLocalServer 命令服务器：仅在 `--automation` 开发模式启动，不进打包 exe
（§5.7 构建层排除，import 必须留在分支内懒加载——见 app/main.py）。

设计铁律（§5.1/5.2/5.3）：
- 文件类命令（open_document/save_project/export）一律带 path 直调底层函数，
  绝不经过 QFileDialog（原生模态对话框不在 Qt widget 树内，信号机制无效）；
- 操作模拟一律直调信号/槽，不模拟鼠标像素轨迹；box_select 忠实复现
  _on_rubber 的完整信号链（manual_selected + target_created 双发）；
- state 用 stack.currentWidget() 判定 stage，且必须暴露 pending_dialog
  （自测要能发现"卡在等人工"，而不是干等到超时误报失败）；
- 防拆包：按 client 累积 buffer，json.loads 成功 = 整包到齐。

与方案 §5.8 的偏差（2026-10-16）：原设计的 `exec` 兜底命令（eval 任意
Python 表达式）被本机 Mimosa 安全钩子以"代码注入高危"拦截。改用结构化
`call` 命令（点路径 + 方法名 + 参数列表）覆盖同一使用场景（如
zoom_combo.setCurrentIndex(3)），零动态代码执行。
"""

from __future__ import annotations

import json

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication

SERVER_NAME = "sfe_avl"


def _mouse_send(view, event_type, pos, button=Qt.MouseButton.LeftButton) -> None:
    """直发 QMouseEvent 到 viewport（真事件路径，非槽直调）——覆盖
    "图元能否被真鼠标选中/拖动"这一直调测试的盲区（A7 教训）。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QMouseEvent

    gp = pos if isinstance(pos, QPoint) else pos.toPoint()
    buttons = (button if event_type in (QEvent.Type.MouseButtonPress,
                                        QEvent.Type.MouseMove)
               else Qt.MouseButton.NoButton)
    ev = QMouseEvent(event_type, QPointF(pos),
                     QPointF(view.viewport().mapToGlobal(gp)),
                     button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(view.viewport(), ev)
    QApplication.processEvents()


def _mouse_click(view, x: float, y: float,
                 button=Qt.MouseButton.LeftButton) -> None:
    p = view.mapFromScene(QPointF(x, y))
    _mouse_send(view, QEvent.Type.MouseButtonPress, p, button)
    _mouse_send(view, QEvent.Type.MouseButtonRelease, p, button)


def _mouse_drag(view, x1: float, y1: float, x2: float, y2: float,
                steps: int = 8, button=Qt.MouseButton.LeftButton) -> None:
    """逐步按场景坐标重映射（每步 fresh mapFromScene）——窗口布局在拖动
    中途结算（切页后的排队 resize）会改变视口映射，固定视口坐标会把拖动
    送偏（实测 150→104）。真实鼠标不受影响（GUI 已稳定），自动化必须重映射。"""
    for _ in range(3):
        QApplication.processEvents()      # 先排干待结算布局
    p1 = view.mapFromScene(QPointF(x1, y1))
    _mouse_send(view, QEvent.Type.MouseButtonPress, p1, button)
    for i in range(1, steps + 1):
        sx = x1 + (x2 - x1) * i / steps
        sy = y1 + (y2 - y1) * i / steps
        p = view.mapFromScene(QPointF(sx, sy))
        _mouse_send(view, QEvent.Type.MouseMove, p, button)
    _mouse_send(view, QEvent.Type.MouseButtonRelease,
                view.mapFromScene(QPointF(x2, y2)), button)


class AutomationServer(QObject):
    """GUI 自动化命令服务器。仅在 --automation 时启动，不进打包 exe。"""

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self._buffers = {}        # client → 累积 bytes（防拆包）
        QLocalServer.removeServer(SERVER_NAME)   # 清上次崩溃残留（否则 listen 静默失败）
        self._server = QLocalServer(self)
        if not self._server.listen(SERVER_NAME):  # 第二个 --automation 实例：显式报错
            raise RuntimeError(
                f"AVL 端口占用（已有 --automation 实例在跑？）："
                f"{self._server.errorString()}")
        self._server.newConnection.connect(self._on_connection)
        self._commands = {
            "state": self._cmd_state,
            "open_document": self._cmd_open_document,  # 带 path 直开，绕过原生文件框
            "click": self._cmd_click,
            "input": self._cmd_input,
            "page": self._cmd_page,
            "box_select": self._cmd_box_select,
            "wait_analysis": self._cmd_wait_analysis,
            "get_panels": self._cmd_get_panels,
            "get_points": self._cmd_get_points,
            "get_warnings": self._cmd_get_warnings,
            "drag_tick": self._cmd_drag_tick,
            "edit_cell": self._cmd_edit_cell,
            "confirm_crop": self._cmd_confirm_crop,
            "confirm_axis": self._cmd_confirm_axis,
            "get_banner_text": self._cmd_get_banner_text,
            "screenshot": self._cmd_screenshot,
            "save_project": self._cmd_save_project,
            "export": self._cmd_export,
            "call": self._cmd_call,
            "mouse_click": self._cmd_mouse_click,
            "mouse_drag": self._cmd_mouse_drag,
        }

    # ------------------------------------------------------------------ 通信

    def shutdown(self) -> None:
        """测试用：释放命名管道（否则同进程下一次 listen 冲突）。"""
        try:
            self._server.close()
            QLocalServer.removeServer(SERVER_NAME)
        except Exception:
            pass

    def _on_connection(self):
        """newConnection 是无参信号：槽内必须 nextPendingConnection() 取 socket。"""
        client = self._server.nextPendingConnection()
        if client is None:
            return
        self._buffers[client] = b""
        client.readyRead.connect(lambda: self._process_command(client))

    def _process_command(self, client):
        """累积 buffer：每帧追加，json.loads 成功=整包到齐（防拆包）。
        回包以 b"\\n" 定界且服务端不主动断连——Windows overlapped 管道按
        4096 字节块写入，大回包（如 84 点 get_points ≈15KB）在断连时只
        送出第一块即被截断；由客户端断连触发本端清理。"""
        self._buffers[client] = self._buffers.get(client, b"") + bytes(client.readAll())
        try:
            cmd = json.loads(self._buffers[client].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return                      # 半包，继续等下一帧
        try:
            result = self._commands.get(cmd.get("op"),
                        lambda c: {"error": f"未知命令: {c.get('op')}"})(cmd)
        except Exception as exc:
            result = {"error": str(exc)}
        client.write(json.dumps(result, ensure_ascii=False, default=str).encode("utf-8")
                     + b"\n")
        client.flush()
        client.disconnected.connect(client.deleteLater)
        self._buffers.pop(client, None)

    # ------------------------------------------------------------------ 工具

    def _resolve_path(self, dotted: str):
        """点路径解析对象（"w.doc_page.zoom_combo" → window.doc_page.zoom_combo）。
        首段必须是 w（只暴露窗口对象，零动态代码执行）。"""
        parts = dotted.split(".")
        if not parts or parts[0] != "w":
            raise ValueError(f"路径必须以 w. 开头，收到 {dotted!r}")
        obj = self._window
        for part in parts[1:]:
            obj = getattr(obj, part)
        return obj

    def _active_target(self):
        w = self._window
        return getattr(w, "_active_target", None) or (
            w.project.targets[-1] if w.project.targets else None)

    # ------------------------------------------------------------------ 命令

    def _cmd_state(self, cmd):
        """完整界面快照。stage 用 stack.currentWidget() 判定（不用 isVisibleTo——
        对已显示子 widget 恒 True，是错的）。"""
        w = self._window
        current = w.stack.currentWidget() if w.stack.isVisible() else None
        stage = ("document" if current is None else
                 ("axis" if current is w.axis_page else "points"))
        pending = []
        try:
            from PySide6.QtWidgets import QDialog
            pending = [d.windowTitle() for d in w.findChildren(QDialog)
                       if d.isVisible()]
        except Exception:
            pass
        return {
            "stage": stage,
            "document": {"path": str(getattr(w._document, "path", "") if w._document else ""),
                         "page_count": w._document.page_count if w._document else 0},
            "banner_visible": (w.operation_status._primary_token in w._analysis_tokens
                               and w.operation_status.overlay.isVisible()),
            "banner_text": self._cmd_get_banner_text({})["text"],
            "status_bar": w.statusBar().currentMessage(),
            "pending_dialog": pending,   # §5.3：发现"卡在等人工"而非干等超时
            "targets": [{"kind": t.kind, "panels": len(t.panels)}
                        for t in w.project.targets],
            "panel_count": len(w.project.targets[-1].panels) if w.project.targets else 0,
        }

    def _cmd_open_document(self, cmd):
        """带 path 直开（btn_open 弹原生 QFileDialog，AVL 驱动不了）。"""
        from pathlib import Path

        self._window.open_document(Path(cmd["path"]))
        QApplication.processEvents()
        return {"ok": True}

    def _cmd_click(self, cmd):
        """按钮直调 click()（真实信号链）。name 支持点路径。"""
        widget = self._resolve_path(cmd["name"])
        widget.click()
        QApplication.processEvents()
        return {"ok": True}

    def _cmd_input(self, cmd):
        widget = self._resolve_path(cmd["name"])
        widget.setText(str(cmd["text"]))
        QApplication.processEvents()
        return {"ok": True}

    def _cmd_page(self, cmd):
        page = self._window.doc_page
        page._goto(int(cmd["no"]))
        QApplication.processEvents()
        return {"ok": True, "page": page._page_no}

    def _cmd_box_select(self, cmd):
        """框选图表：忠实复现 _on_rubber 的完整信号链（双信号，不多不少）。"""
        page = self._window.doc_page
        scale = page._view_dpi / 72.0
        bbox_pt = (cmd["x1"] / scale, cmd["y1"] / scale,
                   cmd["x2"] / scale, cmd["y2"] / scale)
        page_no = getattr(page, "_page_no", 1)   # 未翻页时属性可能未建，默认 1
        target = self._window._engine.create_manual_target(
            page_no, bbox_pt, kind="chart")
        page.manual_selected.emit(page_no, bbox_pt)          # 信号 1
        page.target_created.emit(target)                     # 信号 2
        QApplication.processEvents()
        return {"ok": True, "target_id": target.target_id}

    def _cmd_wait_analysis(self, cmd):
        """等待后台分析注册完成，包括尚未达到弹窗阈值的任务。"""
        import time as _time

        timeout = float(cmd.get("timeout", 60))
        t0 = _time.monotonic()
        while _time.monotonic() - t0 < timeout:
            QApplication.processEvents()
            if not self._window._analysis_tokens:
                for _ in range(10):        # 让注册后的 UI 刷新落地
                    QApplication.processEvents()
                state = self._cmd_state({})
                state["ok"] = True
                return state
            _time.sleep(0.05)
        state = self._cmd_state({})
        state["timeout"] = True
        return state

    def _cmd_get_panels(self, cmd):
        target = self._active_target()
        if target is None:
            return {"panels": []}
        panels = []
        for i, p in enumerate(target.panels):
            panels.append({
                "index": i, "label": p.label,
                "bbox": list(p.bbox_analysis or ()),
                "isolation_bbox": list(p.isolation_bbox or ()),
                "series": len(p.series),
                "points": sum(len(s.points) for s in p.series),
                "warnings": [w.get("code") for w in (p.warnings or [])],
            })
        return {"panels": panels}

    def _cmd_get_points(self, cmd):
        target = self._active_target()
        idx = int(cmd.get("panel", 0))
        if target is None or idx >= len(target.panels):
            return {"points": []}
        rows = []
        for s in target.panels[idx].series:
            for p in s.points:
                rows.append({
                    "series": s.name,
                    "x": p.x_value, "y": p.y_value, "error": p.error,
                    "x_value": p.x_value, "y_value": p.y_value,
                    "pixel_x": p.pixel_x, "pixel_y": p.pixel_y,
                    "source": p.source,
                    "review": getattr(p.review_state, "name", str(p.review_state)),
                    "suggest_delete": bool(p.extra.get("suggest_delete")),
                })
        return {"points": rows}

    def _cmd_get_warnings(self, cmd):
        target = self._active_target()
        if target is None:
            return {"warnings": []}
        out = []
        for p in target.panels:
            out.extend(p.warnings or [])
        return {"warnings": out}

    def _cmd_drag_tick(self, cmd):
        """拖刻度：直调 axis_page 的 _tick_dragged 槽（真实拖动同路径）。"""
        panel = self._window._current_panel()
        if panel is None:
            return {"error": "无活动 panel"}
        role = str(cmd.get("role", "x")).lower()
        group = panel.group(role)
        if group is None:
            return {"error": f"panel 无 {role} 轴组"}
        idx = int(cmd.get("index", 0))
        if idx >= len(group.ticks):
            return {"error": f"刻度下标越界：{idx} ≥ {len(group.ticks)}"}
        tick = group.ticks[idx]
        pixel = float(cmd["pixel"])
        pixel_y = float(cmd.get("pixel_y", tick.pixel))
        self._window.axis_page._tick_dragged(group, tick, pixel, pixel_y)
        QApplication.processEvents()
        return {"ok": True}

    def _cmd_edit_cell(self, cmd):
        """取点表单元格编辑：列用名字（x/y/error），触发 itemChanged 真实链。"""
        page = self._window.points_page
        nf = int(getattr(page, "_factor_count", 0))
        cols = {"x": 1 + nf, "y": 2 + nf, "error": 3 + nf}
        col = cols.get(str(cmd.get("col", "")).lower())
        if col is None:
            return {"error": f"列名须为 x/y/error，收到 {cmd.get('col')!r}"}
        row = int(cmd.get("row", 0))
        item = page.table.item(row, col)
        if item is None:
            return {"error": f"单元格不存在 (row={row}, col={col})"}
        item.setText(str(cmd["value"]))
        QApplication.processEvents()
        return {"ok": True}

    def _cmd_confirm_crop(self, cmd):
        page = self._window.axis_page
        if page.has_pending_region() and not page.is_panel_reframing():
            page.btn_confirm_secondary_region.click()
        else:
            page.btn_confirm_crop.click()
        QApplication.processEvents()
        return {"ok": True}

    def _cmd_confirm_axis(self, cmd):
        """确认定标 → confirmed 信号 → 主窗切取点页（真实按钮信号链）。"""
        self._window.axis_page.btn_confirm.click()
        QApplication.processEvents()
        return self._cmd_state({})

    def _cmd_get_banner_text(self, cmd):
        window = self._window
        text = next((task.phase for token, task in window._operation_status.tasks.items()
                     if token in window._analysis_tokens), "")
        return {"text": text}

    def _cmd_screenshot(self, cmd):
        path = cmd.get("path")
        if not path:
            return {"error": "缺少 path"}
        pix = self._window.grab()
        return {"ok": bool(pix.save(path)), "path": path}

    def _cmd_save_project(self, cmd):
        """带 path 直调 project_store（绕过 _save_project 的默认路径逻辑）。"""
        from pathlib import Path

        from app.workbench.project_store import save_project

        path = Path(cmd["path"])
        save_project(self._window.project, path)
        return {"ok": True, "path": str(path)}

    def _cmd_export(self, cmd):
        """带 path 直调 exporter（绕过 _export_dialog 的 QFileDialog + 模态框）。"""
        from pathlib import Path

        from app.io.exporter import export_workbench

        outputs = export_workbench(self._window.project, self._window._engine,
                                   Path(cmd["path"]))
        return {"ok": True, "outputs": {k: str(v) for k, v in outputs.items()}}

    def _cmd_mouse_click(self, cmd):
        """真鼠标单击（scene 坐标；QMouseEvent 直发 viewport）。"""
        view = self._resolve_path(cmd.get("view", "w.points_page.image_view"))
        _mouse_click(view, float(cmd["x"]), float(cmd["y"]))
        return {"ok": True}

    def _cmd_mouse_drag(self, cmd):
        """真鼠标拖动（scene 坐标 x1,y1 → x2,y2；steps 插值移动）。"""
        view = self._resolve_path(cmd.get("view", "w.points_page.image_view"))
        _mouse_drag(view, float(cmd["x1"]), float(cmd["y1"]),
                    float(cmd["x2"]), float(cmd["y2"]),
                    steps=int(cmd.get("steps", 8)))
        return {"ok": True}

    def _cmd_call(self, cmd):
        """兜底（替代 §5.8 exec）：点路径 + 方法名 + 参数，覆盖未列出的操作。

        用法：
            {"op":"call","target":"w.doc_page.zoom_combo",
             "action":"setCurrentIndex","args":[3]}
        赋值用特殊 action "__set__"：
            {"op":"call","target":"w.axis_page.zoom_spin",
             "action":"__set__","args":[150]}
        """
        obj = self._resolve_path(cmd["target"])
        action = str(cmd.get("action", ""))
        if not action:
            return {"error": "缺少 action"}
        args = cmd.get("args", [])
        if action == "__set__":
            if len(args) != 1:
                return {"error": "__set__ 恰好一个参数"}
            path, attr = cmd["target"].rsplit(".", 1)
            setattr(self._resolve_path(path), attr, args[0])
            result = None
        else:
            method = getattr(obj, action, None)
            if not callable(method):
                return {"error": f"{cmd['target']} 无可调用成员 {action!r}"}
            result = method(*args)
        QApplication.processEvents()
        return {"ok": True, "result": str(result) if result is not None else ""}
