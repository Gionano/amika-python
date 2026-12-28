"""Presentation-only controls for reviewed local engine plans."""

from html import escape

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import (QHBoxLayout, QProgressBar, QPushButton, QTextBrowser, QVBoxLayout,
                              QWidget)

from .preferences_controls import Card, label, role, vector_icon
from .preferences_theme import DARK, LIGHT


NAMES = {'comfyui': 'ComfyUI', 'sdcpp': 'sd.cpp', 'bge': 'BGE'}
_DESCRIPTIONS = {
    'comfyui': ('Advanced image generation', 'Pembuatan gambar lanjutan'),
    'sdcpp': ('Lightweight image generation', 'Pembuatan gambar ringan'),
    'bge': ('Local semantic memory', 'Memori semantik lokal'),
}
_STATES = {
    'unknown': ('Review options', 'Tinjau opsi'),
    'unavailable': ('Unavailable', 'Belum tersedia'),
    'blocked': ('Needs attention', 'Perlu tindakan'),
    'absent': ('Not installed', 'Belum terpasang'),
    'selected': ('Ready to verify', 'Siap diverifikasi'),
    'pending': ('Interrupted', 'Terhenti'),
    'installed': ('Verified', 'Terverifikasi'),
    'failed': ('Failed', 'Gagal'),
    'paused': ('Paused', 'Dijeda'),
    'installing': ('Installing', 'Memasang'),
}
_PHASES = {
    'preparing': ('Preparing', 'Menyiapkan'),
    'downloading': ('Downloading', 'Mengunduh'),
    'verifying': ('Verifying', 'Memverifikasi'),
    'verified': ('File verified', 'Berkas terverifikasi'),
    'extracting': ('Extracting', 'Mengekstrak'),
    'publishing': ('Installing', 'Memasang'),
    'recovering': ('Recovering', 'Memulihkan'),
    'cleanup': ('Cleaning up', 'Membersihkan'),
    'complete': ('Installation verified', 'Pemasangan terverifikasi'),
    'paused': ('Paused', 'Dijeda'),
    'working': ('Checking files', 'Memeriksa berkas'),
}


def size_text(size):
    for unit, scale in (('GiB', 1024**3), ('MiB', 1024**2), ('KiB', 1024)):
        if size >= scale:
            return f'{size / scale:.1f} {unit}'
    return f'{size} B'


class EngineChoice(Card):
    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.state = 'unavailable' if engine == 'bge' else 'unknown'
        self.body.setContentsMargins(12, 8, 12, 12)
        self.body.setSpacing(3)
        self.button = QPushButton(NAMES[engine])
        self.button.setObjectName('engine_' + engine)
        self.button.setIcon(vector_icon(engine))
        self.button.setIconSize(QSize(18, 18))
        self.button.setAutoDefault(False)
        self.button.setCheckable(True)
        self.button.setProperty('variant', 'nav')
        self.description = label()
        self.state_label = label()
        self.body.addWidget(self.button)
        self.body.addWidget(self.description)
        self.body.addStretch()
        self.body.addWidget(self.state_label)
        for widget in (self.description, self.state_label):
            widget.setContentsMargins(6, 0, 4, 0)

    def render(self, language, state=None):
        i = int(language == 'id')
        if state:
            self.state = state
        self.button.setText(('BGE Memory', 'Memori BGE')[i] if self.engine == 'bge' else NAMES[self.engine])
        self.description.setText(_DESCRIPTIONS[self.engine][i])
        self.state_label.setText(_STATES[self.state][i])
        self.button.setAccessibleDescription(self.description.text() + '. ' + self.state_label.text())
        style = ('positive' if self.state == 'installed' else
                 'warning' if self.state in ('blocked', 'failed') else 'subtle')
        role(self.state_label, style)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.button.click()
        super().mouseReleaseEvent(event)


class LicenseList(QTextBrowser):
    """Only normalized review URLs are link targets. Bundled terms are literal text."""

    def __init__(self):
        super().__init__()
        self.setObjectName('licenseList')
        self.setReadOnly(True)
        self.setOpenExternalLinks(True)
        self.setFixedHeight(200)
        self._items = ()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange and getattr(self, '_items', ()):
            self._render_links()

    def render(self, items, language):
        self._items = tuple(items)
        self.setAccessibleName('Applicable licenses' if language == 'en' else 'Lisensi yang berlaku')
        self._render_links()

    def clear(self):
        self._items = ()
        super().clear()

    def _render_links(self):
        colors = DARK if self.window().property('darkTheme') else LIGHT
        self.document().setDefaultStyleSheet(f'a {{color: {colors.accent_text}}}')
        blocks = []
        for number, item in enumerate(self._items, 1):
            title = f"{number}. {escape(item['name'])}"
            if 'bundled_terms' in item:
                source = escape(item['bundled_terms']).replace('\n', '<br>')
            else:
                url = escape(item['url'], quote=True)
                source = f'<a href="{url}">{url}</a>'
            blocks.append(f'<p><b>{title}</b><br>{source}</p>')
        self.setHtml(''.join(blocks))


class TransferView(QWidget):
    def __init__(self):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 4)
        box.setSpacing(8)
        row = QHBoxLayout()
        self.phase = label(role='title')
        self.percent = label(role='section', wrap=False)
        row.addWidget(self.phase, 1)
        row.addWidget(self.percent)
        box.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setObjectName('engineProgress')
        self.bar.setTextVisible(False)
        box.addWidget(self.bar)
        self.details = label()
        box.addWidget(self.details)
        self.hide()

    def render(self, data, plan, language):
        self.setVisible(True)
        en = language == 'en'
        phase = data.get('phase')
        title = _PHASES.get(phase, _PHASES['working'])[0 if en else 1]
        current = next((item['name'] for item in plan.get('components', [])
                        if item['id'] == data.get('component_id')), None)
        self.phase.setText(f'{title} · {current}' if current else title)
        self.bar.setAccessibleName(self.phase.text())
        total = data.get('total_bytes', 0)
        done = data.get('downloaded_bytes', 0)
        complete = phase == 'complete'
        if complete:
            total = done = plan.get('download_bytes', 0)
        if total > 0 or complete:
            percent = 100 if complete else min(100, int(100 * done / total))
            self.percent.setText(f'{percent}%')
            self.bar.setRange(0, 100)
            self.bar.setValue(percent)
        else:
            self.percent.clear()
            self.bar.setRange(0, 0)
        parts = [f'{size_text(done)} / {size_text(total)}'] if total else []
        speed, eta = data.get('bytes_per_second'), data.get('eta_seconds')
        if phase == 'downloading' and speed:
            parts.append(f'{size_text(speed)}/s')
            if eta is not None:
                hours, rest = divmod(eta, 3600)
                minutes, seconds = divmod(rest, 60)
                clock = (f'{hours}:' if hours else '') + f'{minutes:02d}:{seconds:02d}'
                parts.append(f'{clock} left' if en else f'Tersisa {clock}')
        self.details.setText('    ·    '.join(parts))
        self.details.setVisible(bool(parts))
