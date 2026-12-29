"""Search the static settings vocabulary without reading editable or saved values."""

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QFrame, QLineEdit, QPushButton, QScrollArea,
                              QToolButton, QVBoxLayout, QWidget)

from amika import __version__
from .preferences_controls import Card, label, vector_icon
from .settings_forms import (PREFERENCE_LABELS, SLOT_LABELS, STEP_PREFERENCES, STEP_SLOTS,
                             VISION_CONTROL_LABELS)


# Each row supplies the title, the page introduction and additional searchable terms.
PAGES = {
    'language': (('General', 'Umum'),
                 ('Choose your language and appearance.', 'Pilih bahasa dan tampilan.'),
                 'language bahasa appearance theme tema light terang dark gelap system windows'),
    'providers': (('AI providers', 'Penyedia AI'),
                  ('Choose a connection for each task.', 'Pilih koneksi untuk setiap tugas.'),
                  'api key kunci profile profil adapter adaptor endpoint url chat model json timeout'),
    'personality': (('Personality', 'Kepribadian'),
                    ('Choose how Amika speaks to you.', 'Atur cara Amika berbicara denganmu.'),
                    'prompt guided terpandu default advanced lanjutan name nama nickname panggilan '
                    'style gaya traits sifat relationship hubungan interests hobi instructions instruksi'),
    'voice': (('Voice', 'Suara'),
              ('Control spoken replies and conversation.', 'Atur balasan suara dan percakapan.'),
              'tts playback audio pemutaran progressive speech fish elevenlabs'),
    'hearing': (('Hearing', 'Pendengaran'),
                ('Choose how Amika listens.', 'Pilih cara Amika mendengarkan.'),
                'microphone mikrofon ptt stt hands free'),
    'memory': (('Memory', 'Memori'),
               ('Manage recall and local embeddings.', 'Kelola ingatan dan embedding lokal.'),
               'embedding device perangkat cuda cpu bge'),
    'vision': (('Vision', 'Penglihatan'),
               ('Configure the camera and screen analysis.', 'Atur kamera dan analisis layar.'),
               'region area capture tangkapan advanced lanjutan continuous berkelanjutan'),
    'pap': (('Image generation', 'Pembuatan gambar'),
            ('Choose how Amika creates photos.', 'Pilih cara Amika membuat foto.'),
            'pap foto photos comfyui sd.cpp cloudflare token account akun workflow alur files '
            'berkas model reference referensi json provider preset daily limit batas harian cooldown queue lan'),
    'engines': (('Local engines', 'Mesin lokal'),
                ('Manage offline components.', 'Kelola komponen luring.'),
                'comfyui sd.cpp bge vulkan cuda storage folder license download install resume '
                'model lisensi penyimpanan unduh pasang lanjutkan offline'),
    'avatar': (('Avatar', 'Avatar'),
               ('Select Witch and configure rendering.', 'Pilih Witch dan atur perenderan.'),
               'model import impor renderer perender backend folder zip gpu cpu bank shader wings sayap core dll'),
    'desktop': (('Desktop', 'Desktop'),
                ('Manage the running companion.', 'Kelola pendamping yang sedang berjalan.'),
                'windows startup start tray position size click through pintasan posisi ukuran'),
    'privacy': (('Privacy', 'Privasi'),
                ('Choose what Amika may capture on request.', 'Pilih izin tangkapan saat diminta.'),
                'permissions izin camera kamera screen layar'),
    'updates': (('Updates', 'Pembaruan'),
                ('Manage Amika updates.', 'Kelola pembaruan Amika.'),
                'update download version changelog release notes restart perbarui unduh versi catatan rilis'),
    'about': (('About', 'Tentang'),
              ('Application information.', 'Informasi aplikasi.'), 'version versi amika prototype'),
}


def _keywords(step):
    title, description, keywords = PAGES[step]
    labels = [PREFERENCE_LABELS[key] for key in STEP_PREFERENCES.get(step, ())]
    labels += [SLOT_LABELS[key] for key in STEP_SLOTS.get(step, ())]
    if step == 'vision':
        labels += list(VISION_CONTROL_LABELS.values())
    if STEP_SLOTS.get(step):
        keywords += ' provider penyedia model parameters parameter timeout json'
    return ' '.join([*title, *description, keywords, *[word for pair in labels for word in pair]]).casefold()


class SettingsNavigation(QFrame):
    selected = Signal(str)

    def __init__(self, parent, language):
        super().__init__(parent)
        self.setObjectName('preferencesRail')
        self.setFixedWidth(220)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 20, 12, 16)
        box.setSpacing(12)
        self.title = label(role='heading')
        self.title.setContentsMargins(8, 0, 0, 4)
        box.addWidget(self.title)
        self.search = QLineEdit()
        self.search.setObjectName('settingsSearch')
        self.search.setClearButtonEnabled(True)
        self.search.setMaxLength(128)
        self.search_icon = self.search.addAction(vector_icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        box.addWidget(self.search)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel = QWidget()
        self.scroll.setWidget(panel)
        box.addWidget(self.scroll, 1)
        items = QVBoxLayout(panel)
        items.setContentsMargins(0, 0, 0, 0)
        items.setSpacing(3)
        self.buttons = {}
        self.group = QButtonGroup(self)
        self.keywords = {key: _keywords(key) for key in PAGES}
        for key in PAGES:
            button = QPushButton()
            button.setAutoDefault(False)
            button.setObjectName('category_' + key)
            button.setProperty('variant', 'nav')
            button.setIconSize(QSize(18, 18))
            button.setIcon(vector_icon(key))
            if key != 'engines':
                button.setCheckable(True)
                self.group.addButton(button)
            button.clicked.connect(lambda checked=False, name=key: self.selected.emit(name))
            self.buttons[key] = button
            items.addWidget(button)
        self.empty = label()
        self.empty.setContentsMargins(8, 8, 8, 8)
        self.empty.hide()
        items.addWidget(self.empty)
        items.addStretch()
        self.version = label(f'Amika   v{__version__}')
        self.version.setContentsMargins(8, 0, 0, 0)
        box.addWidget(self.version)
        self.shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        self.shortcut.activated.connect(self.focus_search)
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.open_first)
        self.set_language(language)

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def set_language(self, language):
        en = language == 'en'
        self.title.setText('Settings' if en else 'Pengaturan')
        self.search.setPlaceholderText('Search settings' if en else 'Cari pengaturan')
        self.search.setAccessibleName(self.search.placeholderText())
        self.empty.setText('No matching settings' if en else 'Pengaturan tidak ditemukan')
        for key, button in self.buttons.items():
            button.setText(PAGES[key][0][0 if en else 1])

    def update_icons(self, colors):
        for key, button in self.buttons.items():
            button.setIcon(vector_icon(key, colors.accent_text if button.isChecked() else colors.muted))
        self.search_icon.setIcon(vector_icon('search', colors.muted))

    def filter(self, query):
        words = query.casefold().split()
        for key, button in self.buttons.items():
            button.setVisible(all(word in self.keywords[key] for word in words))
        self.empty.setVisible(all(button.isHidden() for button in self.buttons.values()))
        self.scroll.verticalScrollBar().setValue(0)

    def open_first(self):
        for button in self.buttons.values():
            if not button.isHidden():
                button.click()
                break

    def activate(self, key):
        button = self.buttons[key]
        if button.isHidden():
            self.search.clear()
        button.setChecked(True)
        self.scroll.ensureWidgetVisible(button, 0, 4)


class InformationPage(QWidget):
    """Show application facts or reuse the live tray actions and their ownership checks."""

    def __init__(self, name, host, language):
        super().__init__()
        self.name = name
        self.host = host
        self.tray = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 8)
        card = Card()
        layout.addWidget(card)
        self.title = label(role='title')
        self.note = label()
        card.body.addWidget(self.title)
        card.body.addWidget(self.note)
        if name == 'desktop':
            tray = getattr(host, 'tray', None)
            avatar = getattr(tray, 'avatar_actions', None)
            actions = [getattr(avatar, key, None) for key in
                       ('show_desktop', 'visibility', 'edit', 'click_through', 'reset')]
            actions.append(getattr(getattr(tray, 'startup_action', None), 'action', None))
            for action in actions:
                if action is not None:
                    self.tray = tray
                    button = QToolButton()
                    button.setDefaultAction(action)
                    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
                    card.body.addWidget(button)
        layout.addStretch()
        self.set_language(language)

    def set_language(self, language):
        en = language == 'en'
        if self.name == 'about':
            self.title.setText(f'Amika  {__version__}')
            self.note.setText('Native Windows companion · Python and Qt' if en else
                              'Pendamping Windows native · Python dan Qt')
        else:
            self.title.setText('Desktop controls' if en else 'Kontrol desktop')
            if self.tray is not None:
                self.note.setText('Changes take effect immediately.' if en else 'Perubahan langsung berlaku.')
            else:
                self.note.setText('Open Settings from the running companion to change avatar placement, click-through and available Windows startup options.' if en else
                                  'Buka Pengaturan dari pendamping yang berjalan untuk mengatur posisi avatar, tembus klik dan opsi mulai bersama Windows yang tersedia.')
