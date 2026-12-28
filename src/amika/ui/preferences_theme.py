"""Local Qt palettes for Settings, Setup and component review, independent of the overlay."""

from dataclasses import dataclass
from string import Template

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Colors:
    window: str
    rail: str
    card: str
    field: str
    line: str
    edge: str
    ink: str
    muted: str
    disabled: str
    hover: str
    selected: str
    accent_text: str
    primary: str
    pressed: str
    success: str
    warning: str
    accent: str = '#8B5CF6'


LIGHT = Colors('#F7F7FB', '#F0F0F7', '#FFFFFF', '#FDFDFF', '#E2E2EC', '#CECEDD',
               '#202033', '#616176', '#77778B', '#E8E8F3', '#E8DFFF', '#6136BE',
               '#7041D7', '#5831B4', '#176844', '#A74510')
DARK = Colors('#191921', '#20202B', '#242430', '#1E1E29', '#383848', '#505065',
              '#F4F2FF', '#B7B5CA', '#9794AA', '#343446', '#40335E', '#C9ACFF',
              '#7747DD', '#6334C8', '#7AE4B3', '#FFB384')


_RULES = Template('''
QWidget { color: $ink; font-size: 13px; selection-background-color: $primary;
          selection-color: white; }
QDialog, QWizard, QWizardPage, QWidget#pageCanvas, QTabWidget::pane {
    background: $window; border: 0;
}
QWidget#preferencesRail, QWidget#setupSidebar { background: $rail; border-right: 1px solid $line; }
QWizard .QFrame, QWizard .QWidget { background: $window; }
QWizard .QLabel { background: transparent; }
QLabel { background: transparent; border: 0; }
QLabel[role="heading"], QLabel#sidebarBrand { font-size: 23px; font-weight: 650; }
QLabel[role="title"] { font-size: 15px; font-weight: 600; }
QLabel[role="section"] { font-size: 13px; font-weight: 600; color: $accent_text; }
QLabel[role="subtle"], QLabel[role="hint"], QLabel#settingsStatusLabel, QLabel#sidebarSubtitle {
    color: $muted; font-size: 12px;
}
QLabel[role="metric"] { font-size: 18px; font-weight: 600; }
QLabel[role="positive"] { color: $success; font-weight: 600; }
QLabel[role="warning"] { color: $warning; font-weight: 600; }
QFrame[card="true"], QFrame#setupCard, QFrame#sidebarStatusCard, QFrame#actionBar {
    border: 1px solid $line; border-radius: 12px; background: $card;
}
QFrame#preferencesFooter { border: none; border-top: 1px solid $line; background: $card; }
QFrame#segmentTrack { background: $rail; border: 1px solid $line; border-radius: 9px; }
QLabel[stepItem="true"] { color: $muted; border-radius: 7px; padding: 5px 8px; }
QLabel[stepState="active"] { background: $selected; color: $accent_text; font-weight: 600; }
QLabel[stepState="done"] { color: $success; }
QGroupBox {
    background: $card; border: 1px solid $line; border-radius: 12px; margin-top: 0;
    padding: 32px 8px 8px 8px; font-weight: 600; font-size: 14px;
}
QGroupBox::title { subcontrol-origin: padding; subcontrol-position: top left;
    padding: 10px 16px 4px 16px; color: $ink; }
QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {
    border: none; background: transparent;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background: $field; color: $ink; border: 1px solid $edge; border-bottom-color: $disabled;
    border-radius: 7px; padding: 6px 10px; min-height: 20px; placeholder-text-color: $muted;
}
QTextBrowser { background: $field; color: $ink; padding: 6px; border: 1px solid $line; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus, QTextEdit:focus { border-color: $accent; border-bottom: 2px solid $accent; padding-bottom: 5px; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
QPlainTextEdit:disabled { background: $rail; color: $disabled; border-color: $line; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: 0; width: 24px; }
QComboBox::down-arrow { image: none; border: none; }
QComboBox QAbstractItemView, QMenu { color: $ink; background: $card; border: 1px solid $edge;
    selection-color: $accent_text; selection-background-color: $selected; padding: 4px; }
QMenu::item { padding: 6px 12px; border-radius: 4px; }
QMenu::item:selected { background: $selected; color: $accent_text; }
QCheckBox { spacing: 8px; padding: 3px 0; }
QCheckBox:disabled { color: $disabled; }
QPushButton, QToolButton {
    border-radius: 7px; background: $card; border: 1px solid $edge; padding: 6px 12px;
    font-weight: 500; min-height: 20px; color: $ink;
}
QPushButton:hover, QToolButton:hover { background: $hover; }
QToolButton:checked { background: $selected; color: $accent_text; }
QPushButton:pressed, QToolButton:pressed { background: $selected; }
QPushButton[variant="subtle"], QPushButton[variant="nav"], QPushButton[variant="segment"],
QPushButton[variant="disclosure"] { color: $muted; background: transparent; border: 1px solid transparent; }
QPushButton[variant="subtle"]:hover, QPushButton[variant="nav"]:hover,
QPushButton[variant="segment"]:hover, QPushButton[variant="disclosure"]:hover { color: $ink; background: $hover; }
QPushButton[variant="nav"] { text-align: left; padding: 7px 10px; }
QPushButton[variant="nav"]:checked { background: $selected; color: $accent_text; font-weight: 600; }
QPushButton[variant="segment"] { padding: 5px 8px; }
QPushButton[variant="segment"]:checked { background: $card; color: $accent_text; font-weight: 600; border-color: $edge; }
QPushButton[variant="disclosure"] { text-align: left; padding: 4px 6px; color: $accent_text; }
QPushButton[variant="primary"] { background: $primary; border: 1px solid $primary; color: white; font-weight: 600; }
QPushButton[variant="primary"]:hover { background: $pressed; border-color: $pressed; }
QPushButton[variant="primary"]:pressed { background: $accent_text; }
QPushButton:disabled, QPushButton[variant="subtle"]:disabled, QPushButton[variant="primary"]:disabled,
QPushButton[variant="disclosure"]:disabled { color: $disabled; border-color: $line; background: $rail; }
QPushButton:focus, QToolButton:focus { border-color: $accent; }
QProgressBar { background: $hover; color: $ink; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }
QProgressBar::chunk { background: $accent; border-radius: 4px; }
QSlider::groove:horizontal { background: $edge; border: none; height: 4px; border-radius: 2px; }
QSlider::sub-page:horizontal { background: $accent; border-radius: 2px; }
QSlider::handle:horizontal { background: $accent; border: 2px solid $card; width: 14px; margin: -7px 0; border-radius: 9px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle { background: $edge; border-radius: 3px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:hover { background: $disabled; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { color: $ink; background: $card; border: 1px solid $edge; padding: 4px; }
''')


class PreferencesTheme(QObject):
    """Follow OS changes unless the user chose a palette for these windows."""

    changed = Signal()

    def __init__(self, window, mode='system'):
        super().__init__(window)
        self.mode = mode
        self.colors = None
        font = QFont(window.font())
        font.setFamilies(['Segoe UI Variable', 'Segoe UI', 'Arial'])
        window.setFont(font)
        QApplication.styleHints().colorSchemeChanged.connect(self.refresh)
        self.refresh()

    def set_mode(self, mode):
        if mode not in ('system', 'light', 'dark'):
            raise ValueError('Unsupported color scheme.')
        self.mode = mode
        self.refresh()

    def refresh(self, *_):
        dark = self.mode == 'dark' or (
            self.mode == 'system' and QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)
        colors = DARK if dark else LIGHT
        if self.colors == colors:
            return
        self.colors = colors
        window = self.parent()
        window.setProperty('darkTheme', dark)
        palette = QPalette(window.palette())
        role = QPalette.ColorRole
        for key, value in ((role.Window, colors.window), (role.WindowText, colors.ink),
                           (role.Button, colors.card), (role.ButtonText, colors.ink),
                           (role.Base, colors.field), (role.Text, colors.ink),
                           (role.Highlight, colors.primary), (role.HighlightedText, '#FFFFFF'),
                           (role.Link, colors.accent_text), (role.LinkVisited, colors.accent_text),
                           (role.PlaceholderText, colors.muted)):
            palette.setColor(key, QColor(value))
        window.setPalette(palette)
        window.setStyleSheet(_RULES.substitute(vars(colors)))
        self.changed.emit()
