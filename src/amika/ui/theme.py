"""Shared native Qt stylesheet for Amika desktop windows (excluding transparent avatar overlay)."""

APP_STYLESHEET = """
QDialog, QWizard, QWidget#amikaWindow {
    background-color: #F6F7FB;
    color: #181C25;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}
QWizardPage {
    background-color: #FFFFFF;
    color: #181C25;
}
/* ModernStyle paints the wizard's internal frames with the Windows palette. */
QWizard .QFrame, QWizard .QWidget {
    background-color: #F6F7FB;
}
/* Qt labels, including message-box text, do not inherit the dialog's QSS color. */
QLabel {
    color: #181C25;
}
/* ModernStyle otherwise fills the page title with the system Base brush. */
QWizard QLabel {
    background-color: transparent;
}
QWidget#setupSidebar {
    background-color: #EEF1F8;
    border-right: 1px solid #DDE2EE;
}
QLabel#sidebarBrand {
    font-size: 20px;
    font-weight: 700;
    color: #181C25;
    padding: 0px;
}
QLabel#sidebarSubtitle {
    font-size: 12px;
    color: #5C667A;
    padding-bottom: 8px;
}
QLabel[stepItem="true"] {
    font-size: 12px;
    color: #5C667A;
    padding: 6px 10px;
    border-radius: 6px;
}
QLabel[stepItem="true"][stepState="active"] {
    background-color: #E0E7FF;
    color: #3730A3;
    font-weight: 600;
}
QLabel[stepItem="true"][stepState="done"] {
    color: #166534;
    font-weight: 500;
}
QFrame#sidebarStatusCard {
    background-color: #FFFFFF;
    border: 1px solid #DDE2EE;
    border-radius: 8px;
}
QLabel#settingsStatusLabel {
    font-size: 11px;
    color: #475569;
}
QFrame#setupCard {
    background-color: #F9FAFC;
    border: 1px solid #E3E7F0;
    border-radius: 10px;
}
QFrame#actionBar {
    background-color: #F9FAFC;
    border-top: 1px solid #E3E7F0;
    border-radius: 8px;
}
QFrame#actionBar QPushButton {
    padding: 5px 11px;
    font-size: 12px;
}
QLabel[role="section"] {
    font-size: 12px;
    font-weight: 700;
    color: #4338CA;
    padding-top: 8px;
    padding-bottom: 2px;
}
QLabel[role="hint"] {
    font-size: 12px;
    color: #5C667A;
    background-color: #F4F6FA;
    border: 1px solid #E3E7F0;
    border-radius: 6px;
    padding: 8px 10px;
}
QTabWidget::pane {
    background-color: #FFFFFF;
    border: 1px solid #DDE2EE;
    border-radius: 8px;
    top: -1px;
}
QTabBar::tab {
    background-color: #EEF1F8;
    color: #475569;
    border: 1px solid #DDE2EE;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 14px;
    margin-right: 3px;
    font-weight: 500;
}
QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #3730A3;
    font-weight: 600;
}
QTabBar::tab:hover:!selected {
    background-color: #E2E8F4;
    color: #181C25;
}
QScrollArea {
    border: none;
    background-color: #FFFFFF;
}
QScrollArea > QWidget > QWidget {
    background-color: transparent;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background-color: #FFFFFF;
    color: #181C25;
    border: 1px solid #CBD2E1;
    border-radius: 6px;
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: #4F46E5;
    selection-color: #FFFFFF;
    placeholder-text-color: #5C667A;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {
    border: 1px solid #4F46E5;
    background-color: #FFFFFF;
}
QLineEdit:read-only {
    background-color: #F4F6FA;
    color: #475569;
}
QLineEdit:disabled, QComboBox:disabled {
    background-color: #F1F3F8;
    color: #526077;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QCheckBox {
    spacing: 8px;
    color: #181C25;
    padding: 4px 0px;
}
QPushButton {
    background-color: #FFFFFF;
    color: #1E293B;
    border: 1px solid #CBD2E1;
    border-radius: 6px;
    padding: 6px 14px;
    font-weight: 500;
    min-height: 20px;
}
QPushButton:hover {
    background-color: #F1F5F9;
    border-color: #94A3B8;
}
QPushButton:pressed {
    background-color: #E2E8F0;
}
QPushButton:disabled {
    background-color: #F1F3F8;
    color: #526077;
    border-color: #E2E8F0;
}
QPushButton[variant="primary"] {
    background-color: #4F46E5;
    color: #FFFFFF;
    border: 1px solid #4338CA;
    font-weight: 600;
}
QPushButton[variant="primary"]:hover {
    background-color: #4338CA;
}
QPushButton[variant="primary"]:pressed {
    background-color: #3730A3;
}
QPushButton[variant="primary"]:disabled {
    background-color: #A5B4FC;
    border-color: #A5B4FC;
    color: #312E81;
}
QPushButton[variant="subtle"] {
    background-color: transparent;
    color: #475569;
    border: 1px solid transparent;
}
QPushButton[variant="subtle"]:hover {
    background-color: #E8ECF4;
    color: #1E293B;
}
QGroupBox {
    font-weight: 600;
    color: #1E293B;
    border: 1px solid #E3E7F0;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    background-color: #FAFBFD;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0px 6px;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #CBD2E1;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #94A3B8;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #CBD2E1;
    border-radius: 4px;
    min-width: 24px;
}
QScrollBar::handle:horizontal:hover {
    background: #94A3B8;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}
"""
