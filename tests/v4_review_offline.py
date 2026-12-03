"""Temporary audit harness: isolate default configs and deny Python networking.

Load with -p audit_offline_plugin while .pytest_tmp is on PYTHONPATH.
No application, user configuration, or existing test source is modified.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import errno
import os
import socket
import sys
import threading

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
_ISOLATED_CONFIGS = 0
_BLOCKED = Counter()
_PATCH = pytest.MonkeyPatch()
_INSTALLED = False


def install_guards():
    """Apply process-local guards once; also usable by a runpy radar wrapper."""
    global _INSTALLED
    if _INSTALLED:
        return
    from app.core.config_manager import ConfigManager

    original_init = ConfigManager.__init__

    def isolated_init(self, default_path=None, user_path=None):
        global _ISOLATED_CONFIGS
        if default_path is not None or user_path is not None:
            # Tests supplying their own config retain their exact merge behavior.
            original_init(self, default_path=default_path, user_path=user_path)
            return
        self.default_path = _ROOT / "config" / "default.yaml"
        self.user_path = (_ROOT / ".pytest_tmp" / "audit_offline_runtime" /
                          str(os.getpid()) / "user.yaml")
        self._config = yaml.safe_load(self.default_path.read_text(encoding="utf-8")) or {}
        self.set("llm.enabled", False)
        self.set("llm_verify.enabled", False)
        self.validate()
        _ISOLATED_CONFIGS += 1

    _PATCH.setattr(ConfigManager, "__init__", isolated_init)

    def denied_connect(self, address):
        _BLOCKED["connect"] += 1
        raise OSError(errno.ENETUNREACH, "audit harness: network disabled")

    def denied_connect_ex(self, address):
        _BLOCKED["connect_ex"] += 1
        raise OSError(errno.ENETUNREACH, "audit harness: network disabled")

    def denied_dns(*args, **kwargs):
        _BLOCKED["dns"] += 1
        raise socket.gaierror(socket.EAI_FAIL, "audit harness: DNS disabled")

    _PATCH.setattr(socket.socket, "connect", denied_connect)
    _PATCH.setattr(socket.socket, "connect_ex", denied_connect_ex)
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        _PATCH.setattr(socket, name, denied_dns)
    _INSTALLED = True


def pytest_configure(config):
    install_guards()


def cleanup_qt_windows():
    """Drain deferred native widget deletion, retaining the shared application."""
    module = sys.modules.get("PySide6.QtWidgets")
    if module is None or (app := module.QApplication.instance()) is None:
        return (0, 0)
    from PySide6.QtCore import QCoreApplication, QEvent
    import shiboken6

    windows = list(app.topLevelWidgets())
    for window in windows:
        if shiboken6.isValid(window):
            window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    return len(windows), len(app.topLevelWidgets())


def pytest_sessionfinish(session, exitstatus):
    qt_before, qt_after = cleanup_qt_windows()
    terminal = session.config.pluginmanager.get_plugin("terminalreporter")
    message = (
        f"OFFLINE_AUDIT isolated_default_configs={_ISOLATED_CONFIGS} "
        f"blocked_network_attempts={dict(_BLOCKED)} "
        f"qt_top_levels_before={qt_before} qt_top_levels_after={qt_after} "
        f"live_threads={[(t.name, t.daemon) for t in threading.enumerate()]}"
    )
    if terminal:
        terminal.write_line(message)
    else:
        print(message, flush=True)


# Keep the socket guards installed until this disposable Python process exits.
# Restoring them at pytest_unconfigure could expose a stray background worker.
