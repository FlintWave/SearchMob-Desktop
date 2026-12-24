"""Tabbed settings dialog mirroring the Android `SettingsScreen`.

Sections per the original spec: Appearance, Search engines, BYO API keys, Search history,
Suggestions, Updates, Network, Device setup. All toggles persist to `JsonPreferencesStore`
immediately on change so an Apply / OK button is unnecessary. The BYO keys go to the encrypted
vault. The network toggle gate-keeps behind the same warning text the Android dialog uses.
"""

from __future__ import annotations

import os
import secrets
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from searchmob_desktop.data import (
    ZERO_KNOWLEDGE_UNRECOVERABLE_WARNING,
    BootstrapMetadataStore,
    EncryptedPreferences,
    HistoryStore,
    StorageBootstrap,
    WrapMode,
)
from searchmob_desktop.data.api_keys import BRAVE_KEY, KAGI_KEY, MOJEEK_KEY
from searchmob_desktop.data.crypto.keyring_kek import KeyringKekStore
from searchmob_desktop.data.crypto.wrap import KeyringDekWrapper
from searchmob_desktop.data.personalization_store import (
    load_personalization,
    save_personalization,
)
from searchmob_desktop.data.ranking_store import load_ranking_rules, save_ranking_rules
from searchmob_desktop.engines.local_llm import LlmBackend, detect_backends
from searchmob_desktop.engines.rank import (
    RankingRules,
    parse_goggles,
)
from searchmob_desktop.engines.rank.personalize import from_json as personalization_from_json
from searchmob_desktop.engines.rank.personalize import reset as reset_personalization
from searchmob_desktop.engines.rank.personalize import to_json as personalization_to_json
from searchmob_desktop.gui.browser_setup_dialog import BrowserSetupDialog
from searchmob_desktop.gui.engines_catalog import ENGINE_CATALOG, is_engine_enabled
from searchmob_desktop.gui.language import apply_language
from searchmob_desktop.gui.theme import (
    DARK,
    DARK_THEME_IDS,
    FONT_STEP_PT,
    LIGHT,
    LIGHT_THEME_IDS,
    MAX_FONT_PT,
    MIN_FONT_PT,
    SYSTEM,
    THEMES,
    clamp_font_pt,
)
from searchmob_desktop.gui.workers import AsyncWorker
from searchmob_desktop.i18n import SUPPORTED_LOCALES, normalize_tag, tr, trn
from searchmob_desktop.prefs import JsonPreferencesStore, UserPreferences
from searchmob_desktop.update import (
    RELEASES_PAGE_URL,
    UpdateInfo,
    VersionTag,
    fetch_latest,
    make_update_client,
    reconcile_pending_update,
)
from searchmob_desktop.version import __version__

if TYPE_CHECKING:
    from searchmob_desktop.gui.server_controller import LocalServerController

NETWORK_WARNING = (
    "Only use this on protected networks shared with people and machines you know and trust, "
    "such as a Tailscale network. Never enable it on open or public Wi-Fi, like hotel or "
    "coffee-shop networks. SearchMob has no password, so anyone who can reach this computer "
    "on the network can run searches through it."
)

# Encrypted prefs keys for the BYO API keys come from `data.api_keys` so the write side here and
# the read side in the engine builders never drift. Local aliases keep the call sites terse.
_BRAVE_KEY = BRAVE_KEY
_MOJEEK_KEY = MOJEEK_KEY
_KAGI_KEY = KAGI_KEY

# Maps a key-requiring engine's catalog id to its encrypted-vault key, so the Search engines page
# can render and wire each engine's inline API-key field generically (and so the save/clear path
# updates the right engine's status rather than guessing from the key alone).
_ENGINE_VAULT_KEYS: dict[str, str] = {
    "brave": _BRAVE_KEY,
    "mojeek-api": _MOJEEK_KEY,
    "kagi-api": _KAGI_KEY,
}

# Upper bound on imported goggle / ranking-rules files. These are tiny in practice; the cap stops a
# multi-GB file (malicious "community goggle" or a mistaken pick) from being read fully into memory.
_MAX_IMPORT_BYTES = 4 * 1024 * 1024

# The Local AI model dropdown stores each item's (base_url, model) as a single string keyed by this
# separator. A string is used instead of a tuple because QComboBox.findData matches strings reliably
# but not Python tuples. The separator is a control char that never appears in a URL or model id.
_LLM_KEY_SEP = "\x1f"


def _llm_key(base_url: str, model: str) -> str:
    """Pack a (base_url, model) pair into the dropdown's string item-data key."""
    return f"{base_url}{_LLM_KEY_SEP}{model}"


def _parse_llm_key(data: object) -> tuple[str, str] | None:
    """Unpack a dropdown key back into (base_url, model), or None for the "Off" entry / bad data."""
    if isinstance(data, str) and _LLM_KEY_SEP in data:
        base_url, model = data.split(_LLM_KEY_SEP, 1)
        if base_url and model:
            return base_url, model
    return None


def _vault_prefs_path(metadata_store: BootstrapMetadataStore) -> Path:
    """Companion file location for the encrypted prefs blob.

    Lives next to the vault metadata so the whole encrypted set is co-located. Matches the
    Android approach of putting both files under the same data dir.
    """
    return metadata_store.path.parent / "encrypted_prefs.bin"


class SettingsDialog(QDialog):
    """The settings dialog. Owns its own `StorageBootstrap` so the lock state survives a re-open."""

    themeChanged = Signal(str)
    historyCleared = Signal()
    rulesChanged = Signal()
    # The update check or automatic-install switch changed (a staged update may need dropping).
    updateSettingsChanged = Signal()

    def __init__(
        self,
        prefs_store: JsonPreferencesStore,
        server_controller: LocalServerController | None = None,
        history_store: HistoryStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Settings"))
        self.setModal(True)
        # Constrain the window to a 4:3 aspect ratio: open at 4:3 and keep height locked to 3/4 of
        # the width as the user resizes (see resizeEvent). The guard flag prevents the resize we
        # make inside resizeEvent from recursing.
        self._adjusting_aspect = False
        self.setMinimumSize(640, 480)  # 4:3
        self.resize(800, 600)  # 4:3

        self._prefs_store = prefs_store
        self._server_controller = server_controller
        self._history_store = history_store
        self._storage: StorageBootstrap | None = None
        self._pool = QThreadPool.globalInstance()

        self._prefs = prefs_store.load()
        # Working copy of the personalization rules; each edit persists to the vault and emits
        # `rulesChanged` so the main window re-ranks the current results live.
        self._ranking = load_ranking_rules()

        outer = QVBoxLayout(self)

        # Left-hand navigation column + stacked pages, instead of a row of top tabs: the section
        # list reads top-to-bottom and leaves the full width for each page's controls. The API keys
        # now live inline on the Search engines page (one field per engine), so there is no separate
        # "API keys" section here. `pages` is the single source of order for both the nav and stack.
        pages: list[tuple[str, QWidget]] = [
            (tr("Appearance"), self._build_appearance_tab()),
            (tr("Search engines"), self._build_engines_tab()),
            (tr("Result ranking"), self._build_ranking_tab()),
            (tr("Local AI"), self._build_local_ai_tab()),
            (tr("AI access"), self._build_ai_access_tab()),
            (tr("Search history"), self._build_history_tab()),
            (tr("Suggestions"), self._build_suggestions_tab()),
            (tr("Updates"), self._build_updates_tab()),
            (tr("Network"), self._build_network_tab()),
            (tr("Device setup"), self._build_device_tab()),
        ]
        self._local_ai_tab_index = [title for title, _ in pages].index(tr("Local AI"))

        self._nav = QListWidget()
        self._nav.setObjectName("settingsNav")
        self._nav.setFixedWidth(168)
        self._stack = QStackedWidget()
        for title, widget in pages:
            self._nav.addItem(title)
            self._stack.addWidget(widget)
        # Detect local models the first time the user opens the Local AI page (not on every dialog
        # construction, which would probe loopback during unrelated settings work and in tests).
        self._nav.currentRowChanged.connect(self._on_nav_changed)
        self._nav.setCurrentRow(0)

        body = QHBoxLayout()
        body.addWidget(self._nav)
        body.addWidget(self._stack, stretch=1)
        outer.addLayout(body)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.accept)
        bottom.addWidget(close)
        outer.addLayout(bottom)

    # --- Persistence helper ------------------------------------------------------------------

    def resizeEvent(self, event):  # type: ignore[no-untyped-def]
        # Lock the window to 4:3: after any resize, snap the height to 3/4 of the current width. The
        # reentrancy guard stops the resize() below from triggering this handler again in a loop.
        super().resizeEvent(event)
        if self._adjusting_aspect:
            return
        width = self.width()
        target_height = round(width * 3 / 4)
        if abs(target_height - self.height()) > 1:
            self._adjusting_aspect = True
            try:
                self.resize(width, target_height)
            finally:
                self._adjusting_aspect = False

    def _save(self, new_prefs: UserPreferences) -> None:
        self._prefs = new_prefs
        try:
            self._prefs_store.save(new_prefs)
        except OSError as exc:
            QMessageBox.warning(self, tr("Could not save settings"), str(exc))

    # --- Appearance --------------------------------------------------------------------------

    def _build_appearance_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # UI language: the whole interface switches live. An empty saved value means "follow the OS
        # locale"; the first entry maps to that, then each shipped language by its own endonym.
        layout.addWidget(QLabel(tr("Language")))
        lang_combo = QComboBox()
        lang_combo.addItem(tr("Follow system language"), "")
        for loc in SUPPORTED_LOCALES:
            lang_combo.addItem(loc.native_name, loc.tag)
        saved_lang = self._prefs.language
        lang_combo.setCurrentIndex(max(0, lang_combo.findData(saved_lang)))

        def _on_language(index: int) -> None:
            tag = lang_combo.itemData(index)
            if not isinstance(tag, str):
                return
            self._save(replace(self._prefs, language=tag))
            # Apply immediately: empty => follow OS now; otherwise the chosen locale. The whole
            # shell (and this dialog, behind any modal) retranslates via the language bridge.
            from searchmob_desktop.i18n import resolve_os_locale

            app = QApplication.instance()
            if isinstance(app, QApplication):
                apply_language(app, normalize_tag(tag) if tag else resolve_os_locale())

        lang_combo.currentIndexChanged.connect(_on_language)
        lang_row = QHBoxLayout()
        lang_row.addWidget(lang_combo, 1)
        layout.addLayout(lang_row)

        layout.addWidget(QLabel(tr("Theme")))

        group = QButtonGroup(tab)
        radios = [
            (LIGHT, QRadioButton(tr("Light"))),
            (DARK, QRadioButton(tr("Dark"))),
            (SYSTEM, QRadioButton(tr("Follow system"))),
        ]
        current = self._prefs.theme
        for value, radio in radios:
            radio.setChecked(value == current)
            group.addButton(radio)
            layout.addWidget(radio)

        def _on_mode_changed() -> None:
            for value, radio in radios:
                if radio.isChecked():
                    self._save(replace(self._prefs, theme=value))
                    self.themeChanged.emit(value)
                    return

        for _, radio in radios:
            radio.toggled.connect(_on_mode_changed)

        # Named-theme pickers: which theme fills the light slot and which fills the dark slot. The
        # mode radios above choose between them; the quick toolbar toggle swaps the same two.
        light_combo = QComboBox()
        for theme_id in LIGHT_THEME_IDS:
            light_combo.addItem(THEMES[theme_id].name, theme_id)
        light_combo.setCurrentIndex(max(0, light_combo.findData(self._prefs.light_theme)))
        dark_combo = QComboBox()
        for theme_id in DARK_THEME_IDS:
            dark_combo.addItem(THEMES[theme_id].name, theme_id)
        dark_combo.setCurrentIndex(max(0, dark_combo.findData(self._prefs.dark_theme)))

        def _on_light_theme(index: int) -> None:
            theme_id = light_combo.itemData(index)
            if isinstance(theme_id, str):
                self._save(replace(self._prefs, light_theme=theme_id))
                self.themeChanged.emit(self._prefs.theme)

        def _on_dark_theme(index: int) -> None:
            theme_id = dark_combo.itemData(index)
            if isinstance(theme_id, str):
                self._save(replace(self._prefs, dark_theme=theme_id))
                self.themeChanged.emit(self._prefs.theme)

        light_combo.currentIndexChanged.connect(_on_light_theme)
        dark_combo.currentIndexChanged.connect(_on_dark_theme)

        light_row = QHBoxLayout()
        light_row.addWidget(QLabel(tr("Light theme")))
        light_row.addWidget(light_combo, 1)
        layout.addLayout(light_row)
        dark_row = QHBoxLayout()
        dark_row.addWidget(QLabel(tr("Dark theme")))
        dark_row.addWidget(dark_combo, 1)
        layout.addLayout(dark_row)

        # Text size: a comfortable 12pt base stepped by 2pt; leans larger rather than cramped.
        layout.addWidget(QLabel(tr("Text size")))
        size_row = QHBoxLayout()
        smaller = QPushButton(tr("A-"))
        larger = QPushButton(tr("A+"))
        size_label = QLabel()

        def _refresh_size() -> None:
            pt = clamp_font_pt(self._prefs.font_point_size)
            size_label.setText(tr("{pt} pt", pt=pt))
            smaller.setEnabled(pt > MIN_FONT_PT)
            larger.setEnabled(pt < MAX_FONT_PT)

        def _step_size(delta: int) -> None:
            pt = clamp_font_pt(self._prefs.font_point_size + delta)
            if pt == self._prefs.font_point_size:
                return
            self._save(replace(self._prefs, font_point_size=pt))
            _refresh_size()
            self.themeChanged.emit(self._prefs.theme)

        smaller.clicked.connect(lambda: _step_size(-FONT_STEP_PT))
        larger.clicked.connect(lambda: _step_size(FONT_STEP_PT))
        _refresh_size()
        size_row.addWidget(smaller)
        size_row.addWidget(size_label)
        size_row.addWidget(larger)
        size_row.addStretch(1)
        layout.addLayout(size_row)

        layout.addStretch(1)
        return tab

    # --- Engines -----------------------------------------------------------------------------

    def _build_engines_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            tr(
                "Pick which engines run on every search. The free engines are on by default. "
                "An engine marked API needs a key: check it, then enter the key in the field "
                "that appears. Keys are stored in your encrypted vault and never written in "
                "plain text."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        existing = dict(self._prefs.engine_enabled) if self._prefs.engine_enabled else {}
        # Per-engine inline key widgets, so save/clear can target the right field/status.
        self._key_inputs: dict[str, QLineEdit] = {}
        self._key_status: dict[str, QLabel] = {}

        for entry in ENGINE_CATALOG:
            layout.addWidget(self._build_engine_row(entry.id, entry.display_name, existing))

        note = QLabel(
            tr(
                "Engine changes apply to the next search; restart the local server (if running) "
                "to pick up the new list there too. The CLI also reads SEARCHMOB_BRAVE_API_KEY, "
                "SEARCHMOB_MOJEEK_API_KEY, and SEARCHMOB_KAGI_API_KEY from the environment. "
                "Note: Brave's API terms prohibit storing results, so enabling history with a "
                "Brave key may save Brave results locally, which is your responsibility under "
                "Brave's terms."
            )
        )
        note.setWordWrap(True)
        note.setProperty("role", "muted")
        layout.addWidget(note)
        layout.addStretch(1)
        return tab

    def _build_engine_row(
        self, engine_id: str, display_name: str, existing: dict[str, bool]
    ) -> QWidget:
        """One engine: a checkbox, plus (for key-requiring engines) an inline key field below it.

        The key field and its buttons are grayed out until the engine is checked, so the only way to
        type a key is to first enable the engine it belongs to.
        """
        row = QWidget()
        col = QVBoxLayout(row)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)

        vault_key = _ENGINE_VAULT_KEYS.get(engine_id)
        checked = is_engine_enabled(engine_id, existing)
        cb = QCheckBox(display_name)
        cb.setChecked(checked)
        col.addWidget(cb)

        if vault_key is None:
            cb.toggled.connect(lambda on: self._persist_engine_enabled(engine_id, on))
            return row

        key_row = QHBoxLayout()
        key_row.setContentsMargins(24, 0, 0, 0)  # indent under the checkbox
        key_input = QLineEdit()
        key_input.setEchoMode(QLineEdit.EchoMode.Password)
        key_input.setPlaceholderText(tr("API key"))
        key_input.setAccessibleName(tr("{name} key", name=display_name))
        save_btn = QPushButton(tr("Save"))
        clear_btn = QPushButton(tr("Clear"))
        save_btn.clicked.connect(lambda: self._save_api_key(vault_key, key_input))
        clear_btn.clicked.connect(lambda: self._clear_api_key(vault_key, key_input))
        status = QLabel("")
        status.setProperty("role", "muted")
        key_row.addWidget(key_input, stretch=1)
        key_row.addWidget(save_btn)
        key_row.addWidget(clear_btn)
        key_row.addWidget(status)
        col.addLayout(key_row)

        self._key_inputs[vault_key] = key_input
        self._key_status[vault_key] = status

        controls = (key_input, save_btn, clear_btn, status)
        for w in controls:
            w.setEnabled(checked)

        def _on_toggled(on: bool) -> None:
            self._persist_engine_enabled(engine_id, on)
            for widget in controls:
                widget.setEnabled(on)

        cb.toggled.connect(_on_toggled)
        return row

    def _persist_engine_enabled(self, engine_id: str, enabled: bool) -> None:
        current = dict(self._prefs.engine_enabled) if self._prefs.engine_enabled else {}
        current[engine_id] = enabled
        self._save(replace(self._prefs, engine_enabled=current))

    # --- Result ranking ----------------------------------------------------------------------

    def _build_ranking_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(
            QLabel(
                tr(
                    "Personalize results locally. Block / lower / raise / pin a domain by "
                    "right-clicking a result; pick a scope to focus results on a set of sites; "
                    "or import goggles (Brave Goggles format). Rules are stored in your "
                    "encrypted vault and applied on this device only."
                )
            )
        )

        self._personalize_check = QCheckBox(
            tr("Learn from my clicks to personalize ranking (recommended)")
        )
        self._personalize_check.setChecked(self._prefs.personalization_enabled)
        self._personalize_check.toggled.connect(self._on_personalization_toggled)
        layout.addWidget(self._personalize_check)
        personalize_help = QLabel(
            tr(
                "Quietly moves the sites you tend to click higher, and gets better the more you "
                "search. The learned model is encrypted in your vault, never leaves this device, "
                "and is never trained by other people on your network. Export it to back it up "
                "or move it to another device, or reset it any time."
            )
        )
        personalize_help.setWordWrap(True)
        personalize_help.setProperty("role", "muted")
        layout.addWidget(personalize_help)
        personalize_btns = QHBoxLayout()
        export_model_btn = QPushButton(tr("Export model..."))
        export_model_btn.clicked.connect(self._on_export_personalization)
        import_model_btn = QPushButton(tr("Import model..."))
        import_model_btn.clicked.connect(self._on_import_personalization)
        reset_model_btn = QPushButton(tr("Reset"))
        reset_model_btn.clicked.connect(self._on_reset_personalization)
        personalize_btns.addWidget(export_model_btn)
        personalize_btns.addWidget(import_model_btn)
        personalize_btns.addWidget(reset_model_btn)
        personalize_btns.addStretch(1)
        layout.addLayout(personalize_btns)

        slop_row = QHBoxLayout()
        slop_row.addWidget(QLabel(tr("Filter AI-generated / low-quality sites:")))
        self._slop_combo = QComboBox()
        for label, value in (
            (tr("Downrank"), "downrank"),
            (tr("Hide"), "hide"),
            (tr("Off"), "off"),
        ):
            self._slop_combo.addItem(label, value)
        self._slop_combo.setCurrentIndex(
            max(0, self._slop_combo.findData(self._prefs.ai_slop_mode))
        )
        self._slop_combo.currentIndexChanged.connect(self._on_slop_changed)
        slop_row.addWidget(self._slop_combo, stretch=1)
        layout.addLayout(slop_row)
        slop_help = QLabel(
            tr(
                "On by default. Downrank pushes known AI content farms and low-quality sites "
                "below other results; Hide removes them. The bundled list is applied on your "
                "device - your query never leaves it for filtering - and your own domain rules "
                "above always win."
            )
        )
        slop_help.setWordWrap(True)
        slop_help.setProperty("role", "muted")
        layout.addWidget(slop_help)

        lens_row = QHBoxLayout()
        lens_row.addWidget(QLabel(tr("Active scope:")))
        self._lens_combo = QComboBox()
        self._lens_combo.currentIndexChanged.connect(self._on_lens_selected)
        lens_row.addWidget(self._lens_combo, stretch=1)
        layout.addLayout(lens_row)

        layout.addWidget(QLabel(tr("Domain rules")))
        self._rules_list = QListWidget()
        self._rule_domains: list[str] = []
        layout.addWidget(self._rules_list, stretch=1)
        rules_btns = QHBoxLayout()
        remove_btn = QPushButton(tr("Remove selected"))
        remove_btn.clicked.connect(self._on_remove_domain_rule)
        clear_rules_btn = QPushButton(tr("Clear all domain rules"))
        clear_rules_btn.clicked.connect(self._on_clear_domain_rules)
        rules_btns.addWidget(remove_btn)
        rules_btns.addWidget(clear_rules_btn)
        rules_btns.addStretch(1)
        layout.addLayout(rules_btns)

        self._goggle_status = QLabel()
        self._goggle_status.setProperty("role", "muted")
        layout.addWidget(self._goggle_status)
        self._goggle_text = QPlainTextEdit()
        self._goggle_text.setPlaceholderText(
            tr("Paste goggle rules, e.g.  $discard,site=example.com  or  $boost,site=dev.to")
        )
        self._goggle_text.setFixedHeight(72)
        layout.addWidget(self._goggle_text)
        goggle_btns = QHBoxLayout()
        import_paste_btn = QPushButton(tr("Import pasted goggles"))
        import_paste_btn.clicked.connect(self._on_import_goggles_pasted)
        import_file_btn = QPushButton(tr("Import goggles file..."))
        import_file_btn.clicked.connect(self._on_import_goggles_file)
        clear_goggles_btn = QPushButton(tr("Clear goggles"))
        clear_goggles_btn.clicked.connect(self._on_clear_goggles)
        goggle_btns.addWidget(import_paste_btn)
        goggle_btns.addWidget(import_file_btn)
        goggle_btns.addWidget(clear_goggles_btn)
        goggle_btns.addStretch(1)
        layout.addLayout(goggle_btns)

        io_row = QHBoxLayout()
        export_btn = QPushButton(tr("Export rules..."))
        export_btn.clicked.connect(self._on_export_rules)
        import_btn = QPushButton(tr("Import rules..."))
        import_btn.clicked.connect(self._on_import_rules)
        io_row.addWidget(export_btn)
        io_row.addWidget(import_btn)
        io_row.addStretch(1)
        layout.addLayout(io_row)

        self._refresh_ranking_widgets()
        return tab

    def _save_ranking(self, rules: RankingRules) -> None:
        if not save_ranking_rules(rules):
            QMessageBox.warning(
                self,
                tr("Could not save ranking rules"),
                tr(
                    "The encrypted vault is unavailable, so the rules could not be saved. "
                    "Enable search history or save an API key first to initialize the vault."
                ),
            )
            return
        self._ranking = rules
        self.rulesChanged.emit()
        self._refresh_ranking_widgets()

    def _refresh_ranking_widgets(self) -> None:
        self._lens_combo.blockSignals(True)
        self._lens_combo.clear()
        self._lens_combo.addItem(tr("None"))
        names = [lens.name for lens in self._ranking.lenses]
        for name in names:
            self._lens_combo.addItem(name)
        active = self._ranking.active_lens
        self._lens_combo.setCurrentIndex(names.index(active) + 1 if active in names else 0)
        self._lens_combo.blockSignals(False)

        self._rules_list.clear()
        self._rule_domains = []
        for domain, rule in sorted(self._ranking.domain_rules.items()):
            self._rules_list.addItem(tr("{domain}  -  {rule}", domain=domain, rule=rule.value))
            self._rule_domains.append(domain)

        count = len(self._ranking.goggles)
        self._goggle_status.setText(
            trn(count, "{n} goggle rule imported.", "{n} goggle rules imported.")
            if count
            else tr("No goggles imported.")
        )

    def _on_lens_selected(self, index: int) -> None:
        name = None if index <= 0 else self._lens_combo.currentText()
        self._save_ranking(replace(self._ranking, active_lens=name))

    def _on_slop_changed(self) -> None:
        """AI-slop filter mode changed: persist it and re-rank the current results live."""
        self._save(replace(self._prefs, ai_slop_mode=str(self._slop_combo.currentData())))
        self.rulesChanged.emit()

    def _on_remove_domain_rule(self) -> None:
        row = self._rules_list.currentRow()
        if 0 <= row < len(self._rule_domains):
            self._save_ranking(self._ranking.without_domain_rule(self._rule_domains[row]))

    def _on_clear_domain_rules(self) -> None:
        self._save_ranking(replace(self._ranking, domain_rules={}))

    def _on_import_goggles_pasted(self) -> None:
        self._import_goggles(self._goggle_text.toPlainText())
        self._goggle_text.clear()

    def _on_import_goggles_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("Import goggles"),
            "",
            "Goggle files (*.goggle *.txt);;All files (*)",
        )
        if not path:
            return
        text = self._read_capped_text(path)
        if text is None:
            return
        self._import_goggles(text)

    def _import_goggles(self, text: str) -> None:
        parsed = parse_goggles(text)
        if not parsed:
            QMessageBox.information(
                self,
                tr("No goggle rules"),
                tr("Nothing recognizable to import from that text."),
            )
            return
        self._save_ranking(replace(self._ranking, goggles=self._ranking.goggles + tuple(parsed)))
        QMessageBox.information(
            self,
            tr("Goggles imported"),
            trn(len(parsed), "Imported {n} rule.", "Imported {n} rules."),
        )

    def _on_clear_goggles(self) -> None:
        self._save_ranking(replace(self._ranking, goggles=()))

    def _on_export_rules(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("Export ranking rules"),
            "searchmob-ranking.json",
            "JSON files (*.json)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._ranking.to_json())
        except OSError as exc:
            QMessageBox.warning(self, tr("Export failed"), str(exc))
            return
        QMessageBox.information(self, tr("Rules exported"), tr("Your ranking rules were exported."))

    def _on_import_rules(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("Import ranking rules"),
            "",
            "JSON files (*.json);;All files (*)",
        )
        if not path:
            return
        text = self._read_capped_text(path)
        if text is None:
            return
        self._save_ranking(RankingRules.from_json(text))
        QMessageBox.information(self, tr("Rules imported"), tr("Your ranking rules were imported."))

    # --- Click personalization ---------------------------------------------------------------

    def _on_personalization_toggled(self, checked: bool) -> None:
        """Enable/disable learning from clicks; the main window picks it up when Settings closes."""
        self._save(replace(self._prefs, personalization_enabled=checked))

    def _on_export_personalization(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("Export personalization"),
            "searchmob-personalization.json",
            "JSON files (*.json)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(personalization_to_json(load_personalization()))
        except OSError as exc:
            QMessageBox.warning(self, tr("Export failed"), str(exc))
            return
        QMessageBox.information(
            self,
            tr("Personalization exported"),
            tr("Your learned ranking model was exported."),
        )

    def _on_import_personalization(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("Import personalization"),
            "",
            "JSON files (*.json);;All files (*)",
        )
        if not path:
            return
        text = self._read_capped_text(path)
        if text is None:
            return
        if not save_personalization(personalization_from_json(text)):
            self._warn_vault_unavailable()
            return
        QMessageBox.information(
            self,
            tr("Personalization imported"),
            tr("Your learned ranking model was imported."),
        )

    def _on_reset_personalization(self) -> None:
        confirm = QMessageBox.question(
            self,
            tr("Reset personalization"),
            tr(
                "Forget everything SearchMob has learned from your clicks? "
                "Your ranking rules and scopes are not affected."
            ),
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        if not save_personalization(reset_personalization(load_personalization())):
            self._warn_vault_unavailable()
            return
        QMessageBox.information(
            self,
            tr("Personalization reset"),
            tr("SearchMob forgot what it had learned from your clicks."),
        )

    def _warn_vault_unavailable(self) -> None:
        QMessageBox.warning(
            self,
            tr("Vault unavailable"),
            tr(
                "The encrypted vault is unavailable, so the personalization model could not be "
                "saved. Enable search history or save an API key first to initialize the vault."
            ),
        )

    def _read_capped_text(self, path: str) -> str | None:
        """Read a small import file, rejecting anything over the size cap. Warns on failure."""
        try:
            if os.path.getsize(path) > _MAX_IMPORT_BYTES:
                QMessageBox.warning(
                    self,
                    tr("File too large"),
                    tr("That file is too large to import (limit 4 MiB)."),
                )
                return None
            with open(path, encoding="utf-8") as fh:
                return fh.read(_MAX_IMPORT_BYTES + 1)
        except OSError as exc:
            QMessageBox.warning(self, tr("Import failed"), str(exc))
            return None

    # --- API keys (rendered inline on the Search engines page) -------------------------------

    def _ensure_storage(self) -> StorageBootstrap | None:
        """Build (and bootstrap on first use) the vault. Returns `None` on failure.

        First-call: if no metadata file exists, do `first_run()` to initialize OS-keyring mode.
        Subsequent calls reuse the same `StorageBootstrap` instance so the unlocked DEK persists.
        """
        if self._storage is not None:
            return self._storage
        try:
            metadata_store = BootstrapMetadataStore()
            fallback_path = metadata_store.path.parent / "keyring-fallback.kek"
            kek_store = KeyringKekStore(fallback_file_path=fallback_path)
            wrapper = KeyringDekWrapper(kek_store)
            storage = StorageBootstrap(
                metadata_store=metadata_store,
                keyring_wrapper=wrapper,
                keyring_clearer=kek_store.clear,
            )
            if storage.mode is None:
                storage.first_run()
            elif storage.mode == WrapMode.OS and not storage.is_unlocked:
                storage.unlock_keyring()
            self._storage = storage
        except Exception as exc:
            QMessageBox.warning(self, tr("Vault unavailable"), str(exc))
            return None
        return self._storage

    def _vault_prefs(self) -> EncryptedPreferences | None:
        storage = self._ensure_storage()
        if storage is None or not storage.is_unlocked:
            if storage is not None and storage.mode == WrapMode.PASSPHRASE:
                QMessageBox.information(
                    self,
                    tr("Vault locked"),
                    tr(
                        "Your vault is in zero-knowledge mode. Unlock it from the CLI "
                        "(searchmob-desktop vault unlock) before saving keys here."
                    ),
                )
            return None
        prefs_file = _vault_prefs_path(storage.metadata_store)
        return EncryptedPreferences(prefs_file, dek_provider=storage.dek_provider())

    def _set_key_status(self, key: str, text: str) -> None:
        """Update the inline status label next to an engine's key field, if it exists."""
        label = self._key_status.get(key)
        if label is not None:
            label.setText(text)

    def _save_api_key(self, key: str, input_widget: QLineEdit) -> None:
        value = input_widget.text().strip()
        if not value:
            return
        ep = self._vault_prefs()
        if ep is None:
            return
        try:
            ep.put(key, value)
        except OSError as exc:
            QMessageBox.warning(self, tr("Could not save key"), str(exc))
            return
        input_widget.clear()
        self._set_key_status(key, tr("Key saved."))

    def _clear_api_key(self, key: str, input_widget: QLineEdit) -> None:
        ep = self._vault_prefs()
        if ep is None:
            return
        try:
            ep.remove(key)
        except OSError as exc:
            QMessageBox.warning(self, tr("Could not clear key"), str(exc))
            return
        input_widget.clear()
        self._set_key_status(key, tr("Key cleared."))

    # --- Local AI ----------------------------------------------------------------------------

    def _build_local_ai_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        intro = QLabel(
            tr(
                "Show a short answer above results, generated by a language model running on "
                "this computer. It uses only your search results and never leaves your device. "
                "Pick a model below to turn it on (you need Ollama on port 11434 or LM Studio "
                "on port 1234). A large model can take a while to answer the first time."
            )
        )
        intro.setWordWrap(True)
        intro.setProperty("role", "muted")
        layout.addWidget(intro)

        # One control does both jobs: the Model dropdown lists "Off" plus every model found on this
        # machine. Pick a model to turn the answer box on; pick "Off" to turn it off. There is no
        # separate enable step, so a chosen model is never silently inert.
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel(tr("Model:")))
        self._llm_combo = QComboBox()
        self._llm_combo.currentIndexChanged.connect(self._on_llm_selection_changed)
        model_row.addWidget(self._llm_combo, stretch=1)
        self._detect_btn = QPushButton(tr("Rescan"))
        self._detect_btn.clicked.connect(self._on_detect_models)
        model_row.addWidget(self._detect_btn)
        layout.addLayout(model_row)

        self._llm_status = QLabel("")
        self._llm_status.setWordWrap(True)
        self._llm_status.setProperty("role", "muted")
        layout.addWidget(self._llm_status)
        layout.addStretch(1)

        # Populate immediately with what we already know (Off + the saved model, if any) so the box
        # is never blank, then detect the live list the first time this tab is shown.
        self._llm_detected_once = False
        self._populate_llm_combo([])
        return tab

    def _populate_llm_combo(self, backends: list[LlmBackend]) -> None:
        """Fill the Model dropdown with "Off" plus every detected model, selecting the saved one.

        The saved model is kept in the list even when no server currently reports it (e.g. the
        server is briefly down), so the user's choice does not vanish. Signals are blocked while
        rebuilding so repopulating never spuriously flips the enabled state.
        """
        # Each model item stores a string key "base_url\x1fmodel" (not a tuple): findData matches
        # strings reliably but not Python tuples, so the string key is what lets the saved model be
        # re-selected. "Off" stores an empty string.
        models: list[tuple[str, str]] = []  # (key, display)
        for backend in backends:
            for model in backend.models:
                models.append(
                    (
                        _llm_key(backend.base_url, model),
                        tr("{backend} — {model}", backend=backend.name, model=model),
                    )
                )
        saved_key = _llm_key(self._prefs.llm_base_url, self._prefs.llm_model)
        if self._prefs.llm_model and not any(key == saved_key for key, _ in models):
            models.insert(0, (saved_key, tr("{model} (saved)", model=self._prefs.llm_model)))

        self._llm_combo.blockSignals(True)
        self._llm_combo.clear()
        self._llm_combo.addItem(tr("Off (no AI answer)"), "")
        for key, display in models:
            self._llm_combo.addItem(display, key)
        # Select the saved model only if the feature is on; otherwise rest on "Off".
        target = self._llm_combo.findData(saved_key) if self._prefs.llm_enabled else -1
        self._llm_combo.setCurrentIndex(target if target >= 0 else 0)
        self._llm_combo.blockSignals(False)

    def _on_nav_changed(self, index: int) -> None:
        if index < 0:
            return
        self._stack.setCurrentIndex(index)
        if index == self._local_ai_tab_index:
            self.maybe_detect_local_models()

    def maybe_detect_local_models(self) -> None:
        """Detect models the first time the Local AI tab is shown (called from the tab switcher)."""
        if not self._llm_detected_once:
            self._llm_detected_once = True
            self._on_detect_models()

    def _on_detect_models(self) -> None:
        self._detect_btn.setEnabled(False)
        self._llm_status.setText(tr("Looking for local model servers ..."))

        async def _probe() -> list[LlmBackend]:
            return await detect_backends()

        worker: AsyncWorker[list[LlmBackend]] = AsyncWorker(_probe)
        worker.signals.finished.connect(self._on_models_detected)
        worker.signals.failed.connect(self._on_detect_failed)
        worker.start(self._pool)

    def _on_detect_failed(self, _message: str) -> None:
        self._detect_btn.setEnabled(True)
        self._llm_status.setText(
            tr("Could not reach a local model server. Is Ollama or LM Studio running?")
        )

    def _on_models_detected(self, payload: object) -> None:
        self._detect_btn.setEnabled(True)
        backends = (
            [b for b in payload if isinstance(b, LlmBackend)] if isinstance(payload, list) else []
        )
        self._populate_llm_combo(backends)
        count = sum(len(b.models) for b in backends)
        if count:
            self._llm_status.setText(
                trn(
                    count,
                    "Found {n} model. Pick one to turn on the answer box.",
                    "Found {n} models. Pick one to turn on the answer box.",
                )
            )
        else:
            self._llm_status.setText(
                tr("No local model server found on 127.0.0.1 (Ollama :11434 or LM Studio :1234).")
            )

    def _on_llm_selection_changed(self) -> None:
        """Model dropdown changed: "Off" disables the box; a model enables it and is saved."""
        parsed = _parse_llm_key(self._llm_combo.currentData())
        if parsed is not None:
            base_url, model = parsed
            self._save(
                replace(
                    self._prefs,
                    llm_base_url=base_url,
                    llm_model=model,
                    llm_enabled=True,
                )
            )
            self._llm_status.setText(tr("On. Answers will use {model}.", model=model))
        else:
            self._save(replace(self._prefs, llm_enabled=False))
            self._llm_status.setText(tr("Off."))

    # --- Search history ----------------------------------------------------------------------

    def _build_history_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        cb = QCheckBox(tr("Store search history"))
        cb.setChecked(self._prefs.history_enabled)
        sub = QLabel(
            tr(
                "Off by default. When on, queries are stored locally and encrypted at rest. "
                "Toggling here takes effect on the next search."
            )
        )
        sub.setWordWrap(True)
        sub.setProperty("role", "muted")

        def _on_toggled(checked: bool) -> None:
            self._save(replace(self._prefs, history_enabled=checked))
            if self._history_store is not None:
                self._history_store.set_enabled(checked)

        cb.toggled.connect(_on_toggled)
        layout.addWidget(cb)
        layout.addWidget(sub)

        clear_btn = QPushButton(tr("Clear history"))
        clear_btn.clicked.connect(self._on_clear_history)
        layout.addWidget(clear_btn)

        zk_btn = QPushButton(tr("Set up zero-knowledge passphrase"))
        zk_btn.clicked.connect(self._on_setup_zero_knowledge)
        layout.addWidget(zk_btn)

        layout.addStretch(1)
        return tab

    def _on_clear_history(self) -> None:
        if self._history_store is not None:
            try:
                self._history_store.clear()
            except Exception as exc:
                QMessageBox.warning(self, tr("Could not clear history"), str(exc))
                return
            self.historyCleared.emit()
            QMessageBox.information(
                self, tr("History cleared"), tr("Your search history was cleared.")
            )

    def _on_setup_zero_knowledge(self) -> None:
        # The warning + the matched-pair passphrase capture happen in one dialog so we cannot
        # half-arm the mode. If the warning is dismissed the function returns before touching
        # the vault.
        confirm = QMessageBox(self)
        confirm.setIcon(QMessageBox.Icon.Warning)
        confirm.setWindowTitle(tr("Zero-knowledge encryption"))
        confirm.setText(tr("Set up zero-knowledge passphrase?"))
        confirm.setInformativeText(ZERO_KNOWLEDGE_UNRECOVERABLE_WARNING)
        confirm.setStandardButtons(
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Ok
        )
        if confirm.exec() != QMessageBox.StandardButton.Ok:
            return

        new_pass = _PassphraseEntryDialog(self).exec_and_get()
        if new_pass is None:
            return

        storage = self._ensure_storage()
        if storage is None or not storage.is_unlocked:
            QMessageBox.warning(
                self,
                tr("Vault not ready"),
                tr("The vault is not unlocked. Run searchmob-desktop vault unlock first."),
            )
            return
        try:
            buf = bytearray(new_pass.encode("utf-8"))
            storage.enable_zero_knowledge(buf, warning_confirmed=True)
            # Zero our copy of the buffer so the passphrase does not linger.
            for i in range(len(buf)):
                buf[i] = 0
        except Exception as exc:
            QMessageBox.warning(self, tr("Could not enable zero-knowledge"), str(exc))
            return
        QMessageBox.information(
            self,
            tr("Zero-knowledge enabled"),
            tr(
                "The vault is now encrypted with your passphrase. Keep it safe; the data is "
                "unrecoverable without it."
            ),
        )

    # --- Suggestions -------------------------------------------------------------------------

    def _build_suggestions_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        cb = QCheckBox(tr("Live suggestions from the web"))
        cb.setChecked(self._prefs.upstream_suggestions_enabled)
        sub = QLabel(
            tr(
                "Off by default. When on, what you type is sent to DuckDuckGo's suggestion "
                "service through the privacy proxy as you type, to offer live autocomplete. "
                "Off keeps suggestions to your local history only."
            )
        )
        sub.setWordWrap(True)
        sub.setProperty("role", "muted")

        def _on_toggled(checked: bool) -> None:
            self._save(replace(self._prefs, upstream_suggestions_enabled=checked))

        cb.toggled.connect(_on_toggled)
        layout.addWidget(cb)
        layout.addWidget(sub)

        summary_cb = QCheckBox(tr("Show a Wikipedia summary for some searches"))
        summary_cb.setChecked(self._prefs.summary_enabled)
        summary_sub = QLabel(
            tr(
                "On by default. For entity-like queries, shows a short summary card above "
                "results from the related Wikipedia article. Adds at most one extra request "
                "to Wikipedia (already a search engine here) through the privacy proxy."
            )
        )
        summary_sub.setWordWrap(True)
        summary_sub.setProperty("role", "muted")
        summary_cb.toggled.connect(
            lambda checked: self._save(replace(self._prefs, summary_enabled=checked))
        )
        layout.addWidget(summary_cb)
        layout.addWidget(summary_sub)

        media_cb = QCheckBox(tr("Show media links for films, music, books, and games"))
        media_cb.setChecked(self._prefs.media_actions_enabled)
        media_sub = QLabel(
            tr(
                "On by default. When a search is about a film, musician, album, book, or game, "
                "shows a row of canonical places to watch, listen, read, or play it (free and open "
                "options first) and nudges those up in results. Uses only the Wikipedia lookup the "
                "summary already makes; the links are built on your device."
            )
        )
        media_sub.setWordWrap(True)
        media_sub.setProperty("role", "muted")
        media_cb.toggled.connect(
            lambda checked: self._save(replace(self._prefs, media_actions_enabled=checked))
        )
        layout.addWidget(media_cb)
        layout.addWidget(media_sub)

        layout.addStretch(1)
        return tab

    # --- Updates -----------------------------------------------------------------------------

    def _build_ai_access_tab(self) -> QWidget:
        """Show the MCP config so an AI agent can search through SearchMob (loopback, opt-in)."""
        from searchmob_desktop.mcp_server import config_snippet

        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            tr(
                "Let an AI agent (Claude Desktop, an IDE assistant, ...) run its web searches "
                "through SearchMob instead of a third-party search engine. The agent launches "
                "SearchMob as a local subprocess (nothing listens on the network) and gets a "
                "private 'web_search' tool. Add this to your agent's MCP server config:"
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._mcp_config = QPlainTextEdit()
        self._mcp_config.setReadOnly(True)
        self._mcp_config.setPlainText(config_snippet())
        self._mcp_config.setFixedHeight(150)
        layout.addWidget(self._mcp_config)

        copy_btn = QPushButton(tr("Copy config"))
        copy_btn.clicked.connect(self._on_copy_mcp_config)
        layout.addWidget(copy_btn)

        note = QLabel(
            tr(
                "Searches still go only to your configured engines through the privacy proxy, "
                "and your ranking rules and AI-slop filter apply. Nothing runs until your "
                "agent launches it."
            )
        )
        note.setWordWrap(True)
        note.setProperty("role", "muted")
        layout.addWidget(note)
        layout.addStretch(1)
        return tab

    def _on_copy_mcp_config(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._mcp_config.toPlainText())

    def _build_updates_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        cb = QCheckBox(tr("Check for updates on launch"))
        cb.setChecked(self._prefs.update_check_enabled)
        sub = QLabel(
            tr(
                "On by default. Checks GitHub about once a day for a newer release: a plain "
                "HTTPS request with a generic User-Agent and no identifiers. This is the only "
                "outbound traffic that is not a search. Turn it off to disable it."
            )
        )
        sub.setWordWrap(True)
        sub.setProperty("role", "muted")

        auto = QCheckBox(tr("Install updates automatically"))
        auto.setChecked(self._prefs.update_auto_install)
        auto.setEnabled(self._prefs.update_check_enabled)
        auto_sub = QLabel(
            tr(
                "Off by default. Downloads a new release, checks its signature, and installs it "
                "when SearchMob has been idle for a while and is not in front of you. Works for "
                "the macOS app and the per-user Windows install. "
                "Linux packages and per-machine Windows installs open in your system installer "
                "instead; the Flatpak and source installs show the release page."
            )
        )
        auto_sub.setWordWrap(True)
        auto_sub.setProperty("role", "muted")

        def _on_toggled(checked: bool) -> None:
            self._save(replace(self._prefs, update_check_enabled=checked))
            auto.setEnabled(checked)
            self.updateSettingsChanged.emit()

        def _on_auto_toggled(checked: bool) -> None:
            self._save(replace(self._prefs, update_auto_install=checked))
            self.updateSettingsChanged.emit()

        cb.toggled.connect(_on_toggled)
        auto.toggled.connect(_on_auto_toggled)
        layout.addWidget(cb)
        layout.addWidget(sub)
        layout.addWidget(auto)
        layout.addWidget(auto_sub)
        self._update_auto_checkbox = auto

        self._check_now_btn = QPushButton(tr("Check now"))
        self._check_now_btn.clicked.connect(self._on_check_now)
        layout.addWidget(self._check_now_btn)
        layout.addStretch(1)
        return tab

    def _on_check_now(self) -> None:
        # One check at a time: disabling the button stops rapid clicks from stacking concurrent
        # workers (and duplicate result dialogs). Re-enabled when the check finishes or fails.
        self._check_now_btn.setEnabled(False)

        async def _probe() -> UpdateInfo | None:
            async with make_update_client(10.0) as client:
                return await fetch_latest(client)

        worker: AsyncWorker[UpdateInfo | None] = AsyncWorker(_probe)

        def _on_finished(info_obj: object) -> None:
            self._check_now_btn.setEnabled(True)
            parsed = VersionTag.parse(__version__)
            current = parsed.to_version_code() if parsed else 0
            info = info_obj if isinstance(info_obj, UpdateInfo) else None
            # Persist the throttle stamp and the pending-update fields together, so the in-app and
            # served-page banners pick up (or clear) the result of this manual check on next read.
            newer = info if (info is not None and info.is_newer_than(current)) else None
            self._prefs = reconcile_pending_update(
                self._prefs, newer, stamped=int(time.time() * 1000)
            )
            self._save(self._prefs)
            if info is None:
                self._show_update_dialog(
                    QMessageBox.Icon.Warning,
                    tr("Update check failed"),
                    tr("Could not reach GitHub."),
                    RELEASES_PAGE_URL,
                )
                return
            if info.is_newer_than(current):
                v = info.latest_version
                self._show_update_dialog(
                    QMessageBox.Icon.Information,
                    tr("Update available"),
                    tr(
                        "A newer version is available: {year:02d}.{month:02d}.{build:02d}.",
                        year=v.year,
                        month=v.month,
                        build=v.build,
                    ),
                    info.release_url,
                )
            else:
                QMessageBox.information(
                    self,
                    tr("Up to date"),
                    tr("You are on the latest version ({version}).", version=__version__),
                )

        def _on_failed(message: str) -> None:
            self._check_now_btn.setEnabled(True)
            self._show_update_dialog(
                QMessageBox.Icon.Warning, tr("Update check failed"), message, RELEASES_PAGE_URL
            )

        worker.signals.finished.connect(_on_finished)
        worker.signals.failed.connect(_on_failed)
        worker.start(self._pool)

    def _show_update_dialog(
        self, icon: QMessageBox.Icon, title: str, message: str, url: str
    ) -> None:
        """A result dialog with a real 'Open release page' button that launches the browser.

        The release URL used to be shown as plain (unclickable) text; this gives it an actionable
        button so the user can reach the download in their default browser with one click.
        """
        box = QMessageBox(self)
        box.setIcon(icon)
        box.setWindowTitle(title)
        box.setText(message)
        open_button = box.addButton(tr("Open release page"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.setDefaultButton(open_button)
        box.exec()
        if box.clickedButton() is open_button:
            QDesktopServices.openUrl(QUrl(url))

    # --- Network -----------------------------------------------------------------------------

    def _build_network_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        cb = QCheckBox(tr("Allow access from your network (advanced)"))
        cb.setChecked(self._prefs.network_access_enabled)
        sub = QLabel(
            tr("Off by default. When on, other devices on your network can reach SearchMob.")
        )
        sub.setWordWrap(True)
        sub.setProperty("role", "muted")

        def _on_toggled(checked: bool) -> None:
            if checked and not self._prefs.network_access_enabled:
                # Show the warning modal. If declined, snap the checkbox back to off.
                confirm = QMessageBox(self)
                confirm.setIcon(QMessageBox.Icon.Warning)
                confirm.setWindowTitle(tr("Allow network access?"))
                confirm.setText(tr("Allow network access?"))
                confirm.setInformativeText(NETWORK_WARNING)
                confirm.setStandardButtons(
                    QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Ok
                )
                if confirm.exec() != QMessageBox.StandardButton.Ok:
                    cb.blockSignals(True)
                    cb.setChecked(False)
                    cb.blockSignals(False)
                    return
            # Mint a network access token the first time network mode is turned on, then reuse it
            # on later toggles. The token gates the query routes for off-loopback clients and is
            # baked into the descriptor / setup URLs. Keep it on turn-off so re-enabling reuses it.
            token = self._prefs.network_access_token
            if checked and not token:
                token = secrets.token_urlsafe(24)
            self._save(
                replace(
                    self._prefs,
                    network_access_enabled=checked,
                    network_access_token=token,
                )
            )
            # If the server is running, tell the controller; takes effect on next restart.
            if self._server_controller is not None:
                from searchmob_desktop.server import LOOPBACK_HOST

                self._server_controller.set_host("0.0.0.0" if checked else LOOPBACK_HOST)

        cb.toggled.connect(_on_toggled)
        layout.addWidget(cb)
        layout.addWidget(sub)

        # Trusted hostnames: extra names the server accepts in the Host header so a browser on
        # another device can reach SearchMob by name (e.g. a Tailscale MagicDNS name) instead of
        # an IP. The machine's own hostname is always accepted; this covers names it cannot detect.
        hostnames_label = QLabel(tr("Trusted hostnames (network mode)"))
        layout.addWidget(hostnames_label)
        self._hostnames_input = QLineEdit()
        self._hostnames_input.setText(", ".join(self._prefs.network_hostnames))
        self._hostnames_input.setPlaceholderText(tr("e.g. my-pc.tailnet.ts.net, my-pc.local"))
        self._hostnames_input.setAccessibleName(tr("Trusted hostnames"))
        self._hostnames_input.editingFinished.connect(self._save_network_hostnames)
        layout.addWidget(self._hostnames_input)
        hostnames_help = QLabel(
            tr(
                "Comma-separated. Add a name only if it resolves to this machine on the other "
                "device (Tailscale MagicDNS or mDNS). Reaching the server by IP always works "
                "without this."
            )
        )
        hostnames_help.setWordWrap(True)
        hostnames_help.setProperty("role", "muted")
        layout.addWidget(hostnames_help)

        info = QLabel(
            tr(
                "When on, restart the local server from the main window so the new bind "
                "address takes effect."
            )
        )
        info.setWordWrap(True)
        info.setProperty("role", "muted")
        layout.addWidget(info)
        layout.addStretch(1)
        return tab

    def _save_network_hostnames(self) -> None:
        """Parse the comma-separated hostnames field into a normalized tuple and persist it."""
        raw = self._hostnames_input.text()
        parsed = tuple(part.strip().lower() for part in raw.split(",") if part.strip())
        if parsed == self._prefs.network_hostnames:
            return
        self._save(replace(self._prefs, network_hostnames=parsed))

    # --- Device setup ------------------------------------------------------------------------

    def _build_device_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            tr(
                "Set SearchMob as your browser's default search engine so address-bar searches "
                "go through your private local server."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        btn = QPushButton(tr("Open browser setup"))
        btn.clicked.connect(self._open_browser_setup)
        layout.addWidget(btn)

        guide_btn = QPushButton(tr("Run the setup guide again"))
        guide_btn.clicked.connect(self._open_onboarding)
        layout.addWidget(guide_btn)

        layout.addWidget(self._build_service_section())

        about_btn = QPushButton(tr("About and privacy"))
        about_btn.clicked.connect(self._open_about)
        layout.addWidget(about_btn)
        layout.addStretch(1)
        return tab

    def _build_service_section(self) -> QWidget:
        """Controls to run the local server as a background service (Linux systemd user unit)."""
        from searchmob_desktop import service

        box = QFrame()
        box.setFrameShape(QFrame.Shape.StyledPanel)
        col = QVBoxLayout(box)

        header = QLabel(tr("Run in the background"))
        header_font = header.font()
        header_font.setBold(True)
        header.setFont(header_font)
        col.addWidget(header)

        desc = QLabel(
            tr(
                "Optionally run the local search server as a background service so your "
                "browser can use SearchMob even when the app window is closed. The app still "
                "opens normally."
            )
        )
        desc.setWordWrap(True)
        desc.setProperty("role", "muted")
        col.addWidget(desc)

        self._service_status_label = QLabel()
        self._service_status_label.setWordWrap(True)
        self._service_status_label.setProperty("role", "muted")
        col.addWidget(self._service_status_label)

        row = QHBoxLayout()
        self._service_install_btn = QPushButton(tr("Install and start"))
        self._service_install_btn.clicked.connect(self._install_service)
        self._service_remove_btn = QPushButton(tr("Stop and remove"))
        self._service_remove_btn.clicked.connect(self._remove_service)
        row.addWidget(self._service_install_btn)
        row.addWidget(self._service_remove_btn)
        row.addStretch(1)
        col.addLayout(row)

        supported = service.is_supported()
        if not supported:
            self._service_install_btn.setEnabled(False)
            self._service_remove_btn.setEnabled(False)
        self._refresh_service_status()
        return box

    def _refresh_service_status(self) -> None:
        from searchmob_desktop import service

        state = service.status()
        self._service_status_label.setText(state.summary())
        if state.supported:
            self._service_install_btn.setText(
                tr("Reinstall") if state.installed else tr("Install and start")
            )
            self._service_remove_btn.setEnabled(state.installed)

    def _install_service(self) -> None:
        from searchmob_desktop import service

        # Match the service bind to the current network setting so it acts like the in-app server.
        host = "0.0.0.0" if self._prefs.network_access_enabled else "127.0.0.1"
        ok, message = service.install_and_enable(host=host)
        if not ok:
            QMessageBox.warning(self, tr("Could not install the service"), message)
        self._refresh_service_status()

    def _remove_service(self) -> None:
        from searchmob_desktop import service

        ok, message = service.disable_and_remove()
        if not ok:
            QMessageBox.warning(self, tr("Could not remove the service"), message)
        self._refresh_service_status()

    def _open_onboarding(self) -> None:
        from searchmob_desktop.gui.onboarding_dialog import OnboardingDialog

        OnboardingDialog(
            prefs_store=self._prefs_store,
            server_controller=self._server_controller,
            parent=self,
        ).exec()

    def _open_browser_setup(self) -> None:
        from searchmob_desktop.gui.browser_setup_dialog import choose_setup_host
        from searchmob_desktop.server import local_hostnames

        port: int | None = None
        token: str | None = None
        host = choose_setup_host(
            network_enabled=self._prefs.network_access_enabled,
            configured_hostnames=self._prefs.network_hostnames,
            local_names=sorted(local_hostnames()),
        )
        if self._server_controller is not None and self._server_controller.is_running:
            port = 8787  # default; the controller does not expose the live port today
            # In network mode the query routes are token-gated, so the setup URLs must carry the
            # token or a browser added off-loopback would be rejected. Loopback stays token-free.
            if self._prefs.network_access_enabled and self._prefs.network_access_token:
                token = self._prefs.network_access_token
        dialog = BrowserSetupDialog(host=host, port=port, parent=self, token=token)
        dialog.exec()

    def _open_about(self) -> None:
        from searchmob_desktop.gui.about_dialog import AboutDialog

        AboutDialog(self).exec()


class _PassphraseEntryDialog(QDialog):
    """Two-field passphrase capture. The OK button stays disabled until both fields match."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Set zero-knowledge passphrase"))
        self.setModal(True)
        layout = QVBoxLayout(self)

        warning = QLabel(ZERO_KNOWLEDGE_UNRECOVERABLE_WARNING)
        warning.setWordWrap(True)
        warning.setProperty("role", "caveat-text")
        layout.addWidget(warning)

        self._p1 = QLineEdit()
        self._p1.setEchoMode(QLineEdit.EchoMode.Password)
        self._p1.setPlaceholderText(tr("New passphrase"))
        self._p1.setAccessibleName(tr("New passphrase"))
        self._p2 = QLineEdit()
        self._p2.setEchoMode(QLineEdit.EchoMode.Password)
        self._p2.setPlaceholderText(tr("Confirm passphrase"))
        self._p2.setAccessibleName(tr("Confirm passphrase"))
        layout.addWidget(self._p1)
        layout.addWidget(self._p2)

        self._status = QLabel(tr("Enter a passphrase and confirm it."))
        self._status.setProperty("role", "muted")
        layout.addWidget(self._status)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        self._ok = QPushButton(tr("Enable zero-knowledge"))
        self._ok.setEnabled(False)
        self._ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self._ok)
        layout.addLayout(row)

        self._p1.textChanged.connect(self._recheck)
        self._p2.textChanged.connect(self._recheck)

    def _recheck(self) -> None:
        a = self._p1.text()
        b = self._p2.text()
        if not a or not b:
            self._status.setText(tr("Enter a passphrase and confirm it."))
            self._ok.setEnabled(False)
        elif a != b:
            self._status.setText(tr("Passphrases do not match."))
            self._ok.setEnabled(False)
        else:
            self._status.setText(tr("Passphrases match."))
            self._ok.setEnabled(True)

    def exec_and_get(self) -> str | None:
        if self.exec() == QDialog.DialogCode.Accepted:
            return self._p1.text()
        return None


__all__ = ["SettingsDialog"]
