"""LLM 设置对话框：预设厂商 + 填 Key 即用（EXE 内直接配置，无需改 yaml）。

流程：选厂商 → base_url/默认模型自动带出 → 粘贴 API Key → 测试连接 → 保存。
保存写入 config/user.yaml 并热更新运行中的配置（对下一个任务即时生效）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from app.semantics.llm_providers import PROVIDERS, provider_labels
from app.semantics.llm_resolver import LLMResolver


class LLMSettingsDialog(QDialog):
    def __init__(self, config_manager, parent=None) -> None:
        super().__init__(parent)
        self._config = config_manager
        self.saved_change = None
        self.setWindowTitle("LLM 语义解析设置")
        self.setMinimumWidth(560)
        self._build_ui()
        self._load_current()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        intro = QLabel(
            "选择厂商后只需粘贴 API Key（Ollama 本地部署无需 Key）。\n"
            "LLM 仅用于语义理解（误差类型/单位/歧义消解），不参与数值识别；关闭时全部走规则引擎。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: gray;")
        layout.addWidget(intro)

        form = QFormLayout()
        self.provider_combo = QComboBox()
        for key, label in provider_labels():
            self.provider_combo.addItem(label, key)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow("厂商：", self.provider_combo)

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("https://…/v1")
        self.base_url_edit.editingFinished.connect(self._on_base_url_edited)
        form.addRow("接口地址：", self.base_url_edit)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.btn_fetch_models = QPushButton("获取模型列表")
        self.btn_fetch_models.setToolTip(
            "从接口拉取真实可用的模型（API 模型 ID）——官网页面展示的是产品名，"
            "与接口认的 ID 可能不同，用此按钮即无需对照官网")
        self.btn_fetch_models.clicked.connect(self._on_fetch_models)
        model_row.addWidget(self.model_combo, stretch=1)
        model_row.addWidget(self.btn_fetch_models)
        form.addRow("模型：", model_row)
        self.models_hint = QLabel("")
        self.models_hint.setStyleSheet("color: gray;")
        self.models_hint.setWordWrap(True)
        form.addRow("", self.models_hint)

        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("API Key：", self.api_key_edit)

        self.key_hint_label = QLabel("")
        self.key_hint_label.setStyleSheet("color: gray;")
        self.key_hint_label.setOpenExternalLinks(True)
        form.addRow("", self.key_hint_label)

        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("留空=直连（推荐）。系统代理失效时连不上，再在此填代理地址")
        form.addRow("HTTP 代理：", self.proxy_edit)

        self.enabled_check = QCheckBox("启用 LLM 语义解析（可选功能，关闭不影响基础识别）")
        if getattr(self._config, "personal_models_always_on", False):
            self.enabled_check.setText("个人版 LLM / VLM 常开")
            self.enabled_check.setEnabled(False)
            intro.setText("个人版已内置模型连接。更换 API Key 后点保存，将立即用于文本和视觉任务。")
        form.addRow("", self.enabled_check)

        layout.addLayout(form)

        # 【Phase3】验证模型组（自动删点第二票）：不启用=单模型模式，只标不删
        verify_box = QCheckBox(
            "启用验证模型（第二票）——自动删点需主模型+验证模型双票一致且"
            "命中证据类；不启用时永远只标不删")
        verify_box.setChecked(bool(self._config.get("llm_verify.enabled", False)))
        self.verify_enabled_check = verify_box

        vform = QFormLayout()
        self.verify_base_url_edit = QLineEdit(
            self._config.get("llm_verify.base_url", ""))
        self.verify_base_url_edit.setPlaceholderText("留空=同主配置接口地址")
        vform.addRow("验证接口地址：", self.verify_base_url_edit)
        self.verify_model_edit = QLineEdit(self._config.get("llm_verify.model", ""))
        self.verify_model_edit.setPlaceholderText(
            "如 deepseek-v4-pro（与主模型异构，双票才有意义）")
        vform.addRow("验证模型：", self.verify_model_edit)
        self.verify_api_key_edit = QLineEdit(
            self._config.get("llm_verify.api_key", ""))
        self.verify_api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.verify_api_key_edit.setPlaceholderText("留空=同主配置 Key")
        vform.addRow("验证 API Key：", self.verify_api_key_edit)
        vrow = QHBoxLayout()
        vrow.addWidget(verify_box)
        vrow.addStretch(1)
        layout.addLayout(vrow)
        layout.addLayout(vform)

        test_row = QHBoxLayout()
        self.btn_test = QPushButton("测试连接")
        self.btn_test.clicked.connect(self._on_test)
        self.test_status = QLabel("")
        test_row.addWidget(self.btn_test)
        test_row.addWidget(self.test_status, stretch=1)
        layout.addLayout(test_row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------ 数据

    def _load_current(self) -> None:
        current_url = self._config.get("llm.base_url", "")
        current_model = self._config.get("llm.model", "")
        self.proxy_edit.setText(self._config.get("llm.proxy", ""))
        self.enabled_check.setChecked(bool(self._config.get("llm.enabled", False)))
        self.verify_enabled_check.setChecked(bool(self._config.get("llm_verify.enabled", False)))
        self.verify_base_url_edit.setText(self._config.get("llm_verify.base_url", ""))
        self.verify_model_edit.setText(self._config.get("llm_verify.model", ""))
        self.verify_api_key_edit.setText(self._config.get("llm_verify.api_key", ""))
        # 反选厂商：按 base_url 匹配预设
        matched = False
        for key, provider in PROVIDERS.items():
            if provider.base_url and provider.base_url == current_url:
                self.provider_combo.setCurrentIndex(
                    [k for k, _ in provider_labels()].index(key)
                )
                matched = True
                break
        if not matched:
            key = "custom" if current_url else self._config.get("llm.provider", "openai")
            self.provider_combo.setCurrentIndex(max(0, self.provider_combo.findData(key)))
        self.base_url_edit.setText(current_url)
        self.model_combo.setCurrentText(current_model)
        self.api_key_edit.setText(self._config.get("llm.api_key", ""))
        self._initial_fields = self._settings_values()

    def _settings_values(self):
        config = self._collect_config()
        verify = {
            "enabled": self.verify_enabled_check.isChecked(),
            "base_url": self.verify_base_url_edit.text().strip() or config["base_url"],
            "api_key": self.verify_api_key_edit.text().strip() or config["api_key"],
            "model": self.verify_model_edit.text().strip(),
        }
        return {"llm": config, "llm_verify": verify}

    def reload_after_project_undo(self, window):
        self._load_current()
        self.test_status.clear()
        return True

    def _on_provider_changed(self) -> None:
        key = self.provider_combo.currentData()
        provider = PROVIDERS[key]
        self.base_url_edit.setText(provider.base_url)
        self.model_combo.clear()
        self.model_combo.addItems(list(provider.default_models))
        if provider.key == "ollama":
            self.api_key_edit.clear()
            self.api_key_edit.setPlaceholderText("本机部署无需 Key")
        else:
            self.api_key_edit.setPlaceholderText(provider.key_hint or "粘贴 API Key")
        if provider.needs_key and provider.website:
            self.key_hint_label.setText(
                f'<a href="{provider.website}">点此获取 {provider.label} 的 API Key</a>'
            )
        elif not provider.needs_key:
            self.key_hint_label.setText("本机 Ollama 服务需已启动（默认端口 11434）")
        else:
            self.key_hint_label.setText("")

    def _collect_config(self) -> dict:
        return {
            "enabled": self.enabled_check.isChecked(),
            "provider": self.provider_combo.currentData(),
            "base_url": self.base_url_edit.text().strip(),
            "api_key": self.api_key_edit.text().strip(),
            "model": (self.model_combo.currentData() or self.model_combo.currentText()).strip(),
            "proxy": self.proxy_edit.text().strip(),
            "timeout_s": self._config.get("llm.timeout_s", 60),
            "max_retries": self._config.get("llm.max_retries", 2),
        }

    # ------------------------------------------------------------------ 动作

    def _on_base_url_edited(self) -> None:
        """【批次 3】域名纠错：platform./chat. 等是控制台网页不是 API。"""
        url = self.base_url_edit.text().strip()
        lowered = url.lower()
        for prefix in ("//platform.", "//chat.", "//console."):
            if prefix in lowered:
                fixed = lowered.replace(prefix, "//api.")
                self.test_status.setText(
                    f"这看起来是官网控制台网页（{prefix[2:]}…），不是 API 接口地址——"
                    f"API 地址通常以 api. 开头（如 {fixed}）")
                self.test_status.setStyleSheet("color: #b00020")
                return

    def _on_fetch_models(self) -> None:
        """【批次 3】GET /models → 用 API 返回的真实 id 填充模型下拉。"""
        resolver = LLMResolver.from_config(self._collect_config())
        resolver._enabled = True
        if not resolver._base_url:
            self.models_hint.setText("请先填写接口地址")
            return
        self.btn_fetch_models.setEnabled(False)
        self.models_hint.setText("正在获取模型列表…")
        ok, models, message = resolver.fetch_models()
        self.btn_fetch_models.setEnabled(True)
        if not ok:
            self.models_hint.setText(message)
            self.models_hint.setStyleSheet("color: #b00020")
            return
        self.models_hint.setStyleSheet("color: gray;")
        self.model_combo.clear()
        for api_id, display_name in models:
            # 显示"产品名 (API ID)"，提交存 API ID（接口认的是 id）
            label = f"{display_name} ({api_id})" if display_name != api_id else api_id
            self.model_combo.addItem(label, api_id)
        self.models_hint.setText(
            f"{message}——已按接口真实 ID 填充（括号外是官网产品名，仅作对照）")
        if self.model_combo.count():
            self.model_combo.setCurrentIndex(0)

    def _on_test(self) -> None:
        resolver = LLMResolver.from_config(self._collect_config())
        if not resolver.enabled and self.enabled_check.isChecked():
            self.test_status.setText("请补全接口地址与模型")
            return
        resolver._enabled = True  # 测试时临时按启用处理
        self.btn_test.setEnabled(False)
        self.test_status.setText("测试中…")
        ok, message = resolver.test_connection()
        self.test_status.setText(message)
        self.test_status.setStyleSheet("color: %s" % ("#0a7d32" if ok else "#b00020"))
        self.btn_test.setEnabled(True)

    def _on_save(self) -> None:
        sections = self._settings_values()
        if sections == self._initial_fields:
            self.accept()
            return
        config = sections["llm"]
        if config["enabled"]:
            if not config["base_url"] or not config["model"]:
                self.test_status.setText("启用前需填写接口地址与模型")
                self.test_status.setStyleSheet("color: #b00020")
                return
            provider = PROVIDERS[config["provider"]]
            can_use_default = getattr(self._config, "has_personal_key_for", None)
            if provider.needs_key and not config["api_key"] and not (can_use_default and can_use_default(config)):
                self.test_status.setText("启用前需填写 API Key")
                self.test_status.setStyleSheet("color: #b00020")
                return
        verify = sections["llm_verify"]
        if verify["enabled"] and not verify["model"]:
            self.test_status.setText("启用验证模型前需填写验证模型名")
            self.test_status.setStyleSheet("color: #b00020")
            return
        try:
            before = self._config.user_sections(sections)
            self._config.save_user_sections(sections)
        except (OSError, ValueError):
            self.test_status.setText("未能保存本机设置，请检查配置文件和写入权限。")
            return
        self.saved_change = before, sections
        self.accept()
