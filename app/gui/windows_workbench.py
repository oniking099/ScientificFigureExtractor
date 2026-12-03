"""Native Windows caption metrics and placement of this workbench's shell dialogs."""
import ctypes
import logging
import os
from ctypes import wintypes as wt


class MonitorInfo(ctypes.Structure):
    _fields_ = [('size', wt.DWORD), ('monitor', wt.RECT), ('work', wt.RECT), ('flags', wt.DWORD)]


class WindowsWorkbench:
    def take_reframe_press(self, window, buttons):
        """Consume only a queued press on this workbench's range action during synchronous work."""
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QApplication
        msg = wt.MSG()
        user = self.user
        user.GetForegroundWindow.restype = wt.HWND
        if user.GetForegroundWindow() != self.owner:
            return False
        user.PeekMessageW.argtypes = (ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
        left_down = 0x0201
        if not user.PeekMessageW(ctypes.byref(msg), self.owner, left_down, left_down, 0):
            return False
        point = wt.POINT(msg.pt.x, msg.pt.y)
        if not user.ScreenToClient(self.owner, ctypes.byref(point)):
            return False
        scale = window.devicePixelRatioF()
        widget = QApplication.widgetAt(window.mapToGlobal(QPoint(round(point.x / scale), round(point.y / scale))))
        if widget not in buttons or widget is None or not widget.isEnabled():
            return False
        return bool(user.PeekMessageW(ctypes.byref(msg), self.owner, left_down, left_down, 1))

    def __init__(self, owner):
        self.owner = owner
        user = self.user = ctypes.WinDLL('user32', use_last_error=True)
        handle = wt.HANDLE
        self.callback_type = ctypes.WINFUNCTYPE(None, handle, wt.DWORD, wt.HWND, wt.LONG,
                                                wt.LONG, wt.DWORD, wt.DWORD)
        user.SetWinEventHook.argtypes = (wt.DWORD, wt.DWORD, handle, self.callback_type,
                                         wt.DWORD, wt.DWORD, wt.DWORD)
        user.SetWinEventHook.restype = handle
        user.UnhookWinEvent.argtypes = (handle,)
        user.GetAncestor.argtypes = (wt.HWND, wt.UINT)
        user.GetAncestor.restype = wt.HWND
        user.GetClassNameW.argtypes = (wt.HWND, wt.LPWSTR, ctypes.c_int)
        user.GetWindowRect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
        user.GetClientRect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
        user.GetDpiForWindow.argtypes = (wt.HWND,)
        user.GetSystemMetricsForDpi.argtypes = (ctypes.c_int, wt.UINT)
        user.ScreenToClient.argtypes = (wt.HWND, ctypes.POINTER(wt.POINT))
        user.MonitorFromWindow.argtypes = (wt.HWND, wt.DWORD)
        user.MonitorFromWindow.restype = handle
        user.GetMonitorInfoW.argtypes = (handle, ctypes.POINTER(MonitorInfo))
        user.SetWindowPos.argtypes = (wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wt.UINT)
        self.callback = self.callback_type(self._shown)
        # EVENT_OBJECT_SHOW, out-of-context, this process only (including Qt's
        # native file-dialog thread). Menus and controls are excluded below.
        self.hook = user.SetWinEventHook(0x8002, 0x8002, None, self.callback, os.getpid(), 0, 0)
        if not self.hook:
            logging.getLogger(__name__).warning('系统文件对话框定位不可用，Windows 错误 %s', ctypes.get_last_error())

    def _shown(self, hook, event, hwnd, object_id, child_id, thread, timestamp):
        if object_id or child_id or not hwnd or hwnd == self.owner:
            return
        if self.user.GetAncestor(hwnd, 2) != hwnd or self.user.GetAncestor(hwnd, 3) != self.owner:
            # GA_ROOT excludes the shell picker's embedded child panels.
            return
        name = ctypes.create_unicode_buffer(64)
        if not self.user.GetClassNameW(hwnd, name, len(name)) or name.value != '#32770':
            return
        owner, dialog = wt.RECT(), wt.RECT()
        if not (self.user.GetWindowRect(self.owner, ctypes.byref(owner))
                and self.user.GetWindowRect(hwnd, ctypes.byref(dialog))):
            return
        width, height = dialog.right-dialog.left, dialog.bottom-dialog.top
        if width <= 0 or height <= 0:
            return
        x, y = (owner.left + owner.right - width)//2, (owner.top + owner.bottom - height)//2
        monitor = self.user.MonitorFromWindow(self.owner, 2)  # MONITOR_DEFAULTTONEAREST
        info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        if monitor and self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            x = max(info.work.left, min(x, info.work.right - width))
            y = max(info.work.top, min(y, info.work.bottom - height))
        if (x, y) != (dialog.left, dialog.top):
            self.user.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0015)  # NOSIZE | NOZORDER | NOACTIVATE

    def caption_metrics(self):
        dpi = self.user.GetDpiForWindow(self.owner)
        # qwindows uses the resize frame + padded border + caption height.
        metric = self.user.GetSystemMetricsForDpi
        height = metric(32, dpi) + metric(92, dpi) + metric(4, dpi)
        return height, int(height * 1.5)

    def is_maximize_hover(self, message):
        msg = wt.MSG.from_address(int(message))
        if msg.message != 0x0084 or msg.hWnd != self.owner:  # WM_NCHITTEST
            return False
        if any(self.user.GetAsyncKeyState(key) & 0x8000 for key in (1, 2)):
            return False  # Qt handles the actual caption-button clicks.
        point = wt.POINT(ctypes.c_short(msg.lParam & 0xffff).value,
                         ctypes.c_short((msg.lParam >> 16) & 0xffff).value)
        rect = wt.RECT()
        if not (self.user.ScreenToClient(self.owner, ctypes.byref(point))
                and self.user.GetClientRect(self.owner, ctypes.byref(rect))):
            return False
        height, width = self.caption_metrics()
        return 0 <= point.y < height and rect.right - 2 * width <= point.x < rect.right - width

    def close(self, *_):
        if self.hook:
            self.user.UnhookWinEvent(self.hook)
            self.hook = None
