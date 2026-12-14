"""下拉框宽度和翻译缓存的行为回归，不依赖机器速度。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QFontMetrics, QIcon, QPixmap, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QApplication, QListView

from windows_native import i18n
from windows_native.ui.common import SmoothComboBox


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class CountingCombo(SmoothComboBox):
    """仅统计 Python 侧的文案读取，避免给 UI 性能测试设置易波动的毫秒阈值。"""

    reads = 0

    def itemText(self, index):
        self.reads += 1
        return super().itemText(index)


def test_long_popup_reuses_measurements_and_respects_resizing(app, monkeypatch):
    combo = CountingCombo()
    combo.addItems([f"model-{index:04d}" for index in range(2000)])
    combo.resize(180, 40)
    view = combo.view()
    columns = []
    monkeypatch.setattr(view, "sizeHintForColumn", lambda col: columns.append(col) or 220)
    width = combo.popup_width_hint()
    reads = combo.reads
    for _ in range(6):
        combo._update_content_metrics()
        assert combo.popup_width_hint() == width
    assert combo.reads == reads and columns == [0]
    combo.resize(530, 40)
    assert combo.popup_width_hint() == 530 and columns == [0]
    combo.resize(800, 40)
    assert combo.popup_width_hint() == combo.MAXIMUM_POPUP_WIDTH


def test_width_and_tips_change_with_model_and_content(app):
    combo = CountingCombo()
    combo.addItems(["a", "long label"])
    for mutate in (
        lambda: combo.addItem("a much longer label"),
        lambda: combo.removeItem(2),
        lambda: combo.setItemText(1, "renamed"),
        combo.clear,
    ):
        mutate()
        expected = max(
            (QFontMetrics(combo.font()).horizontalAdvance(combo.itemText(i))
             for i in range(combo.count())), default=0,
        )
        assert combo._longest_text_width() == expected
        app.processEvents()
    first = QStandardItemModel()
    first.appendRow(QStandardItem("first"))
    combo.setModel(first)
    combo.popup_width_hint()
    second = QStandardItemModel()
    second.appendRow([QStandardItem("other"), QStandardItem("next column")])
    combo.setModel(second)
    combo.popup_width_hint()
    reads = combo.reads
    first.item(0).setText("no longer attached")
    combo.popup_width_hint()
    assert combo.reads == reads
    combo.setModelColumn(1)
    assert combo.itemData(0, Qt.ToolTipRole) == "next column"
    second.item(0, 1).setText("renamed column")
    assert combo.itemData(0, Qt.ToolTipRole) == "renamed column"
    second.item(0, 1).setToolTip("explicit")
    assert combo.itemData(0, Qt.ToolTipRole) == "explicit"
    second.clear()
    assert combo._longest_text_width() == 0


def test_style_font_icon_and_popup_replace_invalidate_cache(app):
    combo = CountingCombo()
    combo.addItem("label")
    combo.popup_width_hint()
    font = combo.font()
    font.setPixelSize(28)
    icon = QPixmap(48, 48)
    icon.fill(Qt.blue)
    for mutate in (
        lambda: combo.setFont(font),
        lambda: combo.setItemIcon(0, QIcon(icon)),
        lambda: combo.setIconSize(QSize(48, 48)),
        lambda: combo.setStyleSheet("QComboBox { padding: 8px; }"),
        lambda: combo.setView(QListView(combo)),
        lambda: combo.view().setStyleSheet("QListView::item { padding: 20px; }"),
        lambda: app.sendEvent(combo, QEvent(QEvent.LanguageChange)),
    ):
        reads = combo.reads
        mutate()
        combo.popup_width_hint()
        assert combo.reads > reads
        assert combo._longest_text_width() == QFontMetrics(combo.font()).horizontalAdvance("label")


def test_translation_reuses_unchanged_lists_and_preserves_ambiguous_labels(app, monkeypatch):
    monkeypatch.setattr(i18n, "_CURRENT_LANGUAGE", "zh_CN")
    combo = CountingCombo()
    combo.addItems(["时间", "时刻", "可部署项目：12", "demo"])
    for language, labels in (
        ("en_US", ["Time", "Time", "Deployable projects: 12"]),
        ("zh_CN", ["时间", "时刻", "可部署项目：12"]),
    ):
        i18n.set_language(language)
        i18n.translate_widget_tree(combo)
        assert [combo.itemText(i) for i in range(3)] == labels
        i18n.translate_widget_tree(combo)
        reads = combo.reads
        i18n.translate_widget_tree(combo)
        assert combo.reads == reads
    combo.setItemText(0, "project name")
    combo.addItem("保存")
    i18n.set_language("en_US")
    i18n.translate_widget_tree(combo)
    assert combo.itemText(0) == "project name" and combo.itemText(4) == "Save"
    combo.addItem("取消")
    i18n.translate_widget_tree(combo)
    assert combo.itemText(5) == "Cancel"
