"""About / Privacy dialog, mirroring the Android `AboutScreen`.

Same sections, same wording: what SearchMob is, the no-data block, the protection methodology,
the tips list, the caveat in error color, and the version / license / copyright footer with
buttons to the public repo and the bug tracker.
"""

from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from searchmob_desktop.i18n import tr
from searchmob_desktop.version import __version__

REPO_URL = "https://github.com/FlintWave/SearchMob-Desktop"
BUG_URL = "https://github.com/FlintWave/SearchMob-Desktop/issues/new/choose"
# The sibling Android app, for users who want SearchMob on their phone too.
ANDROID_URL = "https://github.com/FlintWave/SearchMob"


class AboutDialog(QDialog):
    """Stateless about / privacy dialog. No prefs, no IO."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("About SearchMob Desktop"))
        self.setModal(True)

        outer = QVBoxLayout(self)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        host = QWidget(scroll)
        layout = QVBoxLayout(host)
        layout.setSpacing(14)

        self._add_section(
            layout,
            title=tr("What SearchMob is"),
            body=tr(
                "SearchMob Desktop is a private, on-device metasearch app. It runs a small "
                "local HTTP server on your computer and queries public search engines directly "
                "on your behalf. There are no SearchMob servers, so your searches never pass "
                "through any service we operate."
            ),
        )
        self._add_section(
            layout,
            title=tr("We never receive your data"),
            body=tr(
                "SearchMob sends nothing back to its developers. The only outbound traffic is "
                "the searches you run, plus an optional once-a-day update check to GitHub that "
                "you can turn off in Settings."
            ),
            bullets=(
                tr("No telemetry, no analytics, and no crash or diagnostic reporting."),
                tr("No accounts to sign in to and no advertising IDs."),
                tr("No device identifiers."),
                tr(
                    "No background phone-home: the app makes no outbound calls except searches "
                    "(through the privacy proxy) and the optional update check, a plain request "
                    "to GitHub with a generic User-Agent and no identifiers."
                ),
            ),
        )
        self._add_section(
            layout,
            title=tr("How it protects you when you search"),
            body=tr(
                "SearchMob acts as a privacy proxy to the upstream engines. Requests carry no "
                "cookies, no referrer, and no user or device identifier, and the User-Agent is "
                "rotated on each request. It never scrapes Google.\n\n"
                "Search history is off by default. If you turn it on, it stays local to your "
                "computer, is encrypted at rest, and you can purge it at any time. An optional "
                "zero-knowledge passphrase mode means even a copy of the database is useless "
                "without your passphrase."
            ),
        )
        self._add_section(
            layout,
            title=tr("Tips to keep searches more private"),
            bullets=(
                tr(
                    "Keep history off, or use the zero-knowledge passphrase mode if you want it on."
                ),
                tr("Avoid queries that contain your real name, address, or account details."),
                tr(
                    "Remember that bring-your-own API keys tie those queries to your account at "
                    "that provider."
                ),
                tr(
                    "Use a trustworthy VPN or Tor if you want to hide your IP from the upstream "
                    "engines."
                ),
                tr("Clear your history periodically."),
            ),
        )

        # Caveat block in error color.
        caveat = QFrame(host)
        caveat.setProperty("role", "caveat")
        caveat.setFrameShape(QFrame.Shape.StyledPanel)
        caveat_layout = QVBoxLayout(caveat)
        caveat_title = QLabel(tr("A caveat"))
        caveat_title.setProperty("role", "caveat-text")
        title_font = caveat_title.font()
        title_font.setBold(True)
        caveat_title.setFont(title_font)
        caveat_body = QLabel(
            tr(
                "True anonymity on today's internet is effectively impossible. Upstream search "
                "engines and the networks in between can still observe request metadata (your IP "
                "address, timing, and query patterns) and may correlate that activity. SearchMob "
                "minimizes what it, and especially its developers, can see, but it cannot make "
                "you anonymous to the wider internet. Be skeptical of anything that promises "
                "total anonymity."
            )
        )
        caveat_body.setProperty("role", "caveat-text")
        caveat_body.setWordWrap(True)
        caveat_layout.addWidget(caveat_title)
        caveat_layout.addWidget(caveat_body)
        layout.addWidget(caveat)

        # Footer: version, license, copyright, attribution, buttons.
        version_label = QLabel(tr("Version {version}", version=__version__))
        version_label.setProperty("role", "muted")
        license_label = QLabel("License: AGPL-3.0-or-later")
        license_label.setProperty("role", "muted")
        copyright_label = QLabel("Copyright © 2026 FlintWave. Contact: flintwave@tuta.com")
        copyright_label.setProperty("role", "muted")
        attribution_label = QLabel(tr("Search icons created by Freepik - Flaticon"))
        attribution_label.setProperty("role", "muted")
        attribution_label.setWordWrap(True)
        trademark_label = QLabel(
            tr(
                "SearchMob is not affiliated with, endorsed by, or sponsored by DuckDuckGo,"
                " Mojeek, Marginalia, Mwmbl, Wikipedia, Brave, Kagi, Google, or Tailscale."
                " All product names, logos, and brands are the property of their respective"
                " owners and are used only to identify the services SearchMob interoperates with."
            )
        )
        trademark_label.setProperty("role", "muted")
        trademark_label.setWordWrap(True)
        layout.addWidget(version_label)
        layout.addWidget(license_label)
        layout.addWidget(copyright_label)
        layout.addWidget(attribution_label)
        layout.addWidget(trademark_label)

        buttons = QHBoxLayout()
        repo_btn = QPushButton(tr("View source on GitHub"))
        repo_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(REPO_URL)))
        android_btn = QPushButton(tr("SearchMob for Android"))
        android_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ANDROID_URL)))
        bug_btn = QPushButton(tr("Report a bug"))
        bug_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(BUG_URL)))
        close_btn = QPushButton(tr("Close"))
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(repo_btn)
        buttons.addWidget(android_btn)
        buttons.addWidget(bug_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

        scroll.setWidget(host)
        outer.addWidget(scroll)

        # Open wide enough that the content never needs a horizontal scrollbar. The widest rows
        # (the buttons row, the unwrapped footer lines) track the app font size and the current
        # language, so any fixed width falls short for some combination and forces one. Derive
        # the width from the content's minimum plus the scroll-area chrome, and clamp both sides
        # to the available screen so an extreme font size still yields a usable dialog.
        margins = outer.contentsMargins()
        content_width = (
            host.minimumSizeHint().width()
            + scroll.verticalScrollBar().sizeHint().width()
            + 2 * scroll.frameWidth()
            + margins.left()
            + margins.right()
        )
        width, height = max(640, content_width), 720
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(width, available.width() - 80)
            height = min(height, available.height() - 80)
        self.resize(width, height)

    @staticmethod
    def _add_section(
        layout: QVBoxLayout,
        *,
        title: str,
        body: str = "",
        bullets: tuple[str, ...] = (),
    ) -> None:
        title_label = QLabel(title)
        title_font = title_label.font()
        title_font.setBold(True)
        title_font.setPointSizeF(title_font.pointSizeF() + 1.5)
        title_label.setFont(title_font)
        layout.addWidget(title_label)
        if body:
            body_label = QLabel(body)
            body_label.setWordWrap(True)
            layout.addWidget(body_label)
        for bullet in bullets:
            bullet_label = QLabel("•  " + bullet)
            bullet_label.setWordWrap(True)
            layout.addWidget(bullet_label)
