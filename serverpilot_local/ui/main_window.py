"""Main application window."""

from __future__ import annotations

import subprocess
import shutil
import tempfile
import threading
import time
import uuid
import os
import logging
import hashlib
from datetime import datetime
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from PySide6.QtCore import QCoreApplication, QSize, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QButtonGroup,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from serverpilot_local import __version__
from serverpilot_local.core.activity import ActivityJournal
from serverpilot_local.core.analysis_cache import ProjectAnalysisCache
from serverpilot_local.core.backup import BackupError, BackupService
from serverpilot_local.core.library_cleanup import describe as describe_stale, stale_reason
from serverpilot_local.core import site_preview

GALLERY_GAP = 14
ACTIVITY_LABELS = {
    "analysis_failed": "Analyse interrompue",
    "analysis_retried": "Analyse relancée",
    "site_started": "Site lancé",
    "site_stopped": "Site arrêté",
    "site_restarted": "Site relancé",
    "build_succeeded": "Construction terminée",
    "build_failed": "Échec de construction",
    "logs_cleaned": "Journaux nettoyés",
}
GALLERY_MIN_CARD = 220
GALLERY_MAX_CARD = 320

from .components import (
    BuildDialog,
    ChangeCheckThread,
    DependencyInstallDialog,
    DynamicStartDialog,
    EmptyState,
    HealthCheckThread,
    LaunchConfigurationDialog,
    LibraryAnalysisThread,
    MaintenanceThread,
    MobilePreviewDialog,
    NavButton,
    ProjectDropZone,
    ProjectImportDialog,
    LiveSiteHero,
    PreviewNotifier,
    ProjectCard,
    project_thumbnail,
    ProjectRow,
    RecoveryActionThread,
    RecoveryCard,
    RemoteShareActionThread,
    RemoteShareDialog,
    ServerCard,
    StaticStartDialog,
    StatusDot,
    UpdateCheckThread,
    WelcomeDialog,
    WorkspaceCard,
    format_project_recency,
    normalize_search_text,
    safe_int,
    state_value,
    value,
)
from .icons import ui_pixmap
from .styles import APP_STYLESHEET, COLORS


LOGGER = logging.getLogger(__name__)


def clear_layout(layout: QVBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child_layout = item.layout()
        if widget is not None:
            widget.deleteLater()
        elif child_layout is not None:
            clear_layout(child_layout)  # type: ignore[arg-type]


def show_layout_widgets(layout: QVBoxLayout) -> None:
    """Reveal widgets inserted while their parent page is already visible."""
    layout.activate()
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget()
        child_layout = item.layout()
        if widget is not None:
            widget.show()
        elif child_layout is not None:
            show_layout_widgets(child_layout)  # type: ignore[arg-type]


class LogsWindow(QMainWindow):
    def __init__(self, server: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.server = server
        self.setWindowTitle(f"Journal · {value(server, 'project_name', 'Site')}")
        self.resize(780, 500)

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        top = QHBoxLayout()
        title = QLabel(str(value(server, "project_name", "Serveur local")))
        title.setObjectName("PageTitle")
        top.addWidget(title, 1)
        refresh = QPushButton("Actualiser")
        refresh.clicked.connect(self.refresh)
        top.addWidget(refresh)
        copy = QPushButton("Copier")
        copy.clicked.connect(self.copy_logs)
        top.addWidget(copy)
        layout.addLayout(top)

        meta = QLabel(f"{value(server, 'url', '')} · PID {value(server, 'pid', '—')}")
        meta.setObjectName("Muted")
        layout.addWidget(meta)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        layout.addWidget(self.text, 1)
        self.setCentralWidget(root)
        self.refresh()

    def refresh(self) -> None:
        path = Path(str(value(self.server, "log_path", "")))
        if not path.is_file():
            self.text.setPlainText("Aucun log n'est encore disponible pour ce serveur.")
            return
        try:
            with path.open("rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 512 * 1024))
                lines = handle.read().decode("utf-8", "replace").splitlines()
            self.text.setPlainText("\n".join(lines[-800:]))
            cursor = self.text.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self.text.setTextCursor(cursor)
        except OSError as exc:
            self.text.setPlainText(f"Impossible de lire les logs : {exc}")

    def copy_logs(self) -> None:
        QGuiApplication.clipboard().setText(self.text.toPlainText())


class MainWindow(QMainWindow):
    remote_share_event = Signal(str, bool)

    def __init__(
        self,
        manager: Any,
        store: Any,
        open_project: str | None = None,
        lan_exposure: Any | None = None,
        remote_shares: Any | None = None,
    ):
        super().__init__()
        self.manager = manager
        self.store = store
        self.lan_exposure = lan_exposure
        self.remote_shares = remote_shares
        self._closing = False
        self._quit_requested = False
        self._menu_bar_available = False
        self._notifier: Callable[[str, str], None] | None = None
        self._menu_snapshot: dict[str, Any] = {
            "active_count": 0,
            "active": (),
            "quick": (),
        }
        self.selected_project_path = ""
        self._preparing_paths: set[str] = set()
        self._pending_starts: dict[
            str,
            tuple[bool, bool, Callable[[Any], None] | None, bool | None],
        ] = {}
        self._preparation_dialogs: set[Any] = set()
        self._mobile_dialogs: dict[str, MobilePreviewDialog] = {}
        self._remote_dialogs: dict[str, RemoteShareDialog] = {}
        self._remote_action_workers: set[RemoteShareActionThread] = set()
        self._stopping_share_ids: set[str] = set()
        self._known_remote_share_ids: set[str] = set()
        self._remote_share_listener: Callable[[str, Any | None], None] | None = None
        self._log_windows: list[LogsWindow] = []
        self.settings = self._load_settings()
        self.server_cards: list[ServerCard] = []
        self.project_analyses: dict[str, Any] = {}
        self.analysis_generation = 0
        self.analysis_worker: LibraryAnalysisThread | None = None
        self.analysis_workers: set[LibraryAnalysisThread] = set()
        self.pending_analysis_paths: list[str] = []
        self.analysis_retry_counts: dict[str, int] = {}
        self._preview_in_progress: set[str] = set()
        # Relevés de changements en attente : ils lisent le contenu des fichiers,
        # donc on en fait au plus deux à la fois et jamais pendant l'analyse de
        # la bibliothèque (sinon les analyses dépassaient leur délai au démarrage).
        self._change_queue: list[str] = []
        self._preview_failed_at: dict[str, float] = {}
        self._preview_notifier = PreviewNotifier(self)
        self._preview_notifier.finished.connect(self._site_preview_finished)
        self._preview_notifier.progress.connect(self._preview_batch_progress)
        self._preview_notifier.batch_finished.connect(self._preview_batch_finished)
        self.detail_log_timer = QTimer(self)
        self.detail_log_timer.setInterval(1200)
        self.detail_log_timer.timeout.connect(self._refresh_detail_log)
        self.detail_log_timer.start()
        self.gallery_resize_timer = QTimer(self)
        self.gallery_resize_timer.setSingleShot(True)
        self.gallery_resize_timer.setInterval(120)
        self.gallery_resize_timer.timeout.connect(self._refill_gallery_if_needed)
        self.analysis_progress = (0, 0)
        self.analysis_cache = ProjectAnalysisCache(
            Path(self.store.data_dir) / "analysis_cache.json"
        )
        self.activity_journal = ActivityJournal(Path(self.store.data_dir))
        self.project_filter = "all"
        self.show_stale_projects = False
        self.project_workspace: str | None = None
        self._space_buttons: dict[str, QPushButton] = {}
        saved_view = str(self.settings.get("project_view", "grid")) if isinstance(self.settings, dict) else "grid"
        self.project_view = saved_view if saved_view in {"grid", "list"} else "grid"
        self._preview_batch_running = False
        self._detail_render_signature: tuple[Any, ...] | None = None
        self._detail_rendered_path = ""
        self._expanded_detail_build_keys: set[str] = set()
        self._detail_history_boxes: list[QTextEdit] = []
        self.project_fingerprints: dict[str, Any] = {}
        self.changed_projects: set[str] = set()
        self.change_workers: set[ChangeCheckThread] = set()
        self.change_reset_paths: set[str] = set()
        self.change_pending_reset_paths: set[str] = set()
        self.health_worker: HealthCheckThread | None = None
        self.update_worker: UpdateCheckThread | None = None
        self._welcome_dialog: WelcomeDialog | None = None
        self.recovery_action_worker: RecoveryActionThread | None = None
        self.maintenance_worker: MaintenanceThread | None = None
        self._health_check_manual = False
        self._content_layouts: list[QVBoxLayout] = []
        self._detail_compact_mode = False

        self.setWindowTitle("ServerPilot Local")
        self.setMinimumSize(960, 680)
        self.resize(1220, 780)
        self.setStyleSheet(APP_STYLESHEET)
        self._build_ui()
        application = QCoreApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(self._stop_background_threads)
        self.setAcceptDrops(True)
        self._install_shortcuts()

        self.analysis_render_timer = QTimer(self)
        self.analysis_render_timer.setSingleShot(True)
        self.analysis_render_timer.setInterval(80)
        self.analysis_render_timer.timeout.connect(self._fill_projects)

        self.uptime_timer = QTimer(self)
        self.uptime_timer.timeout.connect(self._tick)
        self.uptime_timer.start(1000)

        self.reconcile_timer = QTimer(self)
        self.reconcile_timer.timeout.connect(self._reconcile)
        self.reconcile_timer.start(5000)

        self.remote_share_event.connect(self._remote_share_manager_event)
        add_share_listener = getattr(self.remote_shares, "add_listener", None)
        if callable(add_share_listener):
            try:
                self._known_remote_share_ids = {
                    str(value(snapshot, "server_id", ""))
                    for snapshot in (getattr(self.remote_shares, "shares", ()) or ())
                    if value(snapshot, "server_id", "")
                }
            except Exception:
                self._known_remote_share_ids = set()
            self._remote_share_listener = (
                lambda server_id, snapshot: self.remote_share_event.emit(
                    str(server_id),
                    snapshot is not None,
                )
            )
            add_share_listener(self._remote_share_listener)

        self.refresh_all()
        self._start_library_analysis()
        QTimer.singleShot(0, self._reconcile)
        QTimer.singleShot(1500, self._run_scheduled_maintenance)
        if open_project:
            QTimer.singleShot(250, lambda: self.start_server(open_project))
        elif (
            "onboarding_completed" not in self.settings
            and not self._library()
        ):
            QTimer.singleShot(600, lambda: self._show_first_run_guide(True))

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        shell.addWidget(self._build_sidebar())

        self.pages = QStackedWidget()
        self.projects_page = self._build_projects_page()
        self.workspaces_page = self._build_workspaces_page()
        self.active_page = self._build_active_page()
        self.health_page = self._build_health_page()
        self.activity_page = self._build_activity_page()
        self.settings_page = self._build_settings_page()
        self.project_detail_page = self._build_project_detail_page()
        for page in (
            self.projects_page,
            self.workspaces_page,
            self.active_page,
            self.health_page,
            self.activity_page,
            self.settings_page,
            self.project_detail_page,
        ):
            self.pages.addWidget(page)
        shell.addWidget(self.pages, 1)
        self.setCentralWidget(root)

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(216)
        self.sidebar = sidebar
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(6)

        brand_row = QHBoxLayout()
        mark = QLabel()
        mark.setObjectName("BrandMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(34, 34)
        mark.setPixmap(ui_pixmap("app-mark", 32))
        brand_row.addWidget(mark)
        brand = QVBoxLayout()
        brand.setSpacing(0)
        name = QLabel("ServerPilot")
        name.setObjectName("Brand")
        brand.addWidget(name)
        local = QLabel("LOCAL")
        local.setObjectName("BrandLocal")
        brand.addWidget(local)
        brand_row.addLayout(brand)
        brand_row.addStretch()
        layout.addLayout(brand_row)
        layout.addSpacing(20)

        self.nav_buttons: list[NavButton] = []
        self.nav_pages: list[int] = []
        # Sites actifs, Santé et Activité ne sont plus des pages de premier
        # niveau : le site en ligne est en tête de la galerie, l'état des
        # projets est sur leurs cartes et l'historique dans leur fiche.
        items = [
            ("Projets", "projects", 0),
            ("Espaces", "spaces", 1),
        ]
        for label, icon, index in items:
            button = NavButton(label, icon)
            if index == 0:
                button.clicked.connect(lambda checked=False: self.show_workspace_projects(None))
            else:
                button.clicked.connect(lambda checked=False, i=index: self._show_page(i))
            layout.addWidget(button)
            self.nav_buttons.append(button)
            self.nav_pages.append(index)
        # Les espaces apparaissent comme des dossiers : un clic filtre la galerie.
        self.sidebar_spaces = QVBoxLayout()
        self.sidebar_spaces.setContentsMargins(0, 6, 0, 0)
        self.sidebar_spaces.setSpacing(1)
        layout.addLayout(self.sidebar_spaces)
        layout.addSpacing(14)
        separator = QFrame()
        separator.setFixedHeight(1)
        separator.setStyleSheet("background: #36383D;")
        layout.addWidget(separator)
        settings = NavButton("Réglages", "settings")
        settings.clicked.connect(lambda checked=False: self._show_page(5))
        layout.addWidget(settings)
        self.nav_buttons.append(settings)
        self.nav_pages.append(5)
        layout.addStretch()

        self.global_status = QFrame()
        self.global_status.setObjectName("SummaryBar")
        status_layout = QHBoxLayout(self.global_status)
        status_layout.setContentsMargins(11, 9, 11, 9)
        status_layout.setSpacing(8)
        self.global_status_dot = StatusDot(COLORS["success"])
        status_layout.addWidget(self.global_status_dot)
        self.global_status_label = QLabel("Aucun site actif")
        self.global_status_label.setObjectName("Muted")
        status_layout.addWidget(self.global_status_label, 1)
        self.global_status.setCursor(Qt.CursorShape.PointingHandCursor)
        self.global_status.setToolTip("Voir les projets concernés")
        self._global_status_target: tuple[int, str] = (0, "all")
        self.global_status.mousePressEvent = lambda event: self._open_global_status()  # type: ignore[method-assign]
        layout.addWidget(self.global_status)

        version = QLabel(f"ServerPilot Local · v{__version__}")
        version.setObjectName("Eyebrow")
        layout.addWidget(version)
        self.nav_buttons[0].setChecked(True)
        return sidebar

    def _content_page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        page.setObjectName("ContentPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 22, 24, 22)
        outer.setSpacing(16)
        self._content_layouts.append(outer)
        return page, outer

    def _page_header(
        self,
        title: str,
        subtitle: str,
        primary_text: str | None = None,
        primary_slot: Callable[[], None] | None = None,
    ) -> QHBoxLayout:
        header = QHBoxLayout()
        copy = QVBoxLayout()
        copy.setSpacing(3)
        heading = QLabel(title)
        heading.setObjectName("PageTitle")
        copy.addWidget(heading)
        detail = QLabel(subtitle)
        detail.setObjectName("PageSubtitle")
        copy.addWidget(detail)
        header.addLayout(copy, 1)
        if primary_text and primary_slot:
            button = QPushButton(primary_text)
            button.setObjectName("PrimaryButton")
            button.setToolTip(primary_text)
            button.clicked.connect(primary_slot)
            header.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        return header

    def _scroll_container(self) -> tuple[QScrollArea, QWidget, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(body)
        return scroll, body, layout

    def _build_projects_page(self) -> QWidget:
        page, outer = self._content_page()
        outer.addLayout(
            self._page_header(
                "Projets",
                "Retrouvez, préparez et ouvrez vos sites locaux.",
                "Ajouter un projet",
                self.choose_project,
            )
        )

        self.project_drop_zone = ProjectDropZone()
        self.project_drop_zone.paths_dropped.connect(self.review_project_import)
        self.project_drop_zone.choose_requested.connect(self.choose_project)
        outer.addWidget(self.project_drop_zone)
        # La zone de dépôt n'apparaît plus que pendant un glisser-déposer :
        # toute la fenêtre accepte maintenant les dossiers.
        self.project_drop_zone.setVisible(False)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.project_search = QLineEdit()
        self.project_search.setObjectName("ProjectSearch")
        self.project_search.setPlaceholderText("Rechercher un nom, un dossier ou une technologie")
        self.project_search.setToolTip("Filtrer la bibliothèque de projets")
        self.project_search.setClearButtonEnabled(True)
        self.project_search.textChanged.connect(self._fill_projects)
        tools.addWidget(self.project_search, 1)

        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: dict[str, QPushButton] = {}
        for label, key in (
            ("Tous", "all"),
            ("Favoris", "favorites"),
            ("Actifs", "online"),
            ("Action requise", "attention"),
        ):
            button = QPushButton(label)
            button.setObjectName("FilterButton")
            button.setToolTip(f"Afficher : {label.lower()}")
            button.setCheckable(True)
            button.setChecked(key == "all")
            button.clicked.connect(lambda checked=False, current=key: self._set_project_filter(current))
            self.filter_group.addButton(button)
            self.filter_buttons[key] = button
            tools.addWidget(button)
        outer.addLayout(tools)

        summary_row = QHBoxLayout()
        summary_row.setSpacing(8)
        self.library_summary = QLabel("Analyse des projets…")
        self.library_summary.setObjectName("Muted")
        summary_row.addWidget(self.library_summary, 1)
        self.previews_button = QPushButton("Créer les aperçus manquants")
        self.previews_button.setObjectName("LinkButton")
        self.previews_button.setToolTip(
            "Lance brièvement chaque site sans aperçu pour le photographier, puis l'arrête"
        )
        self.previews_button.clicked.connect(self.create_missing_previews)
        summary_row.addWidget(self.previews_button)
        self.view_buttons: dict[str, QPushButton] = {}
        view_group = QButtonGroup(self)
        view_group.setExclusive(True)
        for key, label, tip in (
            ("grid", "▦  Galerie", "Afficher les projets en cartes"),
            ("list", "☰  Liste", "Afficher les projets en liste compacte"),
        ):
            view_button = QPushButton(label)
            view_button.setObjectName("FilterButton")
            view_button.setCheckable(True)
            view_button.setChecked(key == self.project_view)
            view_button.setToolTip(tip)
            view_button.clicked.connect(lambda checked=False, current=key: self._set_project_view(current))
            view_group.addButton(view_button)
            self.view_buttons[key] = view_button
            summary_row.addWidget(view_button)
        outer.addLayout(summary_row)
        scroll, _, self.projects_list = self._scroll_container()
        self.projects_scroll = scroll
        self.projects_list.setSpacing(5)
        outer.addWidget(scroll, 1)
        return page

    def _build_project_detail_page(self) -> QWidget:
        page, outer = self._content_page()
        back = QPushButton("‹  Projets")
        back.setObjectName("LinkButton")
        back.clicked.connect(lambda: self._show_page(0))
        outer.addWidget(back, 0, Qt.AlignmentFlag.AlignLeft)

        header = QHBoxLayout()
        identity = QVBoxLayout()
        identity.setSpacing(3)
        self.detail_title = QLabel("Projet")
        self.detail_title.setObjectName("PageTitle")
        identity.addWidget(self.detail_title)
        self.detail_path = QLabel("Non disponible")
        self.detail_path.setObjectName("PageSubtitle")
        self.detail_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        identity.addWidget(self.detail_path)
        self.detail_status = QLabel("Analyse en cours…")
        self.detail_status.setObjectName("ProjectStatus")
        identity.addWidget(self.detail_status)
        header.addLayout(identity, 1)
        self.detail_primary = QPushButton("Analyse en cours…")
        self.detail_primary.setObjectName("PrimaryButton")
        self.detail_primary.clicked.connect(self._detail_primary_action)
        header.addWidget(self.detail_primary, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(header)

        self.project_detail_scroll, _, self.project_detail_content = self._scroll_container()
        outer.addWidget(self.project_detail_scroll, 1)
        return page

    def _build_workspaces_page(self) -> QWidget:
        page, outer = self._content_page()
        outer.addLayout(
            self._page_header(
                "Espaces",
                "Regroupez les projets que vous utilisez ensemble.",
                "Nouvel espace",
                self.create_workspace,
            )
        )
        intro = QLabel(
            "Lancer un espace traite chaque projet dans l'ordre. Un échec n'arrête pas "
            "les sites déjà démarrés."
        )
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        outer.addWidget(intro)
        scroll, _, self.workspaces_list = self._scroll_container()
        outer.addWidget(scroll, 1)
        return page

    def _build_active_page(self) -> QWidget:
        page, outer = self._content_page()
        header = self._page_header(
            "Sites actifs",
            "Les sites actuellement disponibles sur votre Mac.",
            "Choisir un projet",
            self.choose_project,
        )
        stop_all = QPushButton("Tout arrêter")
        stop_all.setObjectName("DangerButton")
        stop_all.setToolTip("Arrêter tous les sites actuellement actifs")
        stop_all.clicked.connect(self.stop_all)
        header.insertWidget(1, stop_all, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(header)
        scroll, _, self.active_list = self._scroll_container()
        outer.addWidget(scroll, 1)
        return page

    def _build_health_page(self) -> QWidget:
        page, outer = self._content_page()
        outer.addLayout(
            self._page_header(
                "Santé",
                "Surveillez vos sites et corrigez les problèmes courants.",
                "Analyser maintenant",
                self._run_health_check,
            )
        )

        self.health_summary = QFrame()
        self.health_summary.setObjectName("HealthSummary")
        summary_layout = QHBoxLayout(self.health_summary)
        summary_layout.setContentsMargins(18, 16, 18, 16)
        summary_layout.setSpacing(12)
        self.health_summary_dot = StatusDot(COLORS["success"])
        summary_layout.addWidget(self.health_summary_dot, 0, Qt.AlignmentFlag.AlignTop)
        summary_copy = QVBoxLayout()
        summary_copy.setSpacing(3)
        self.health_summary_title = QLabel("Vérification en cours…")
        self.health_summary_title.setObjectName("SectionTitle")
        summary_copy.addWidget(self.health_summary_title)
        self.health_summary_meta = QLabel("Analyse des serveurs actifs")
        self.health_summary_meta.setObjectName("Muted")
        summary_copy.addWidget(self.health_summary_meta)
        summary_layout.addLayout(summary_copy, 1)
        outer.addWidget(self.health_summary)

        self.recovery_scroll, _, self.recovery_list = self._scroll_container()
        outer.addWidget(self.recovery_scroll, 1)
        return page

    def _build_activity_page(self) -> QWidget:
        page, outer = self._content_page()
        outer.addLayout(
            self._page_header(
                "Activité",
                "Les opérations récentes de ServerPilot sur ce Mac.",
            )
        )
        note = QLabel(
            "Ce journal reste local et ne conserve ni secret, ni PID, ni contenu de logs."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        outer.addWidget(note)
        scroll, _, self.activity_list = self._scroll_container()
        outer.addWidget(scroll, 1)
        return page

    def _settings_section(
        self,
        title: str,
        description: str,
        icon_name: str,
    ) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("SettingsSection")
        frame.setMaximumWidth(820)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 17, 18, 17)
        layout.setSpacing(0)
        header = QHBoxLayout()
        header.setSpacing(12)
        icon = QLabel()
        icon.setObjectName("SettingsSectionIcon")
        icon.setFixedSize(32, 32)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setPixmap(ui_pixmap(icon_name, 18))
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        copy = QVBoxLayout()
        copy.setSpacing(2)
        heading = QLabel(title)
        heading.setObjectName("SettingsSectionTitle")
        copy.addWidget(heading)
        detail = QLabel(description)
        detail.setObjectName("Hint")
        detail.setWordWrap(True)
        copy.addWidget(detail)
        header.addLayout(copy, 1)
        layout.addLayout(header)
        layout.addSpacing(12)
        return frame, layout

    def _setting_row(
        self,
        title: str,
        description: str,
        control: QWidget,
    ) -> QWidget:
        container = QWidget()
        container.setObjectName("SettingsRow")
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 10, 0, 10)
        row.setSpacing(20)
        labels = QVBoxLayout()
        labels.setSpacing(2)
        label = QLabel(title)
        label.setObjectName("SettingsRowTitle")
        labels.addWidget(label)
        hint = QLabel(description)
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        labels.addWidget(hint)
        row.addLayout(labels, 1)
        row.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        return container

    @staticmethod
    def _settings_separator(layout: QVBoxLayout) -> None:
        separator = QFrame()
        separator.setObjectName("SettingsSeparator")
        separator.setFixedHeight(1)
        layout.addWidget(separator)

    def _build_settings_page(self) -> QWidget:
        page, outer = self._content_page()
        outer.addLayout(
            self._page_header(
                "Réglages",
                "Personnalisez le fonctionnement de ServerPilot sur ce Mac.",
            )
        )
        scroll, _, body = self._scroll_container()

        general, general_layout = self._settings_section(
            "Général",
            "Choisissez comment les sites démarrent et s'ouvrent sur ce Mac.",
            "settings",
        )
        self.port_input = QSpinBox()
        self.port_input.setRange(1024, 65535)
        self.port_input.setValue(safe_int(self.settings.get("start_port"), 4174))
        self.port_input.setFixedWidth(120)
        general_layout.addWidget(
            self._setting_row(
                "Port de départ",
                "Si ce port est occupé, le suivant sera utilisé automatiquement.",
                self.port_input,
            )
        )
        self._settings_separator(general_layout)
        self.browser_input = QComboBox()
        self.browser_input.addItems(["Google Chrome", "Navigateur par défaut"])
        self.browser_input.setCurrentText(
            str(self.settings.get("preferred_browser", "Google Chrome"))
        )
        self.browser_input.setFixedWidth(210)
        general_layout.addWidget(
            self._setting_row(
                "Navigateur préféré",
                "Utilisé pour ouvrir le site après son démarrage.",
                self.browser_input,
            )
        )
        self._settings_separator(general_layout)
        self.open_after_input = QCheckBox()
        self.open_after_input.setObjectName("SettingsSwitch")
        self.open_after_input.setAccessibleName("Ouvrir après le démarrage")
        self.open_after_input.setChecked(bool(self.settings.get("open_after_start", True)))
        general_layout.addWidget(
            self._setting_row(
                "Ouvrir après le démarrage",
                "Affiche automatiquement le site dans le navigateur choisi.",
                self.open_after_input,
            )
        )
        body.addWidget(general)

        closing, closing_layout = self._settings_section(
            "Fermeture",
            "Gardez le contrôle sur les serveurs lorsque ServerPilot se ferme.",
            "servers",
        )
        self.stop_on_quit_input = QCheckBox()
        self.stop_on_quit_input.setObjectName("SettingsSwitch")
        self.stop_on_quit_input.setAccessibleName("Arrêter tous les sites en quittant")
        self.stop_on_quit_input.setChecked(bool(self.settings.get("stop_on_quit", True)))
        closing_layout.addWidget(
            self._setting_row(
                "Arrêter tous les sites en quittant",
                "Recommandé pour ne laisser aucun serveur tourner en arrière-plan.",
                self.stop_on_quit_input,
            )
        )
        body.addWidget(closing)

        data, data_layout = self._settings_section(
            "Données et sauvegardes",
            "Vos projets et réglages restent enregistrés localement.",
            "projects",
        )
        data_path = QLabel(str(getattr(self.store, "data_dir", "")))
        data_path.setObjectName("SettingsPath")
        data_path.setWordWrap(True)
        data_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path_row = QHBoxLayout()
        path_row.setContentsMargins(0, 10, 0, 10)
        path_row.addWidget(data_path, 1)
        reveal = QPushButton("Ouvrir dans Finder")
        reveal.clicked.connect(lambda: self.reveal_in_finder(str(getattr(self.store, "data_dir", ""))))
        path_row.addWidget(reveal)
        data_layout.addLayout(path_row)
        self._settings_separator(data_layout)
        backup_actions = QHBoxLayout()
        backup_actions.setContentsMargins(0, 12, 0, 4)
        export_backup = QPushButton("Exporter une sauvegarde")
        export_backup.clicked.connect(self.export_backup)
        backup_actions.addWidget(export_backup)
        restore_backup = QPushButton("Restaurer une sauvegarde")
        restore_backup.clicked.connect(self.restore_backup)
        backup_actions.addWidget(restore_backup)
        backup_actions.addStretch()
        data_layout.addLayout(backup_actions)
        backup_hint = QLabel(
            "Inclut les projets, espaces et réglages. Les serveurs actifs, "
            "journaux et accès de partage ne sont jamais sauvegardés."
        )
        backup_hint.setObjectName("Hint")
        backup_hint.setWordWrap(True)
        data_layout.addWidget(backup_hint)
        body.addWidget(data)

        maintenance, maintenance_layout = self._settings_section(
            "Entretien",
            "Limitez l'espace utilisé par les anciens journaux.",
            "activity",
        )
        self.log_retention_input = QSpinBox()
        self.log_retention_input.setRange(1, 3650)
        self.log_retention_input.setSuffix(" jours")
        self.log_retention_input.setValue(
            safe_int(self.settings.get("log_retention_days"), 30)
        )
        self.log_retention_input.setFixedWidth(130)
        maintenance_layout.addWidget(
            self._setting_row(
                "Conserver les journaux",
                "Les journaux encore utilisés par un site actif sont toujours conservés.",
                self.log_retention_input,
            )
        )
        self._settings_separator(maintenance_layout)
        clean_logs = QPushButton("Nettoyer maintenant")
        clean_logs.clicked.connect(self.cleanup_old_logs)
        maintenance_layout.addWidget(
            clean_logs, 0, Qt.AlignmentFlag.AlignLeft
        )
        body.addWidget(maintenance)

        journals, journals_layout = self._settings_section(
            "Suivi détaillé",
            "Les écrans techniques retirés de la barre latérale restent disponibles ici.",
            "activity",
        )
        for label, page_index in (
            ("Tous les sites en ligne", 2),
            ("Centre de santé", 3),
            ("Journal d'activité", 4),
        ):
            link = QPushButton(label)
            link.clicked.connect(lambda checked=False, target=page_index: self._show_page(target))
            journals_layout.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)
        body.addWidget(journals)

        about, about_layout = self._settings_section(
            "À propos",
            "Version installée, mises à jour et guide de prise en main.",
            "app-mark",
        )
        version_label = QLabel(f"ServerPilot Local {__version__}")
        version_label.setObjectName("SettingsRowTitle")
        version_label.setContentsMargins(0, 10, 0, 0)
        about_layout.addWidget(version_label)
        self.update_status_label = QLabel(
            "Vérifiez manuellement si une nouvelle version est disponible."
        )
        self.update_status_label.setObjectName("Hint")
        self.update_status_label.setWordWrap(True)
        about_layout.addWidget(self.update_status_label)
        about_actions = QHBoxLayout()
        self.check_update_button = QPushButton("Rechercher les mises à jour")
        self.check_update_button.clicked.connect(self.check_for_updates)
        about_actions.addWidget(self.check_update_button)
        guide_button = QPushButton("Revoir le guide")
        guide_button.clicked.connect(self._show_first_run_guide)
        about_actions.addWidget(guide_button)
        about_actions.addStretch()
        about_layout.addLayout(about_actions)
        body.addWidget(about)

        footer = QFrame()
        footer.setObjectName("SettingsFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(14, 10, 12, 10)
        save_hint = QLabel("Les modifications seront appliquées à vos prochains lancements.")
        save_hint.setObjectName("Hint")
        save_hint.setWordWrap(True)
        footer_layout.addWidget(save_hint, 1)
        save = QPushButton("Enregistrer")
        save.setObjectName("PrimaryButton")
        save.clicked.connect(self.save_settings)
        footer_layout.addWidget(save)
        footer.setMaximumWidth(820)
        body.addWidget(footer)
        body.addStretch()
        outer.addWidget(scroll, 1)
        return page

    def _install_shortcuts(self) -> None:
        # Sur macOS, Qt traduit « Ctrl » par la touche Commande (⌘).
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.choose_project)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=self._refresh_library)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.focus_project_search)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=lambda: self._show_page(5))
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.clear_project_search)
        self.quit_action = QAction("Quitter ServerPilot Local", self)
        self.quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        self.quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self.quit_action.triggered.connect(self.request_quit)
        self.addAction(self.quit_action)

    def focus_project_search(self) -> None:
        self._show_page(0)
        self.project_search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.project_search.selectAll()

    def clear_project_search(self) -> None:
        if self.pages.currentIndex() == 0 and self.project_search.text():
            self.project_search.clear()
            self.project_search.setFocus(Qt.FocusReason.ShortcutFocusReason)
            return
        if self.pages.currentIndex() == 6:
            self._show_page(0)

    def set_menu_bar_available(self, available: bool) -> None:
        self._menu_bar_available = bool(available)

    def set_notifier(self, notifier: Callable[[str, str], None] | None) -> None:
        self._notifier = notifier

    def restore_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self.selected_project_path and self.pages.currentIndex() == 6:
            self._refresh_project_detail()

    def request_quit(self) -> None:
        if self._closing or self._quit_requested:
            return
        self._quit_requested = True
        self.restore_window()
        self.close()

    def _refresh_library(self) -> None:
        self.project_analyses.clear()
        self.refresh_all()
        self._start_library_analysis()

    def _show_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        highlighted = 0 if index in {0, 6} else 5 if index in {2, 3, 4} else index
        in_space = highlighted == 0 and bool(getattr(self, "project_workspace", None))
        for button, page in zip(self.nav_buttons, getattr(self, "nav_pages", [])):
            button.setChecked(page == highlighted and not in_space)
        self.refresh_all()

    def _open_global_status(self) -> None:
        page, project_filter = self._global_status_target
        if page == 0:
            self.project_filter = project_filter
            button = self.filter_buttons.get(project_filter)
            if button is not None:
                button.setChecked(True)
        self._show_page(page)

    def _update_global_status(self) -> None:
        """Badge du bas de la barre : un résumé honnête, cliquable."""
        if not hasattr(self, "global_status_label"):
            return
        servers = self._manager_servers()
        running = [
            server for server in servers
            if str(value(server, "status", "running")).lower() == "running"
        ]
        failing = len(servers) - len(running)
        issues = [
            issue
            for issue in self._manager_recovery_issues()
            if str(value(issue, "severity", "")) in {"warning", "error"}
        ]
        attention = int(getattr(self, "_attention_count", 0))
        if issues:
            count = len(issues)
            has_error = any(str(value(issue, "severity", "")) == "error" for issue in issues)
            text = f"{count} problème{'s' if count != 1 else ''} à vérifier"
            color = COLORS["danger"] if has_error else COLORS["warning"]
            target = (3, "all")
        elif failing:
            text = f"{failing} site{'s' if failing != 1 else ''} ne répond{'ent' if failing != 1 else ''} plus"
            color = COLORS["warning"]
            target = (0, "online")
        elif attention:
            text = f"{attention} projet{'s' if attention != 1 else ''} à vérifier"
            color = COLORS["warning"]
            target = (0, "attention")
        elif running:
            count = len(running)
            text = f"{count} site{'s' if count != 1 else ''} en ligne"
            color = COLORS["success"]
            target = (0, "online")
        else:
            text = "Aucun site en ligne"
            color = COLORS["subtle"]
            target = (0, "all")
        self.global_status_label.setText(text)
        self.global_status_dot.set_color(color)
        self._global_status_target = target

    def show_project_details(self, path: str) -> None:
        canonical = self._canonical_project_path(path)
        if canonical != self.selected_project_path:
            self._detail_render_signature = None
        self.selected_project_path = canonical
        self._show_page(6)

    def menu_primary_project(self, path: str) -> None:
        self.restore_window()
        self._project_primary_action(path)

    def menu_show_project(self, path: str) -> None:
        self.restore_window()
        self.show_project_details(path)

    def menu_stop_project(self, path: str) -> None:
        self.restore_window()
        server = self._active_server_for_path(path)
        if server is None:
            self.statusBar().showMessage("Ce site n'est plus actif.", 5000)
            self.refresh_all()
            return
        self.stop_server(str(value(server, "id", "")))

    def menu_locate_project(self, path: str) -> None:
        self.restore_window()
        if Path(self._canonical_project_path(path)).is_dir():
            self._project_primary_action(path)
            return
        self.relocate_project(path)

    def menu_share_project(self, path: str) -> None:
        self.restore_window()
        self.share_project(path)

    def menu_copy_share(self, path: str) -> None:
        server, snapshot = self._current_remote_share(path)
        if server is None or snapshot is None:
            self.statusBar().showMessage("Ce partage n'est plus actif.", 5000)
            self.refresh_all()
            return
        public_url = str(value(snapshot, "public_url", ""))
        if not public_url:
            self.statusBar().showMessage("Le lien de partage n'est plus disponible.", 5000)
            self.refresh_all()
            return
        self._copy_text(public_url, "Lien de partage copié.")

    def menu_stop_share(self, path: str) -> None:
        self.restore_window()
        server, snapshot = self._current_remote_share(path)
        if server is None or snapshot is None:
            self.statusBar().showMessage("Ce partage n'est plus actif.", 5000)
            self.refresh_all()
            return
        answer = QMessageBox.question(
            self,
            "Fermer l'accès Internet ?",
            "Le lien et toutes les sessions ouvertes seront immédiatement invalidés.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        server_id = str(value(server, "id", ""))
        if server_id in self._stopping_share_ids:
            self.statusBar().showMessage("La fermeture de ce partage est déjà en cours.", 4000)
            return
        worker = RemoteShareActionThread(
            lambda: self.remote_shares.stop(server_id),
            self,
        )
        self._stopping_share_ids.add(server_id)
        self._remote_action_workers.add(worker)
        worker.completed.connect(
            lambda succeeded, result, error, current_path=path, current_id=server_id: self._menu_share_stop_completed(
                current_path,
                current_id,
                succeeded and result is not False,
                error,
            )
        )
        worker.finished.connect(
            lambda current=worker, current_id=server_id: self._remote_action_worker_finished(
                current,
                current_id,
            )
        )
        worker.finished.connect(worker.deleteLater)
        self.statusBar().showMessage("Fermeture du partage Internet…")
        worker.start()

    def _entry_for_path(self, path: str) -> dict[str, Any]:
        canonical = self._canonical_project_path(path)
        for entry in self._library():
            entry_path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if entry_path and self._canonical_project_path(entry_path) == canonical:
                return dict(entry) if isinstance(entry, dict) else {
                    "projectName": value(entry, "projectName", Path(canonical).name),
                    "projectPath": canonical,
                }
        return {"projectName": Path(canonical).name, "projectPath": canonical}

    def _saved_launch_profile(self, path: str) -> Any | None:
        loader = getattr(self.store, "load_launch_profile", None)
        if not callable(loader):
            return None
        try:
            return loader(path)
        except Exception:
            return None

    def _launch_mode_label(self, active: Any, path: str) -> str:
        if active is not None:
            if str(value(active, "server_type", "")) == "development-server":
                return str(
                    value(active, "profile_label", "")
                    or value(active, "script_name", "")
                    or "Serveur de développement"
                )
            return "Aperçu construit"
        saved = self._saved_launch_profile(path)
        if saved is not None:
            return str(value(saved, "label", "Serveur de développement"))
        return "À choisir au lancement"

    @staticmethod
    def _detail_card(title: str) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        layout.addWidget(heading)
        return card, layout

    def _detail_fact(self, label: str, content: str, *, value_attr: str = "") -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 3, 0, 7)
        layout.setSpacing(3)
        caption = QLabel(label.upper())
        caption.setObjectName("Eyebrow")
        layout.addWidget(caption)
        current = QLabel(content or "Non disponible")
        current.setObjectName("MetricValue")
        current.setWordWrap(True)
        current.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(current)
        if value_attr:
            setattr(self, value_attr, current)
        return widget

    @staticmethod
    def _format_build_date(raw: Any) -> str:
        try:
            parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return parsed.astimezone().strftime("%d/%m/%Y · %H:%M")
        except (TypeError, ValueError):
            return "Date inconnue"

    @staticmethod
    def _format_build_duration(raw: Any) -> str:
        try:
            seconds = max(0, int(float(raw)))
        except (TypeError, ValueError):
            return "Durée inconnue"
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    @staticmethod
    def _toggle_details(button: QPushButton, details: QTextEdit) -> None:
        visible = not details.isVisible()
        details.setVisible(visible)
        button.setText(
            "Masquer les détails techniques"
            if visible
            else "Afficher les détails techniques"
        )

    def _refresh_project_detail(self) -> None:
        path = self.selected_project_path
        if not path:
            return
        same_project = self._detail_rendered_path == path
        pending_name = None
        pending_tags = None
        focused_field = ""
        cursor_position = 0
        previous_name = getattr(self, "detail_name_input", None)
        previous_tags = getattr(self, "detail_tags_input", None)
        if same_project and previous_name is not None:
            pending_name = previous_name.text()
            if previous_name.hasFocus():
                focused_field = "name"
                cursor_position = previous_name.cursorPosition()
        if same_project and previous_tags is not None:
            pending_tags = previous_tags.text()
            if previous_tags.hasFocus():
                focused_field = "tags"
                cursor_position = previous_tags.cursorPosition()
        technical_expanded = bool(
            same_project
            and getattr(self, "detail_technical", None) is not None
            and self.detail_technical.isVisible()
        )
        expanded_builds = (
            {
                str(box.property("buildKey"))
                for box in self._detail_history_boxes
                if box.isVisible()
            }
            if same_project
            else set()
        )
        scroll_position = (
            self.project_detail_scroll.verticalScrollBar().value() if same_project else 0
        )

        entry = self._entry_for_path(path)
        analysis = self.project_analyses.get(path)
        active = self._active_by_path().get(path)
        signature = (
            path,
            repr(entry),
            repr(analysis),
            repr(
                (
                    value(active, "id", ""),
                    value(active, "url", ""),
                    value(active, "port", ""),
                    value(active, "serve_path", ""),
                    value(active, "status", ""),
                    value(active, "started_at", ""),
                )
            ),
            path in self.changed_projects,
            bool(
                self.lan_exposure is not None
                and active is not None
                and self.lan_exposure.exposure_for(str(value(active, "id", "")))
            ),
        )
        if signature == self._detail_render_signature:
            self._update_detail_uptime(active)
            return
        self._detail_render_signature = signature
        self._detail_rendered_path = path
        self._expanded_detail_build_keys = expanded_builds
        display_name = str(
            value(entry, "displayName", value(entry, "projectName", Path(path).name))
        ) or Path(path).name
        tags = value(entry, "tags", [])
        if not isinstance(tags, list):
            tags = []

        self.detail_title.setText(display_name)
        self.detail_path.setText(path)
        state = state_value(analysis) if analysis is not None else "analyzing"
        status_state = state
        status_label = "Analyse en cours…"
        status_color = COLORS["subtle"]
        primary_text = "Analyse en cours…"
        primary_enabled = False
        primary_visible = True
        if value(analysis, "reason_code", "") == "volume_unavailable":
            status_state = "missing"
            status_label, status_color = "Disque débranché", COLORS["warning"]
            primary_text, primary_enabled = "Réessayer après connexion", True
        elif not Path(path).is_dir():
            status_state = "missing"
            status_label, status_color = "Dossier introuvable", COLORS["danger"]
            primary_text, primary_enabled = "Retrouver le dossier", True
        elif active is not None:
            healthy = str(value(active, "status", "running")).lower() == "running"
            status_state = "active" if healthy else "warning"
            status_label = "Actif sur ce Mac" if healthy else "Ne répond plus"
            status_color = COLORS["success"] if healthy else COLORS["warning"]
            primary_text = "Ouvrir le site" if healthy else "Relancer"
            primary_enabled = True
        else:
            presentations = {
                "ready": ("Prêt à être lancé", COLORS["success"], "Lancer", True),
                "build_required": ("Construction nécessaire", COLORS["warning"], "Construire et démarrer", True),
                "dependencies_missing": ("Dépendances à installer", COLORS["warning"], "Préparer le projet", True),
                "unknown": (
                    "Projet non pris en charge automatiquement",
                    COLORS["subtle"],
                    "Relancer l'analyse",
                    True,
                ),
                "error": (
                    "Analyse interrompue",
                    COLORS["danger"],
                    "Réessayer",
                    True,
                ),
            }
            if state in presentations:
                status_label, status_color, primary_text, primary_enabled = presentations[state]
                primary_visible = bool(primary_text)
            if value(analysis, "launch_profiles", ()):
                status_state = "ready"
                status_label = "Mode de lancement disponible"
                status_color = COLORS["success"]
                primary_text = "Lancer"
                primary_enabled = True
                primary_visible = True
        self.detail_status.setText(status_label)
        self.detail_status.setProperty("state", status_state)
        self.detail_status.setStyleSheet("")
        self.detail_status.style().unpolish(self.detail_status)
        self.detail_status.style().polish(self.detail_status)
        self.detail_status.setToolTip(status_label)
        self.detail_primary.setText(primary_text or "Action indisponible")
        self.detail_primary.setEnabled(primary_enabled)
        self.detail_primary.setVisible(primary_visible)

        clear_layout(self.project_detail_content)
        compact_detail = self.width() < 1120
        detail_preview = site_preview.existing_preview(self.store.data_dir, path)
        if detail_preview:
            shot = QLabel()
            shot.setObjectName("DetailPreview")
            shot.setPixmap(
                project_thumbnail(
                    detail_preview,
                    path,
                    display_name,
                    QSize(384, 240),
                    max(1.0, float(self.devicePixelRatioF())),
                )
            )
            shot.setToolTip("Aperçu pris au dernier lancement du site")
            self.project_detail_content.addWidget(shot, 0, Qt.AlignmentFlag.AlignLeft)
        facts, facts_layout = self._detail_card("En bref")
        facts_grid = QGridLayout()
        facts_grid.setHorizontalSpacing(28)
        facts_grid.setVerticalSpacing(2)
        url = str(value(active, "url", value(entry, "lastUrl", "")))
        technical_url = str(value(active, "loopback_url", ""))
        port = str(value(active, "port", value(entry, "lastPort", "")))
        framework = str(value(analysis, "framework", value(entry, "projectType", "")))
        serve_path = str(
            value(active, "serve_path", value(analysis, "serve_path", value(entry, "servePath", "")))
        )
        if serve_path in {"", "None"}:
            # Un serveur (Node, Vite…) sert depuis le dossier du projet lui-même.
            serve_path = path
        uptime = "Non disponible"
        if active is not None:
            from .components import format_uptime

            uptime = format_uptime(value(active, "started_at", ""))
        if compact_detail:
            facts_grid.addWidget(self._detail_fact("Adresse locale", url), 0, 0)
            facts_grid.addWidget(self._detail_fact("Port", port), 0, 1)
            facts_grid.addWidget(
                self._detail_fact("Durée", uptime, value_attr="detail_uptime_value"), 1, 0
            )
            facts_grid.addWidget(self._detail_fact("Technologie", framework), 1, 1)
            facts_grid.addWidget(self._detail_fact("Dossier servi", serve_path), 2, 0, 1, 2)
            facts_grid.addWidget(
                self._detail_fact("Mode de lancement", self._launch_mode_label(active, path)),
                3,
                0,
                1,
                2,
            )
            technical_row, technical_span = 4, 2
        else:
            facts_grid.addWidget(self._detail_fact("Adresse locale", url), 0, 0)
            facts_grid.addWidget(self._detail_fact("Port", port), 0, 1)
            facts_grid.addWidget(
                self._detail_fact("Durée", uptime, value_attr="detail_uptime_value"), 0, 2
            )
            facts_grid.addWidget(self._detail_fact("Technologie", framework), 1, 0)
            facts_grid.addWidget(self._detail_fact("Dossier servi", serve_path), 1, 1, 1, 2)
            facts_grid.addWidget(
                self._detail_fact("Mode de lancement", self._launch_mode_label(active, path)),
                2,
                0,
                1,
                3,
            )
            technical_row, technical_span = 3, 3
        if technical_url and technical_url != url:
            facts_grid.addWidget(
                self._detail_fact("Adresse technique", technical_url),
                technical_row,
                0,
                1,
                technical_span,
            )
        facts_layout.addLayout(facts_grid)
        if path in self.changed_projects:
            changed = QLabel(
                "Modifications détectées depuis la dernière référence. "
                "ServerPilot ne reconstruira rien sans votre accord."
            )
            changed.setObjectName("ChangeBadge")
            changed.setWordWrap(True)
            facts_layout.addWidget(changed)
        self.project_detail_content.addWidget(facts)
        self._detail_log_view = None
        self._detail_log_path = ""
        log_path = str(value(active, "log_path", "")) if active is not None else ""
        if log_path:
            logs_card, logs_layout = self._detail_card("Logs en direct")
            log_view = QTextEdit()
            log_view.setObjectName("LiveLog")
            log_view.setReadOnly(True)
            log_view.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            log_view.setFixedHeight(190)
            log_view.setPlaceholderText("En attente des premières lignes du serveur…")
            logs_layout.addWidget(log_view)
            full_logs = QPushButton("Ouvrir les logs complets")
            full_logs.setObjectName("LinkButton")
            full_logs.clicked.connect(lambda: self.show_logs(str(value(active, "id", ""))))
            logs_layout.addWidget(full_logs, 0, Qt.AlignmentFlag.AlignLeft)
            self.project_detail_content.addWidget(logs_card)
            self._detail_log_view = log_view
            self._detail_log_path = log_path
            self._detail_log_text = None
            QTimer.singleShot(0, self._refresh_detail_log)

        diagnostic, diagnostic_layout = self._detail_card("Diagnostic")
        diagnostic_text = str(value(analysis, "diagnostic", "Analyse du projet en cours…"))
        conclusion = QLabel(diagnostic_text or "Aucun diagnostic disponible.")
        conclusion.setWordWrap(True)
        diagnostic_layout.addWidget(conclusion)
        duration_ms = safe_int(value(analysis, "analysis_duration_ms", 0), 0)
        if duration_ms:
            origin = (
                "Analyse déjà à jour"
                if bool(value(analysis, "from_cache", False))
                else "Analysé"
            )
            duration = (
                f"{duration_ms} ms"
                if duration_ms < 1000
                else f"{duration_ms / 1000:.1f} s".replace(".", ",")
            )
            analysis_meta = QLabel(f"{origin} en {duration}")
            analysis_meta.setObjectName("Muted")
            diagnostic_layout.addWidget(analysis_meta)
        issues = tuple(value(analysis, "issues", ()) or ())
        for issue in issues:
            issue_message = str(value(issue, "message", "")).strip()
            if issue_message and issue_message != diagnostic_text:
                issue_text = QLabel(issue_message)
                issue_text.setWordWrap(True)
                issue_text.setObjectName("Muted")
                diagnostic_layout.addWidget(issue_text)
            issue_action = str(value(issue, "action", ""))
            issue_label = str(value(issue, "action_label", "Corriger"))
            action_callback: Callable[[], None] | None = None
            if issue_action in {
                "installer_dependances",
                "install_dependencies",
            }:
                action_callback = lambda current=path: self.start_server(current)
            elif issue_action in {
                "reconstruire",
                "construire_projet",
                "build_project",
                "rebuild_project",
            }:
                action_callback = lambda current=path: self.rebuild_project(current)
            elif issue_action in {
                "configurer_lancement",
                "configurer_commande",
                "corriger_package",
                "resoudre_lockfiles",
            }:
                action_callback = lambda current=path: self.configure_launch(current)
            elif issue_action == "ouvrir_dossier":
                action_callback = lambda current=path: self.reveal_in_finder(current)
            elif issue_action == "locate_project":
                action_callback = lambda current=path: self.relocate_project(current)
            elif issue_action in {"reconnect_volume", "retry_analysis"}:
                action_callback = lambda current=path: self.reanalyze_project(current)
            if action_callback is not None:
                repair = QPushButton(issue_label)
                repair.setObjectName("PrimaryButton")
                repair.clicked.connect(action_callback)
                diagnostic_layout.addWidget(repair, 0, Qt.AlignmentFlag.AlignLeft)
            elif issue_label:
                manual = QLabel(f"Action manuelle : {issue_label}")
                manual.setObjectName("Muted")
                diagnostic_layout.addWidget(manual)
        technical = QTextEdit()
        technical.setReadOnly(True)
        technical.setMaximumHeight(170)
        technical.setPlainText(self._technical_project_details(analysis))
        technical.setVisible(technical_expanded)
        self.detail_technical = technical
        details_button = QPushButton("Afficher les détails techniques")
        details_button.setObjectName("LinkButton")
        if technical_expanded:
            details_button.setText("Masquer les détails techniques")
        details_button.clicked.connect(
            lambda checked=False, button=details_button, box=technical: self._toggle_details(button, box)
        )
        diagnostic_layout.addWidget(details_button, 0, Qt.AlignmentFlag.AlignLeft)
        diagnostic_layout.addWidget(technical)
        history_card, history_layout = self._detail_card("Historique")
        self._detail_history_boxes = []
        project_events = [
            event
            for event in self.activity_journal.recent(300)
            if str(event.get("project", "")).strip() == Path(path).name
        ][:8]
        for event in project_events:
            history_layout.addWidget(self._project_event_row(event))
        history = value(entry, "buildHistory", [])
        if isinstance(history, list) and history:
            builds_title = QLabel("Constructions")
            builds_title.setObjectName("Hint")
            history_layout.addWidget(builds_title)
            for build in history[:10]:
                history_row = self._build_history_row(build)
                history_layout.addWidget(history_row)
        if not project_events and not (isinstance(history, list) and history):
            empty = QLabel("Aucun lancement enregistré pour l'instant.")
            empty.setObjectName("Muted")
            history_layout.addWidget(empty)
        identity_card, identity_layout = self._detail_card("Identité")
        name_label = QLabel("Nom affiché")
        name_label.setObjectName("Hint")
        identity_layout.addWidget(name_label)
        self.detail_name_input = QLineEdit(pending_name if pending_name is not None else display_name)
        identity_layout.addWidget(self.detail_name_input)
        tags_label = QLabel("Étiquettes séparées par des virgules")
        tags_label.setObjectName("Hint")
        identity_layout.addWidget(tags_label)
        self.detail_tags_input = QLineEdit(
            pending_tags if pending_tags is not None else ", ".join(str(tag) for tag in tags)
        )
        self.detail_tags_input.setPlaceholderText("client, vitrine, personnel")
        identity_layout.addWidget(self.detail_tags_input)
        save = QPushButton("Enregistrer")
        save.clicked.connect(self._save_project_details)
        identity_layout.addWidget(save, 0, Qt.AlignmentFlag.AlignLeft)
        actions, actions_layout = self._detail_card("Actions")
        finder = QPushButton("Afficher dans Finder")
        finder.clicked.connect(lambda: self.reveal_in_finder(path))
        actions_layout.addWidget(finder)
        if url:
            copy = QPushButton("Copier l'adresse")
            copy.clicked.connect(lambda: self._copy_text(url, "Adresse copiée."))
            actions_layout.addWidget(copy)
        rebuild = QPushButton("Reconstruire puis relancer")
        rebuild.setEnabled(bool(value(analysis, "build_command", None)))
        rebuild.clicked.connect(lambda: self.rebuild_project(path))
        actions_layout.addWidget(rebuild)
        changes = QPushButton("Vérifier les changements")
        changes.setToolTip("Comparer les fichiers avec la dernière référence")
        changes.clicked.connect(lambda: self.check_project_changes(path))
        actions_layout.addWidget(changes)
        configure = QPushButton("Configurer le lancement")
        configure.setEnabled(
            analysis is not None
            and (
                bool(value(analysis, "launch_profiles", ()))
                or (Path(path) / "package.json").is_file()
                or self._saved_launch_profile(path) is not None
            )
        )
        configure.clicked.connect(lambda: self.configure_launch(path))
        actions_layout.addWidget(configure)
        remote_snapshot = (
            self._remote_share_for_server(str(value(active, "id", "")))
            if active is not None
            else None
        )
        remote = QPushButton(
            "Gérer le partage"
            if remote_snapshot is not None
            else "Partager sur Internet"
            if active is not None
            else "Lancer puis partager"
        )
        remote.setToolTip("Créer un lien HTTPS temporaire protégé par un code")
        remote.clicked.connect(lambda: self.share_project(path))
        actions_layout.addWidget(remote)
        if active is not None:
            mobile = QPushButton("Aperçu sur téléphone")
            mobile.setToolTip("Ouvrir temporairement ce site sur le réseau Wi-Fi")
            mobile.clicked.connect(
                lambda: self.toggle_mobile_preview(str(value(active, "id", "")))
            )
            actions_layout.addWidget(mobile)
            stop = QPushButton("Arrêter le site")
            stop.setObjectName("DangerButton")
            stop.clicked.connect(lambda: self.stop_server(str(value(active, "id", ""))))
            actions_layout.addWidget(stop)
        if compact_detail:
            columns = QVBoxLayout()
            columns.setSpacing(12)
            columns.addWidget(diagnostic)
            columns.addWidget(actions)
            columns.addWidget(history_card)
            columns.addWidget(identity_card)
        else:
            columns = QHBoxLayout()
            columns.setSpacing(12)
            left = QVBoxLayout()
            left.setSpacing(12)
            left.addWidget(diagnostic)
            left.addWidget(history_card)
            left.addStretch()
            right = QVBoxLayout()
            right.setSpacing(12)
            right.addWidget(identity_card)
            right.addWidget(actions)
            right.addStretch()
            columns.addLayout(left, 2)
            columns.addLayout(right, 1)
        self.project_detail_content.addLayout(columns)
        self.project_detail_content.addStretch()
        show_layout_widgets(self.project_detail_content)
        if focused_field:
            field = self.detail_name_input if focused_field == "name" else self.detail_tags_input

            def restore_focus(current=field, position=cursor_position) -> None:
                current.setFocus()
                current.setCursorPosition(position)

            QTimer.singleShot(0, restore_focus)
        QTimer.singleShot(
            0,
            lambda position=scroll_position: self.project_detail_scroll.verticalScrollBar().setValue(
                position
            ),
        )

    def _update_detail_uptime(self, active: Any) -> None:
        label = getattr(self, "detail_uptime_value", None)
        if label is None:
            return
        if active is None:
            label.setText("Non disponible")
            return
        from .components import format_uptime

        label.setText(format_uptime(value(active, "started_at", "")))

    @staticmethod
    def _technical_project_details(analysis: Any) -> str:
        if analysis is None:
            return "L'analyse n'est pas encore terminée."
        lines = [
            f"État : {state_value(analysis)}",
            f"Framework : {value(analysis, 'framework', 'non détecté')}",
            f"Gestionnaire : {value(analysis, 'package_manager', 'non détecté') or 'non détecté'}",
        ]
        for name, label in (("install_command", "Installation"), ("build_command", "Construction")):
            command = value(analysis, name, None)
            if command:
                lines.append(f"{label} : {' '.join(command)}")
        for profile in tuple(value(analysis, "launch_profiles", ()) or ()):
            lines.append(
                f"{value(profile, 'label', 'Lancement')} : "
                + " ".join(str(argument) for argument in value(profile, "command", ()))
            )
        return "\n".join(lines)

    def _build_history_row(self, build: Any) -> QWidget:
        row = QFrame()
        row.setObjectName("HistoryRow")
        layout = QVBoxLayout(row)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(5)
        succeeded = bool(value(build, "succeeded", value(build, "success", False)))
        top = QHBoxLayout()
        result_row = QHBoxLayout()
        result_icon = QLabel()
        result_icon.setPixmap(
            ui_pixmap("check-circle" if succeeded else "error-circle", 16)
        )
        result_row.addWidget(result_icon)
        result = QLabel("Réussie" if succeeded else "Échec")
        result.setObjectName("ProjectStatus")
        result.setStyleSheet(f"color: {COLORS['success'] if succeeded else COLORS['danger']};")
        result_row.addWidget(result)
        top.addLayout(result_row)
        top.addStretch()
        timestamp = value(build, "finishedAt", value(build, "timestamp", value(build, "createdAt", "")))
        duration = value(build, "durationSeconds", value(build, "duration_seconds", None))
        meta = QLabel(f"{self._format_build_date(timestamp)} · {self._format_build_duration(duration)}")
        meta.setObjectName("Muted")
        top.addWidget(meta)
        layout.addLayout(top)
        summary = QLabel(str(value(build, "summary", "Construction terminée.")))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        details_text = str(value(build, "details", value(build, "output", ""))).strip()
        if details_text:
            details = QTextEdit()
            details.setReadOnly(True)
            details.setMaximumHeight(150)
            details.setPlainText(details_text)
            build_key = "|".join(
                (
                    str(value(build, "finishedAt", value(build, "timestamp", ""))),
                    str(value(build, "summary", "")),
                )
            )
            details.setProperty("buildKey", build_key)
            details.setVisible(build_key in self._expanded_detail_build_keys)
            self._detail_history_boxes.append(details)
            toggle = QPushButton("Afficher les détails techniques")
            toggle.setObjectName("LinkButton")
            if details.isVisible():
                toggle.setText("Masquer les détails techniques")
            toggle.clicked.connect(
                lambda checked=False, button=toggle, box=details: self._toggle_details(button, box)
            )
            layout.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(details)
        return row

    def _detail_primary_action(self) -> None:
        if not self.selected_project_path:
            return
        analysis = self.project_analyses.get(self.selected_project_path)
        if (
            state_value(analysis) in {"unknown", "error"}
            and not value(analysis, "launch_profiles", ())
            and self._saved_launch_profile(self.selected_project_path) is None
        ):
            self.reanalyze_project(self.selected_project_path)
            return
        self._project_primary_action(self.selected_project_path)
        self._refresh_project_detail()

    def _save_project_details(self) -> None:
        path = self.selected_project_path
        if not path:
            return
        display_name = self.detail_name_input.text().strip()
        tags: list[str] = []
        for raw in self.detail_tags_input.text().split(","):
            tag = raw.strip()[:24]
            if tag and tag.casefold() not in {item.casefold() for item in tags}:
                tags.append(tag)
            if len(tags) == 8:
                break
        updater = getattr(self.store, "update_project_details", None)
        try:
            if callable(updater):
                updater(path, display_name=display_name, tags=tags)
            else:
                self.store.add_project(path, {"displayName": display_name, "tags": tags})
        except Exception as exc:
            QMessageBox.warning(self, "Identité non enregistrée", str(exc))
            return
        self.statusBar().showMessage("Identité du projet enregistrée.", 3500)
        self.refresh_all()

    def _copy_text(self, text: str, message: str) -> None:
        QGuiApplication.clipboard().setText(text)
        self.statusBar().showMessage(message, 2500)

    def _manager_servers(self) -> list[Any]:
        servers = getattr(self.manager, "active_servers", [])
        if callable(servers):
            servers = servers()
        return list(servers or [])

    @staticmethod
    def _canonical_project_path(path: str) -> str:
        try:
            return str(Path(path).expanduser().resolve())
        except (OSError, RuntimeError):
            return str(Path(path).expanduser())

    def _active_server_for_path(self, path: str) -> Any | None:
        canonical = self._canonical_project_path(path)
        return next(
            (
                server
                for server in self._manager_servers()
                if self._canonical_project_path(
                    str(value(server, "project_path", ""))
                )
                == canonical
            ),
            None,
        )

    def _remote_share_for_server(self, server_id: str) -> Any | None:
        if self.remote_shares is None or not server_id:
            return None
        try:
            return self.remote_shares.share_for(server_id)
        except Exception:
            return None

    @staticmethod
    def _server_can_be_shared(server: Any | None) -> bool:
        return server is not None and str(
            value(server, "status", "")
        ).lower() in {"running", "healthy", "active"}

    def _library(self) -> list[Any]:
        entries = getattr(self.store, "library", None)
        if callable(entries):
            entries = entries()
        if entries is None:
            entries = getattr(self.store, "history", None)
            if callable(entries):
                entries = entries()
        if entries is None and hasattr(self.store, "load_history"):
            entries = self.store.load_history()
        return list(entries or [])

    def _workspaces(self) -> list[Any]:
        loader = getattr(self.store, "list_workspaces", None)
        if not callable(loader):
            return []
        try:
            return list(loader() or [])
        except Exception:
            return []

    def _build_menu_snapshot(self, servers: list[Any]) -> dict[str, Any]:
        active: list[dict[str, Any]] = []
        active_paths: set[str] = set()
        for server in servers:
            raw_path = str(value(server, "project_path", ""))
            if not raw_path:
                continue
            canonical = self._canonical_project_path(raw_path)
            if canonical in active_paths:
                continue
            active_paths.add(canonical)
            active.append(
                {
                    "server_id": str(value(server, "id", "")),
                    "name": str(value(server, "project_name", Path(canonical).name))
                    or "Site local",
                    "path": canonical,
                    "port": value(server, "port", ""),
                    "url": str(value(server, "url", "")),
                    "status": str(value(server, "status", "")),
                    "shared": bool(
                        self._remote_share_for_server(str(value(server, "id", "")))
                    ),
                }
            )

        quick: list[dict[str, Any]] = []
        seen = set(active_paths)
        for entry in self._library():
            last_started = value(
                entry,
                "lastStartedAt",
                "",
            ) or value(entry, "last_started_at", "")
            if not bool(value(entry, "favorite", False)) and not last_started:
                continue
            raw_path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if not raw_path:
                continue
            canonical = self._canonical_project_path(raw_path)
            if canonical in seen:
                continue
            seen.add(canonical)
            quick.append(
                {
                    "name": str(
                        value(
                            entry,
                            "displayName",
                            value(entry, "projectName", Path(canonical).name),
                        )
                    )
                    or "Projet local",
                    "path": canonical,
                    "exists": Path(canonical).is_dir(),
                }
            )
            if len(quick) == 5:
                break
        return {
            "active_count": len(active),
            "active": tuple(active),
            "quick": tuple(quick),
        }

    def menu_snapshot(self) -> dict[str, Any]:
        return {
            "active_count": int(self._menu_snapshot.get("active_count", 0)),
            "active": tuple(dict(item) for item in self._menu_snapshot.get("active", ())),
            "quick": tuple(dict(item) for item in self._menu_snapshot.get("quick", ())),
        }

    def _workspace(self, workspace_id: str) -> Any | None:
        return next(
            (
                workspace
                for workspace in self._workspaces()
                if str(value(workspace, "id", "")) == str(workspace_id)
            ),
            None,
        )

    def create_workspace(self) -> None:
        self.edit_workspace("")

    def edit_workspace(self, workspace_id: str) -> None:
        from serverpilot_local.core.models import WorkspaceRecord

        existing = self._workspace(workspace_id) if workspace_id else None
        dialog = QDialog(self)
        dialog.setWindowTitle("Modifier l'espace" if existing else "Nouvel espace")
        dialog.setMinimumSize(560, 480)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        title = QLabel("Nom de l'espace")
        title.setObjectName("Hint")
        layout.addWidget(title)
        name_input = QLineEdit(str(value(existing, "name", "")))
        name_input.setPlaceholderText("Ex. Cabinet avocat")
        layout.addWidget(name_input)
        projects_label = QLabel("Projets dans cet espace")
        projects_label.setObjectName("Hint")
        layout.addWidget(projects_label)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        project_layout = QVBoxLayout(body)
        project_layout.setContentsMargins(0, 0, 4, 0)
        selected_paths = set(value(existing, "project_paths", ()) or ())
        checkboxes: list[tuple[str, QCheckBox]] = []
        for entry in self._library():
            path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if not path:
                continue
            label = str(
                value(entry, "displayName", value(entry, "projectName", Path(path).name))
            )
            checkbox = QCheckBox(label)
            checkbox.setToolTip(path)
            checkbox.setChecked(path in selected_paths)
            project_layout.addWidget(checkbox)
            checkboxes.append((path, checkbox))
        project_layout.addStretch()
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Enregistrer")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annuler")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name = " ".join(name_input.text().split()).strip()
        if not name:
            QMessageBox.warning(self, "Nom manquant", "Donnez un nom a cet espace.")
            return
        paths = tuple(path for path, checkbox in checkboxes if checkbox.isChecked())
        saver = getattr(self.store, "save_workspace", None)
        if not callable(saver):
            return
        try:
            saver(
                WorkspaceRecord(
                    id=str(value(existing, "id", "")) or str(uuid.uuid4()),
                    name=name,
                    project_paths=paths,
                    created_at=str(value(existing, "created_at", "")) or datetime.now().astimezone().isoformat(),
                    updated_at=datetime.now().astimezone().isoformat(),
                )
            )
        except Exception as exc:
            QMessageBox.warning(self, "Espace non enregistre", str(exc))
            return
        self.refresh_all()

    def delete_workspace(self, workspace_id: str) -> None:
        workspace = self._workspace(workspace_id)
        if workspace is None:
            return
        answer = QMessageBox.question(
            self,
            "Supprimer cet espace",
            "Les projets et les sites actifs resteront intacts. Seul le regroupement "
            "sera supprime.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        remover = getattr(self.store, "delete_workspace", None)
        if callable(remover):
            remover(workspace_id)
        self.refresh_all()

    def _fill_workspaces(self) -> None:
        clear_layout(self.workspaces_list)
        workspaces = self._workspaces()
        entries = {
            str(value(entry, "projectPath", value(entry, "project_path", ""))): entry
            for entry in self._library()
        }
        active_paths = set(self._active_by_path())
        for workspace in workspaces:
            paths = list(value(workspace, "project_paths", ()) or ())
            names = [
                str(
                    value(
                        entries.get(path, {}),
                        "displayName",
                        value(entries.get(path, {}), "projectName", Path(path).name),
                    )
                )
                for path in paths
            ]
            card = WorkspaceCard(
                workspace,
                names,
                sum(path in active_paths for path in paths),
            )
            card.start_requested.connect(self.start_workspace)
            card.stop_requested.connect(self.stop_workspace)
            card.edit_requested.connect(self.edit_workspace)
            card.delete_requested.connect(self.delete_workspace)
            self.workspaces_list.addWidget(card)
        if not workspaces:
            empty = QLabel(
                "Aucun espace pour le moment. Creez-en un pour lancer plusieurs projets "
                "ensemble."
            )
            empty.setObjectName("Muted")
            empty.setWordWrap(True)
            self.workspaces_list.addWidget(empty)
        self.workspaces_list.addStretch()
        show_layout_widgets(self.workspaces_list)

    def start_workspace(self, workspace_id: str) -> None:
        workspace = self._workspace(workspace_id)
        if workspace is None:
            return
        paths = list(value(workspace, "project_paths", ()) or ())
        outcomes: list[str] = []
        previous_open = bool(self.settings.get("open_after_start", True))
        self.settings["open_after_start"] = False
        try:
            for path in paths:
                name = Path(path).name
                if path in self._active_by_path():
                    outcomes.append(f"Déjà actif : {name}")
                    continue
                if not Path(path).is_dir():
                    outcomes.append(f"Action requise : {name} - dossier introuvable")
                    continue
                try:
                    self.start_server(path)
                except Exception as exc:
                    outcomes.append(f"Échec : {name} - {exc}")
                    continue
                if path in self._active_by_path():
                    outcomes.append(f"Démarré : {name}")
                else:
                    outcomes.append(f"Échec : {name}")
        finally:
            self.settings["open_after_start"] = previous_open
        self.refresh_all()
        QMessageBox.information(
            self,
            "Bilan de l'espace",
            "\n".join(outcomes) if outcomes else "Aucun projet dans cet espace.",
        )

    def stop_workspace(self, workspace_id: str) -> None:
        workspace = self._workspace(workspace_id)
        if workspace is None:
            return
        paths = set(value(workspace, "project_paths", ()) or ())
        failures: list[str] = []
        for server in list(self._manager_servers()):
            if str(value(server, "project_path", "")) not in paths:
                continue
            server_id = str(value(server, "id", ""))
            if self.lan_exposure is not None:
                try:
                    self.lan_exposure.stop(server_id)
                except Exception as exc:
                    failures.append(
                        f"{value(server, 'project_name', 'Projet')} (partage : {exc})"
                    )
            share_closed, share_error = self._close_remote_share_before_relaunch(
                server_id
            )
            if not share_closed:
                failures.append(
                    f"{value(server, 'project_name', 'Projet')} "
                    f"(partage Internet : {share_error})"
                )
            try:
                stopped = self.manager.stop(server_id)
            except Exception as exc:
                failures.append(f"{value(server, 'project_name', 'Projet')} ({exc})")
                continue
            if not stopped:
                failures.append(str(value(server, "project_name", "Projet")))
        self.refresh_all()
        if failures:
            QMessageBox.warning(
                self,
                "Arret incomplet",
                "Impossible d'arrêter : " + ", ".join(failures),
            )
        else:
            self.statusBar().showMessage("Tous les sites de l'espace ont été arrêtés.", 5000)

    def _load_settings(self) -> dict[str, Any]:
        defaults = {
            "start_port": 4174,
            "preferred_browser": "Google Chrome",
            "open_after_start": True,
            "stop_on_quit": True,
        }
        saved = getattr(self.store, "settings", None)
        if callable(saved):
            saved = saved()
        if saved is None and hasattr(self.store, "load_settings"):
            saved = self.store.load_settings()
        if isinstance(saved, dict):
            defaults.update(saved)
        return defaults

    def _ensure_site_previews(self, servers: list[Any]) -> None:
        """Capture un aperçu pour chaque site en ligne qui n'en a pas de récent."""
        if site_preview.find_browser() is None:
            return
        data_dir = Path(self.store.data_dir)
        for server in servers:
            if str(value(server, "status", "running")).lower() != "running":
                continue
            project_path = str(value(server, "project_path", ""))
            url = str(value(server, "loopback_url", "") or value(server, "url", ""))
            if not project_path or not url:
                continue
            key = self._canonical_project_path(project_path)
            if key in self._preview_in_progress:
                continue
            if time.time() - self._preview_failed_at.get(key, 0.0) < 600:
                continue
            try:
                started = datetime.fromisoformat(
                    str(value(server, "started_at", "")).replace("Z", "+00:00")
                ).timestamp()
            except ValueError:
                started = 0.0
            destination = site_preview.preview_path(data_dir, key)
            if not site_preview.preview_is_stale(destination, started):
                continue
            self._preview_in_progress.add(key)
            notifier = self._preview_notifier

            def capture(
                url: str = url, destination: Path = destination, key: str = key
            ) -> None:
                try:
                    site_preview.capture_preview(url, destination)
                except Exception:
                    notifier.finished.emit(key, False)
                else:
                    notifier.finished.emit(key, True)

            threading.Thread(
                target=capture, name="serverpilot-site-preview", daemon=True
            ).start()

    def _site_preview_finished(self, key: str, succeeded: bool) -> None:
        self._preview_in_progress.discard(key)
        if not succeeded:
            self._preview_failed_at[key] = time.time()
            return
        self._preview_failed_at.pop(key, None)
        if self._closing or self._quit_requested:
            return
        self._fill_projects()
        if self.selected_project_path and (
            self._canonical_project_path(self.selected_project_path) == key
        ):
            self._detail_render_signature = None
            self.show_project_details(self.selected_project_path)

    def refresh_all(self) -> None:
        servers = self._manager_servers()
        self._ensure_site_previews(servers)
        self._menu_snapshot = self._build_menu_snapshot(servers)
        self.server_cards = []
        self._fill_servers(self.active_list, servers, overview=False)
        self._fill_projects()
        self._fill_workspaces()
        self._fill_sidebar_spaces()
        self._fill_health()
        self._fill_activity()

        self._update_global_status()
        if self.selected_project_path and self.pages.currentIndex() == 6:
            self._refresh_project_detail()

    def _refresh_detail_log(self) -> None:
        """Affiche les dernières lignes du serveur dans la fiche, sans bloquer."""
        view = getattr(self, "_detail_log_view", None)
        path = getattr(self, "_detail_log_path", "")
        if view is None or not path or self.pages.currentIndex() != 6:
            return
        try:
            with open(path, "rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 12_000))
                raw = handle.read().decode("utf-8", errors="replace")
        except (OSError, RuntimeError):
            return
        lines = raw.splitlines()[-60:]
        text = "\n".join(line for line in lines if not line.startswith("[ServerPilot] Démarrage de"))
        if text == getattr(self, "_detail_log_text", None):
            return
        self._detail_log_text = text
        try:
            bar = view.verticalScrollBar()
            at_bottom = bar.value() >= bar.maximum() - 4
            view.setPlainText(text)
            if at_bottom:
                bar.setValue(bar.maximum())
        except RuntimeError:
            # La fiche a été redessinée entre-temps.
            self._detail_log_view = None

    def _project_event_row(self, event: dict[str, Any]) -> QWidget:
        """Une ligne d'historique dans la fiche du projet : point, titre, date."""
        colors = {
            "success": COLORS["success"],
            "failure": COLORS["danger"],
            "cancelled": COLORS["warning"],
            "info": COLORS["subtle"],
        }
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(8)
        layout.addWidget(StatusDot(colors.get(str(event.get("result")), COLORS["subtle"])))
        event_type = str(event.get("type", ""))
        title = ACTIVITY_LABELS.get(
            event_type, event_type.replace("_", " ").capitalize() or "Activité"
        )
        label = QLabel(title)
        summary = str(event.get("summary", "")).strip()
        if summary:
            label.setToolTip(summary)
        layout.addWidget(label, 1)
        try:
            occurred = datetime.fromisoformat(
                str(event.get("timestamp", "")).replace("Z", "+00:00")
            ).astimezone().strftime("%d/%m · %H:%M")
        except ValueError:
            occurred = ""
        when = QLabel(occurred)
        when.setObjectName("Muted")
        layout.addWidget(when)
        return row

    def _fill_activity(self) -> None:
        if not hasattr(self, "activity_list"):
            return
        clear_layout(self.activity_list)
        events = self.activity_journal.recent(100)
        labels = ACTIVITY_LABELS
        colors = {
            "success": COLORS["success"],
            "failure": COLORS["danger"],
            "cancelled": COLORS["warning"],
            "info": COLORS["subtle"],
        }
        for event in events:
            row = QFrame()
            row.setObjectName("SettingsSection")
            layout = QHBoxLayout(row)
            layout.setContentsMargins(14, 11, 14, 11)
            layout.setSpacing(10)
            layout.addWidget(
                StatusDot(colors.get(str(event.get("result")), COLORS["subtle"])),
                0,
                Qt.AlignmentFlag.AlignTop,
            )
            copy = QVBoxLayout()
            copy.setSpacing(2)
            event_type = str(event.get("type", ""))
            title = labels.get(
                event_type,
                event_type.replace("_", " ").capitalize() or "Activité",
            )
            project = str(event.get("project", "")).strip()
            heading = QLabel(f"{title} · {project}" if project else title)
            heading.setObjectName("SectionTitle")
            copy.addWidget(heading)
            summary = str(event.get("summary", "")).strip()
            if summary:
                detail = QLabel(summary)
                detail.setObjectName("Muted")
                detail.setWordWrap(True)
                copy.addWidget(detail)
            try:
                occurred = datetime.fromisoformat(
                    str(event.get("timestamp", "")).replace("Z", "+00:00")
                ).astimezone().strftime("%d/%m/%Y · %H:%M")
            except ValueError:
                occurred = "Date inconnue"
            timestamp = QLabel(occurred)
            timestamp.setObjectName("Eyebrow")
            copy.addWidget(timestamp)
            layout.addLayout(copy, 1)
            self.activity_list.addWidget(row)
        if not events:
            empty = QLabel("Aucune activité enregistrée pour le moment.")
            empty.setObjectName("Muted")
            self.activity_list.addWidget(empty)
        self.activity_list.addStretch()

    def _record_activity(
        self,
        event_type: str,
        project: str,
        summary: str,
        result: str = "info",
    ) -> None:
        try:
            self.activity_journal.record(
                event_type,
                project,
                summary,
                result,
            )
        except (OSError, ValueError):
            return
        self._fill_activity()

    def _manager_recovery_issues(self) -> list[Any]:
        issues = getattr(self.manager, "recovery_issues", [])
        if callable(issues):
            issues = issues()
        return list(issues or [])

    def _fill_health(self) -> None:
        if not hasattr(self, "recovery_list"):
            return
        issues = self._manager_recovery_issues()
        servers = self._manager_servers()
        summary_getter = getattr(self.manager, "health_summary", None)
        summary = summary_getter() if callable(summary_getter) else {
            "healthy": sum(
                str(value(server, "status", "running")) == "running"
                for server in servers
            ),
            "attention": sum(
                str(value(issue, "severity", "")) in {"warning", "error"}
                for issue in issues
            ),
            "repaired": sum(
                bool(value(issue, "resolved_automatically", False))
                for issue in issues
            ),
        }
        healthy = safe_int(summary.get("healthy"), 0)
        attention = safe_int(summary.get("attention"), 0)
        repaired = safe_int(summary.get("repaired"), 0)
        if attention:
            has_error = any(
                str(value(issue, "severity", "")) == "error" for issue in issues
            )
            color = COLORS["danger"] if has_error else COLORS["warning"]
            self.health_summary_title.setText(
                "Certains sites doivent être réparés"
                if has_error
                else "Une action est recommandée"
            )
        elif servers:
            color = COLORS["success"]
            self.health_summary_title.setText("Tout fonctionne normalement")
        else:
            color = COLORS["subtle"]
            self.health_summary_title.setText("Aucun site n'est actuellement surveillé")
        self.health_summary_dot.set_color(color)
        raw_checked_at = str(summary.get("checkedAt") or "")
        try:
            checked_at = datetime.fromisoformat(
                raw_checked_at.replace("Z", "+00:00")
            ).astimezone().strftime("%H:%M")
        except ValueError:
            checked_at = ""
        parts = [
            f"{len(servers)} site{'s' if len(servers) != 1 else ''} surveillé"
            f"{'s' if len(servers) != 1 else ''}",
            f"{healthy} en ligne",
        ]
        if repaired:
            parts.append(
                f"{repaired} réparation{'s' if repaired != 1 else ''} automatique"
                f"{'s' if repaired != 1 else ''}"
            )
        parts.append(
            f"vérifié à {checked_at}" if checked_at else "vérification en attente"
        )
        self.health_summary_meta.setText(" · ".join(parts))

        clear_layout(self.recovery_list)
        if not issues:
            healthy_card = QFrame()
            healthy_card.setObjectName("Card")
            healthy_layout = QHBoxLayout(healthy_card)
            healthy_layout.setContentsMargins(16, 14, 16, 14)
            check = QLabel()
            check.setPixmap(ui_pixmap("check-circle", 20))
            healthy_layout.addWidget(check)
            copy = QVBoxLayout()
            title = QLabel("Aucune action nécessaire")
            title.setObjectName("SectionTitle")
            copy.addWidget(title)
            detail = QLabel(
                "ServerPilot n'a détecté aucun serveur bloqué ni enregistrement obsolète."
            )
            detail.setObjectName("CardMeta")
            detail.setWordWrap(True)
            copy.addWidget(detail)
            healthy_layout.addLayout(copy, 1)
            self.recovery_list.addWidget(healthy_card)
        else:
            active_issues = [
                issue
                for issue in issues
                if str(value(issue, "severity", "")) in {"warning", "error"}
            ]
            resolved_issues = [
                issue
                for issue in issues
                if str(value(issue, "severity", "")) not in {"warning", "error"}
            ]
            for title, selected in (
                ("Actions nécessaires", active_issues),
                ("Réparations récentes", resolved_issues),
            ):
                if not selected:
                    continue
                heading = QLabel(title)
                heading.setObjectName("SectionTitle")
                self.recovery_list.addWidget(heading)
                for issue in selected:
                    card = RecoveryCard(issue)
                    card.action_requested.connect(self._handle_recovery_action)
                    card.logs_requested.connect(self.show_logs)
                    self.recovery_list.addWidget(card)
        self.recovery_list.addStretch()
        show_layout_widgets(self.recovery_list)
        self.recovery_scroll.verticalScrollBar().setValue(0)

    def _run_health_check(self) -> None:
        self._start_health_check(manual=True)

    def _start_health_check(self, *, manual: bool = False) -> None:
        if self.health_worker is not None and self.health_worker.isRunning():
            if manual:
                self.statusBar().showMessage("Une vérification est déjà en cours.", 3000)
            return
        self._health_check_manual = bool(manual)
        if manual:
            self.statusBar().showMessage("Vérification des sites…")
        worker = HealthCheckThread(self.manager, self)
        self.health_worker = worker
        worker.completed.connect(self._health_check_completed)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _health_check_completed(self, error: str) -> None:
        manual = self._health_check_manual
        self._health_check_manual = False
        self.health_worker = None
        if error:
            if manual:
                QMessageBox.warning(self, "Vérification incomplète", error)
            return
        self._reconcile_mobile_exposures()
        self.refresh_all()
        if manual:
            self.statusBar().showMessage("Vérification terminée.", 4000)

    def _reconcile_mobile_exposures(self) -> None:
        if self.lan_exposure is None:
            return
        active_ids = {
            str(value(server, "id", "")) for server in self._manager_servers()
        }
        for exposure in list(self.lan_exposure.exposures):
            server_id = str(value(exposure, "server_id", ""))
            if server_id not in active_ids:
                self.lan_exposure.stop(server_id)
        stale_ids = self.lan_exposure.stop_stale_network_exposures()
        for server_id in stale_ids:
            dialog = self._mobile_dialogs.get(server_id)
            if dialog is not None:
                dialog.reject()
        if stale_ids:
            self.statusBar().showMessage(
                "Le partage téléphone a été arrêté après un changement de réseau.",
                7000,
            )

    def _handle_recovery_action(self, issue_id: str, action: str) -> None:
        issue = next(
            (
                item
                for item in self._manager_recovery_issues()
                if str(value(item, "id", "")) == issue_id
            ),
            None,
        )
        if issue is None:
            self.refresh_all()
            return
        if action == "dismiss":
            dismiss = getattr(self.manager, "dismiss_recovery_issue", None)
            if callable(dismiss):
                dismiss(issue_id)
            self.refresh_all()
            return
        if action == "reveal_data":
            self.reveal_in_finder(str(getattr(self.store, "data_dir", "")))
            return
        if action == "stop_server":
            answer = QMessageBox.question(
                self,
                "Arrêter ce serveur",
                "Le dossier du projet est introuvable. Arrêter le processus encore actif ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Yes:
                server_id = str(value(issue, "server_id", ""))
                self._start_recovery_action(
                    lambda: (
                        (True, "Le serveur a été arrêté.")
                        if self._stop_server_after_closing_share(server_id)
                        else (
                            False,
                            "Le processus n'a pas pu être arrêté en toute sécurité.",
                        )
                    ),
                    "Arrêt du serveur…",
                )
            return
        if action == "restart_project":
            project_path = str(value(issue, "project_path", ""))
            if not Path(project_path).expanduser().is_dir():
                QMessageBox.warning(
                    self,
                    "Projet introuvable",
                    "Le dossier du projet doit être accessible avant de pouvoir le relancer.",
                )
                return
            self._start_recovery_action(
                lambda cancel_event: self._restart_project_from_recovery(
                    project_path,
                    cancel_event,
                ),
                "Relance du projet…",
            )
            return
        if action != "restart_server":
            return
        server = self._find_server(str(value(issue, "server_id", "")))
        if server is None:
            self.refresh_all()
            return
        preferred = safe_int(value(server, "port", 0), self._next_port())
        server_id = str(value(server, "id", ""))

        def restart() -> tuple[bool, str]:
            if not self._stop_server_after_closing_share(server_id):
                return (
                    False,
                    "Le processus actuel n'a pas pu être arrêté en toute sécurité.",
                )
            if not self._restore_previous_server(server, preferred):
                return (
                    False,
                    "Le serveur a été arrêté, mais son redémarrage a échoué. "
                    "Consultez le journal.",
                )
            return True, "Le serveur a été relancé."

        self._start_recovery_action(restart, "Relance du serveur…")

    def _restart_project_from_recovery(
        self,
        project_path: str,
        cancel_event: Any,
    ) -> tuple[bool, str]:
        from serverpilot_local.core.project_analyzer import analyze_project

        if cancel_event.is_set():
            return False, "La relance a été annulée."
        profile = self._saved_launch_profile(project_path)
        preferred = self._last_port_for_path(project_path)
        try:
            if profile is not None:
                if not bool(value(profile, "dependencies_present", True)):
                    return (
                        False,
                        "Les dépendances doivent être installées depuis la fiche du projet.",
                    )
                if cancel_event.is_set():
                    return False, "La relance a été annulée."
                self.manager.start_profile(profile, preferred_port=preferred)
                return True, "Le projet a été relancé."
            analysis = analyze_project(Path(project_path).expanduser().resolve())
            if cancel_event.is_set():
                return False, "La relance a été annulée."
            if state_value(analysis) == "ready":
                self._start_target(analysis.to_target(), preferred)
                return True, "Le projet a été relancé."
            launch_profiles = tuple(value(analysis, "launch_profiles", ()) or ())
            if len(launch_profiles) == 1 and bool(
                value(launch_profiles[0], "dependencies_present", True)
            ):
                self.manager.start_profile(
                    launch_profiles[0],
                    preferred_port=preferred,
                )
                return True, "Le projet a été relancé."
        except Exception as exc:
            return False, f"La relance a échoué : {exc}"
        return (
            False,
            "Ce projet demande une préparation ou un choix de lancement. "
            "Ouvrez sa fiche pour continuer.",
        )

    def _start_recovery_action(
        self,
        operation: Callable[..., tuple[bool, str]],
        progress_message: str,
    ) -> None:
        if (
            self.recovery_action_worker is not None
            and self.recovery_action_worker.isRunning()
        ):
            self.statusBar().showMessage(
                "Une réparation est déjà en cours.",
                3000,
            )
            return
        self.statusBar().showMessage(progress_message)
        worker = RecoveryActionThread(operation, self)
        self.recovery_action_worker = worker
        worker.completed.connect(self._recovery_action_completed)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _recovery_action_completed(self, succeeded: bool, message: str) -> None:
        self.recovery_action_worker = None
        self._reconcile_mobile_exposures()
        self.refresh_all()
        if succeeded:
            self.statusBar().showMessage(message or "Réparation terminée.", 5000)
        else:
            QMessageBox.warning(
                self,
                "Réparation incomplète",
                message or "L'action n'a pas pu être terminée.",
            )

    def _fill_servers(
        self,
        layout: QVBoxLayout,
        servers: list[Any],
        overview: bool,
    ) -> None:
        clear_layout(layout)
        if not servers:
            empty = EmptyState()
            empty.choose_requested.connect(self.choose_project)
            layout.addWidget(empty)
            layout.addStretch()
            show_layout_widgets(layout)
            return
        shown = servers[:4] if overview else servers
        for server in shown:
            shared = bool(
                self.lan_exposure is not None
                and self.lan_exposure.exposure_for(str(value(server, "id", "")))
            )
            internet_shared = bool(
                self._remote_share_for_server(str(value(server, "id", "")))
            )
            card = ServerCard(
                server,
                lan_shared=shared,
                internet_shared=internet_shared,
            )
            card.open_requested.connect(self.open_server)
            card.stop_requested.connect(self.stop_server)
            card.logs_requested.connect(self.show_logs)
            card.copy_requested.connect(self.copy_url)
            card.finder_requested.connect(self.reveal_server)
            card.mobile_requested.connect(self.toggle_mobile_preview)
            card.remote_requested.connect(self.show_remote_share)
            layout.addWidget(card)
            self.server_cards.append(card)
        if overview and len(servers) > 4:
            more = QPushButton(f"Voir les {len(servers) - 4} autres sites")
            more.setObjectName("LinkButton")
            more.clicked.connect(lambda: self._show_page(2))
            layout.addWidget(more, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        show_layout_widgets(layout)

    def _set_project_filter(self, project_filter: str) -> None:
        self.project_filter = project_filter
        button = self.filter_buttons.get(project_filter)
        if button is not None:
            button.setChecked(True)
        self._fill_projects()

    def _active_by_path(self) -> dict[str, Any]:
        return {
            self._canonical_project_path(str(value(server, "project_path", ""))): server
            for server in self._manager_servers()
            if value(server, "project_path", "")
        }

    def _stale_library_entries(
        self, entries: list[Any], active_by_path: dict[str, Any]
    ) -> dict[str, str]:
        """Map project path -> reason, for dead entries that are not running."""
        stale: dict[str, str] = {}
        for entry in entries:
            path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if not path or self._canonical_project_path(path) in active_by_path:
                continue
            reason = stale_reason(path)
            if reason is not None:
                stale[path] = reason
        return stale

    def show_workspace_projects(self, workspace_id: str | None) -> None:
        self.project_workspace = workspace_id or None
        self.project_filter = "all"
        button = self.filter_buttons.get("all")
        if button is not None:
            button.setChecked(True)
        self._show_page(0)

    def _workspace_paths(self, workspace_id: str | None) -> set[str] | None:
        if not workspace_id:
            return None
        for workspace in self._workspaces():
            if str(value(workspace, "id", "")) == workspace_id:
                return {
                    self._canonical_project_path(str(path))
                    for path in (value(workspace, "project_paths", ()) or ())
                }
        return None

    def _fill_sidebar_spaces(self) -> None:
        layout = getattr(self, "sidebar_spaces", None)
        if layout is None:
            return
        clear_layout(layout)
        self._space_buttons = {}
        visible = {
            self._canonical_project_path(
                str(value(entry, "projectPath", value(entry, "project_path", "")))
            )
            for entry in self._library()
            if stale_reason(str(value(entry, "projectPath", value(entry, "project_path", "")))) is None
        }
        for workspace in self._workspaces():
            workspace_id = str(value(workspace, "id", ""))
            paths = {
                self._canonical_project_path(str(path))
                for path in (value(workspace, "project_paths", ()) or ())
            }
            count = len(paths & visible)
            if not workspace_id or not count:
                continue
            button = QPushButton(f"{value(workspace, 'name', 'Espace')}")
            button.setObjectName("SpaceLink")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setChecked(
                workspace_id == self.project_workspace and self.pages.currentIndex() == 0
            )
            button.setToolTip(f"{count} projet{'s' if count != 1 else ''}")
            button.setProperty("count", str(count))
            button.setText(f"{value(workspace, 'name', 'Espace')}   {count}")
            button.clicked.connect(
                lambda checked=False, current=workspace_id: self.show_workspace_projects(current)
            )
            layout.addWidget(button)
            self._space_buttons[workspace_id] = button

    def _gallery_geometry(self) -> tuple[int, int]:
        scroll = getattr(self, "projects_scroll", None)
        width = scroll.viewport().width() - 6 if scroll is not None else 900
        width = max(GALLERY_MIN_CARD, width)
        columns = max(1, (width + GALLERY_GAP) // (GALLERY_MIN_CARD + GALLERY_GAP))
        card_width = (width - GALLERY_GAP * (columns - 1)) // columns
        return columns, min(card_width, GALLERY_MAX_CARD)

    def _set_project_view(self, view: str) -> None:
        if view not in {"grid", "list"}:
            return
        self.project_view = view
        button = self.view_buttons.get(view)
        if button is not None:
            button.setChecked(True)
        if isinstance(self.settings, dict):
            self.settings["project_view"] = view
            saver = getattr(self.store, "save_settings", None)
            if callable(saver):
                try:
                    saver(self.settings)
                except Exception:
                    pass
        self._fill_projects()

    def _live_hero(self, active_by_path: dict[str, Any]) -> QWidget | None:
        running = [
            (path, server)
            for path, server in active_by_path.items()
            if str(value(server, "status", "running")).lower() == "running"
        ]
        if not running:
            return None
        running.sort(key=lambda item: str(value(item[1], "started_at", "")), reverse=True)
        path, server = running[0]
        entry = next(
            (
                item
                for item in self._library()
                if self._canonical_project_path(
                    str(value(item, "projectPath", value(item, "project_path", "")))
                ) == path
            ),
            None,
        )
        fallback = str(value(server, "project_name", "")) or Path(path).name
        name = (
            str(value(entry, "displayName", "") or value(entry, "projectName", "") or fallback)
            if entry is not None
            else fallback
        )
        analysis = self.project_analyses.get(path)
        hero = LiveSiteHero(
            name,
            path,
            server,
            preview=site_preview.existing_preview(self.store.data_dir, path),
            framework=str(value(analysis, "framework", "")),
            shared=bool(self._remote_share_for_server(str(value(server, "id", "")))),
            others=len(running) - 1,
        )
        hero.open_requested.connect(self._open_url)
        hero.share_requested.connect(self.share_project)
        hero.details_requested.connect(self.show_project_details)
        hero.stop_requested.connect(self.stop_server)
        return hero

    def _toggle_stale_projects(self) -> None:
        self.show_stale_projects = not self.show_stale_projects
        if self.show_stale_projects:
            stale = self._stale_library_entries(self._library(), self._active_by_path())
            pending = [path for path in stale if path not in self.project_analyses]
            if pending:
                self._start_library_analysis(pending)
        self._fill_projects()

    def remove_stale_projects(self) -> None:
        stale = self._stale_library_entries(self._library(), self._active_by_path())
        if not stale:
            return
        count = len(stale)
        answer = QMessageBox.question(
            self,
            "Retirer les projets masqués",
            f"Retirer {count} projet{'s' if count != 1 else ''} de la liste "
            f"({describe_stale(stale.values())}) ?\n\n"
            "Aucun fichier n'est supprimé de votre Mac. Vous pourrez rajouter "
            "un dossier à tout moment.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        for path in stale:
            self.store.remove_project(path)
        self.show_stale_projects = False
        self.refresh_all()

    def _stale_banner(self, stale: dict[str, str]) -> QFrame:
        banner = QFrame()
        banner.setObjectName("StaleBanner")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(12, 8, 8, 8)
        layout.setSpacing(8)
        count = len(stale)
        verb = "affichés" if self.show_stale_projects else "masqués"
        text = QLabel(
            f"<b>{count} projet{'s' if count != 1 else ''} {verb if count != 1 else verb[:-1]}</b>"
            f" · {describe_stale(stale.values())}. Rien n'est supprimé."
        )
        text.setObjectName("StaleBannerText")
        text.setWordWrap(True)
        layout.addWidget(text, 1)
        toggle = QPushButton("Masquer" if self.show_stale_projects else "Afficher")
        toggle.clicked.connect(self._toggle_stale_projects)
        layout.addWidget(toggle)
        remove = QPushButton("Retirer de la liste")
        remove.clicked.connect(self.remove_stale_projects)
        layout.addWidget(remove)
        return banner

    def _fill_projects(self, *_args) -> None:
        self._last_gallery_geometry = self._gallery_geometry()
        clear_layout(self.projects_list)
        entries = self._library()
        active_by_path = self._active_by_path()
        stale = self._stale_library_entries(entries, active_by_path)
        workspace_paths = self._workspace_paths(self.project_workspace)
        if self.project_workspace and workspace_paths is None:
            self.project_workspace = None
        if workspace_paths is not None:
            entries = [
                entry
                for entry in entries
                if self._canonical_project_path(
                    str(value(entry, "projectPath", value(entry, "project_path", "")))
                ) in workspace_paths
            ]
            stale = {path: reason for path, reason in stale.items()
                     if self._canonical_project_path(path) in workspace_paths}
        if stale and not self.show_stale_projects:
            entries = [
                entry
                for entry in entries
                if str(value(entry, "projectPath", value(entry, "project_path", "")))
                not in stale
            ]
        query = normalize_search_text(self.project_search.text())
        shown = 0
        visible_entries: list[tuple[Any, str, Any, Any]] = []
        favorite_count = sum(bool(value(entry, "favorite", False)) for entry in entries)
        online_count = len(active_by_path)
        attention_count = 0
        for entry in entries:
            count_path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if not count_path:
                continue
            canonical_count_path = self._canonical_project_path(count_path)
            count_analysis = self.project_analyses.get(
                count_path,
                self.project_analyses.get(canonical_count_path),
            )
            count_active = active_by_path.get(canonical_count_path)
            count_state = (
                state_value(count_analysis) if count_analysis is not None else "analyzing"
            )
            count_active_is_healthy = count_active is not None and str(
                value(count_active, "status", "running")
            ).lower() == "running"
            if not count_active_is_healthy and not (
                count_active is None
                and (count_state == "ready" or bool(value(count_analysis, "launch_profiles", ())))
            ):
                attention_count += 1
        for entry in entries:
            raw_path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if not raw_path:
                continue
            path = raw_path
            canonical_path = self._canonical_project_path(path)
            analysis = self.project_analyses.get(
                path,
                self.project_analyses.get(canonical_path),
            )
            active = active_by_path.get(canonical_path)
            haystack = normalize_search_text(
                " ".join(
                    (
                        str(value(entry, "projectName", Path(path).name)),
                        str(value(entry, "displayName", "")),
                        " ".join(str(tag) for tag in value(entry, "tags", []) if tag),
                        path,
                        str(value(entry, "projectType", "")),
                        str(value(analysis, "framework", "")),
                        str(value(entry, "lastPort", "")),
                    )
                )
            )
            if query and query not in haystack:
                continue
            current_state = state_value(analysis) if analysis is not None else "analyzing"
            active_is_healthy = active is not None and str(
                value(active, "status", "running")
            ).lower() == "running"
            if self.project_filter == "favorites" and not bool(value(entry, "favorite", False)):
                continue
            if self.project_filter == "online" and active is None:
                continue
            if self.project_filter == "attention":
                launchable = current_state == "ready" or bool(value(analysis, "launch_profiles", ()))
                if active_is_healthy or (active is None and launchable):
                    continue
            visible_entries.append((entry, path, analysis, active))

        grouped = not query and self.project_filter == "all"
        if grouped:
            favorites = [
                item
                for item in visible_entries
                if bool(value(item[0], "favorite", False))
            ]
            recent = [
                item
                for item in visible_entries
                if not bool(value(item[0], "favorite", False))
                and bool(
                    format_project_recency(
                        value(item[0], "lastStartedAt", "")
                        or value(item[0], "last_started_at", "")
                    )
                )
            ]
            others = [
                item
                for item in visible_entries
                if not bool(value(item[0], "favorite", False))
                and not bool(
                    format_project_recency(
                        value(item[0], "lastStartedAt", "")
                        or value(item[0], "last_started_at", "")
                    )
                )
            ]
            groups = (
                ("Favoris", favorites),
                ("Récents", recent),
                ("Autres projets", others),
            )
        else:
            groups = (("", visible_entries),)

        if workspace_paths is not None:
            workspace_name = next(
                (
                    str(value(workspace, "name", ""))
                    for workspace in self._workspaces()
                    if str(value(workspace, "id", "")) == self.project_workspace
                ),
                "",
            )
            chip = QPushButton(f"Espace : {workspace_name}   ✕")
            chip.setObjectName("WorkspaceChip")
            chip.setToolTip("Revenir à tous les projets")
            chip.clicked.connect(lambda: self.show_workspace_projects(None))
            self.projects_list.addWidget(chip, 0, Qt.AlignmentFlag.AlignLeft)
        if not query and self.project_filter in {"all", "online"}:
            hero = self._live_hero(active_by_path)
            if hero is not None:
                self.projects_list.addWidget(hero)
        if stale and not query:
            self.projects_list.addWidget(self._stale_banner(stale))
        for section, group in groups:
            if not group:
                continue
            if section:
                heading = QLabel(section)
                heading.setObjectName("ListSection")
                self.projects_list.addWidget(heading)
            gallery_grid: QGridLayout | None = None
            columns, card_width = self._gallery_geometry()
            if self.project_view == "grid":
                gallery = QWidget()
                gallery_grid = QGridLayout(gallery)
                gallery_grid.setContentsMargins(0, 2, 0, 10)
                gallery_grid.setHorizontalSpacing(GALLERY_GAP)
                gallery_grid.setVerticalSpacing(GALLERY_GAP)
                gallery_grid.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                self.projects_list.addWidget(gallery)
            for index, (entry, path, analysis, active) in enumerate(group):
                widget_class = ProjectCard if gallery_grid is not None else ProjectRow
                extra = {"card_width": card_width} if gallery_grid is not None else {}
                row = widget_class(
                    entry,
                    analysis,
                    active,
                    analyzing=analysis is None and self.analysis_worker is not None,
                    changed=path in self.changed_projects,
                    internet_shared=bool(
                        active is not None
                        and self._remote_share_for_server(str(value(active, "id", "")))
                    ),
                    preview=site_preview.existing_preview(self.store.data_dir, path),
                    **extra,
                )
                row.details_requested.connect(self.show_project_details)
                row.primary_requested.connect(self._project_primary_action)
                row.remote_requested.connect(self.share_project)
                row.favorite_requested.connect(self.set_favorite)
                row.rebuild_requested.connect(self.rebuild_project)
                row.configure_requested.connect(self.configure_launch)
                row.finder_requested.connect(self.reveal_in_finder)
                row.remove_requested.connect(self.remove_history)
                row.diagnostic_requested.connect(self.show_project_diagnostic)
                row.changes_requested.connect(self.check_project_changes)
                row.reanalyze_requested.connect(self.reanalyze_project)
                row.alternate_port_requested.connect(self.restart_on_alternate_port)
                if gallery_grid is not None:
                    gallery_grid.addWidget(row, index // columns, index % columns)
                else:
                    self.projects_list.addWidget(row)
                shown += 1
        if not entries:
            empty = EmptyState("projects")
            empty.choose_requested.connect(self.choose_project)
            self.projects_list.addWidget(empty)
        elif not shown:
            messages = {
                "favorites": "Aucun projet n'est encore ajouté aux favoris.",
                "online": "Aucun site n'est actif pour le moment.",
                "attention": "Aucun projet ne demande votre attention.",
            }
            label = QLabel(
                "Aucun projet ne correspond à cette recherche."
                if query
                else messages.get(self.project_filter, "Aucun projet à afficher.")
            )
            label.setObjectName("Muted")
            self.projects_list.addWidget(label)
            if not query and self.project_filter != "all":
                reset = QPushButton("Afficher tous les projets")
                reset.setObjectName("LinkButton")
                reset.clicked.connect(lambda: self._set_project_filter("all"))
                self.projects_list.addWidget(reset, 0, Qt.AlignmentFlag.AlignLeft)
        self.projects_list.addStretch()
        active_count = sum(
            str(value(server, "status", "running")).lower() == "running"
            for server in active_by_path.values()
        )
        self.library_summary.setText(
            f"{len(entries)} projet{'s' if len(entries) != 1 else ''} · "
            f"{active_count} en ligne · {shown} affiché{'s' if shown != 1 else ''}"
        )
        if workspace_paths is None:
            # Le badge du bas résume toute la bibliothèque, pas l'espace ouvert.
            self._attention_count = attention_count
        QTimer.singleShot(0, self._update_global_status)
        labels = {
            "all": f"Tous · {len(entries)}",
            "favorites": f"Favoris · {favorite_count}",
            "online": f"Actifs · {online_count}",
            "attention": f"Action requise · {attention_count}",
        }
        for key, button in self.filter_buttons.items():
            button.setText(labels[key])
        analyzed_count, analysis_total = self.analysis_progress
        if self.analysis_worker is not None and analysis_total:
            self.library_summary.setText(
                f"Analyse {analyzed_count} sur {analysis_total}… · "
                f"{active_count} en ligne"
            )
        show_layout_widgets(self.projects_list)

    def _start_library_analysis(self, paths: list[str] | None = None) -> None:
        entries = self._library()
        library_paths = [
            str(value(entry, "projectPath", value(entry, "project_path", "")))
            for entry in entries
        ]
        if not self.show_stale_projects:
            # Les projets masqués (introuvables, temporaires…) ne sont pas
            # analysés : c'était la source de la plupart des « Analyse interrompue ».
            library_paths = [path for path in library_paths if stale_reason(path) is None]
        requested = list(paths or [])
        selected = [
            str(Path(path).expanduser())
            for path in [*requested, *library_paths]
            if path and (path in requested or str(Path(path).expanduser()) not in self.project_analyses)
        ]
        selected = list(dict.fromkeys(selected))
        if self.analysis_worker is not None and self.analysis_worker.isRunning():
            for path in selected:
                if path not in self.pending_analysis_paths:
                    self.pending_analysis_paths.append(path)
            return
        if not selected:
            self.analysis_worker = None
            self._fill_projects()
            return
        self.analysis_generation += 1
        self.analysis_progress = (0, len(selected))
        worker = LibraryAnalysisThread(
            selected,
            self.analysis_generation,
            self,
            cache=self.analysis_cache,
        )
        self.analysis_worker = worker
        self.analysis_workers.add(worker)
        worker.analyzed.connect(self._project_analyzed)
        worker.progress.connect(self._library_analysis_progress)
        worker.completed.connect(self._library_analysis_completed)
        worker.finished.connect(lambda current=worker: self._analysis_worker_finished(current))
        worker.finished.connect(worker.deleteLater)
        worker.start()
        self._fill_projects()

    def _project_analyzed(self, path: str, analysis: Any, generation: int) -> None:
        if generation != self.analysis_generation:
            return
        canonical = str(Path(path).expanduser())
        self.project_analyses[canonical] = analysis
        self.analysis_retry_counts.pop(canonical, None)
        if state_value(analysis) == "error":
            self._record_activity(
                "analysis_failed",
                canonical,
                "L'analyse du projet n'a pas pu être terminée.",
                "failure",
            )
        if (
            canonical not in self.project_fingerprints
            and not any(worker.project_path == canonical for worker in self.change_workers)
        ):
            self.check_project_changes(canonical, establish=True)
        if self.selected_project_path == canonical:
            self._refresh_project_detail()
        pending_start = self._pending_starts.pop(canonical, None)
        if pending_start is not None and not self._closing and not self._quit_requested:
            force_rebuild, configure_launch, on_started, open_after_start = pending_start
            QTimer.singleShot(
                0,
                lambda current=canonical, rebuild=force_rebuild, configure=configure_launch, continuation=on_started, should_open=open_after_start: self.start_server(
                    current,
                    force_rebuild=rebuild,
                    configure_launch=configure,
                    on_started=continuation,
                    open_after_start=should_open,
                ),
            )

    def _library_analysis_progress(self, completed: int, total: int) -> None:
        self.analysis_progress = (completed, total)
        self.analysis_render_timer.start()

    def _library_analysis_completed(self, generation: int, elapsed_ms: int) -> None:
        if generation != self.analysis_generation:
            return
        completed, total = self.analysis_progress
        if completed:
            duration = (
                f"{elapsed_ms} ms"
                if elapsed_ms < 1000
                else f"{elapsed_ms / 1000:.1f} s".replace(".", ",")
            )
            self.statusBar().showMessage(
                f"{completed} projet{'s' if completed != 1 else ''} "
                f"analysé{'s' if completed != 1 else ''} en {duration}.",
                5000,
            )
        self.analysis_render_timer.start()

    def _analysis_worker_finished(self, worker: LibraryAnalysisThread) -> None:
        if worker not in self.analysis_workers and self.analysis_worker is not worker:
            return
        for path, analysis in worker.results.items():
            canonical = str(Path(path).expanduser())
            if canonical not in self.project_analyses:
                self._project_analyzed(path, analysis, self.analysis_generation)
        self.analysis_workers.discard(worker)
        if self.analysis_worker is worker:
            self.analysis_worker = None
        pending = list(self.pending_analysis_paths)
        self.pending_analysis_paths.clear()
        for path in pending:
            self.analysis_cache.invalidate(path)
        QTimer.singleShot(0, self._drain_change_queue)
        if not self._closing and not self._quit_requested:
            for entry in self._library():
                path = str(
                    Path(
                        str(
                            value(
                                entry,
                                "projectPath",
                                value(entry, "project_path", ""),
                            )
                        )
                    ).expanduser()
                )
                if not path or path in self.project_analyses or path in pending:
                    continue
                if not self.show_stale_projects and stale_reason(path) is not None:
                    # Projet masqué : volontairement non analysé.
                    continue
                pending.append(path)
        self._recover_missing_analyses(pending)
        self.analysis_progress = (0, 0)
        self.analysis_render_timer.start()

    def _recover_missing_analyses(self, paths: list[str]) -> None:
        retry_paths: list[str] = []
        for path in dict.fromkeys(paths):
            canonical = str(Path(path).expanduser())
            if canonical in self.project_analyses:
                continue
            retries = self.analysis_retry_counts.get(canonical, 0)
            if retries < 1:
                self.analysis_retry_counts[canonical] = retries + 1
                retry_paths.append(canonical)
                continue
            analysis = {
                "project_path": canonical,
                "framework": "Projet web",
                "state": "error",
                "reason_code": "analysis_incomplete",
                "diagnostic": (
                    "L'analyse n'a pas pu être terminée. "
                    "Relancez-la uniquement pour ce projet."
                ),
            }
            self._project_analyzed(canonical, analysis, self.analysis_generation)
        if retry_paths and not self._closing and not self._quit_requested:
            self._start_library_analysis(retry_paths)

    def reanalyze_project(self, path: str) -> None:
        canonical = str(Path(path).expanduser().resolve())
        self.analysis_cache.invalidate(canonical)
        self.project_analyses.pop(canonical, None)
        self.analysis_retry_counts[canonical] = (
            self.analysis_retry_counts.get(canonical, 0) + 1
        )
        self._detail_render_signature = None
        self.refresh_all()
        self._start_library_analysis([canonical])
        self._record_activity(
            "analysis_retried",
            canonical,
            "Nouvelle analyse ciblée demandée.",
        )
        self.statusBar().showMessage(
            f"Nouvelle analyse de {Path(canonical).name} lancée.", 5000
        )

    def _next_port(self) -> int:
        start = safe_int(self.settings.get("start_port"), 4174)
        finder = getattr(self.manager, "find_available_port", None)
        if callable(finder):
            try:
                return safe_int(finder(start), start)
            except Exception:
                return start
        return start

    def choose_project(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "Choisir un projet",
            str(Path.home() / "Documents"),
            QFileDialog.Option.ShowDirsOnly,
        )
        if path:
            self.review_project_import([path])

    def review_project_import(self, paths: list[str]) -> None:
        requested = [str(path) for path in paths if str(path).strip()]
        if not requested:
            return
        library_paths = [
            str(value(entry, "projectPath", value(entry, "project_path", "")))
            for entry in self._library()
        ]
        known_paths = [path for path in library_paths if path]
        saved_profiles = {
            str(Path(path).expanduser().resolve()): profile
            for path in known_paths
            if (profile := self._saved_launch_profile(path)) is not None
        }
        dialog = ProjectImportDialog(
            requested,
            known_paths=known_paths,
            saved_profiles=saved_profiles,
            requested_port=self._next_port(),
            parent=self,
        )
        dialog.setStyleSheet(APP_STYLESHEET)
        self._preparation_dialogs.add(dialog)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._preparation_dialogs.discard(dialog)
        if not accepted:
            return
        self._complete_project_import(dialog.selected_candidates)

    def _complete_project_import(self, candidates: tuple[Any, ...]) -> Any | None:
        adder = getattr(self.store, "add_projects", None)
        if not callable(adder):
            QMessageBox.warning(
                self,
                "Import indisponible",
                "Cette bibliothèque ne prend pas encore en charge l'import guidé.",
            )
            return None
        try:
            result = adder(candidates)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Projets non ajoutés", str(exc))
            return None

        added_paths = [str(path) for path in value(result, "added", ()) or ()]
        for path in added_paths:
            self.project_analyses.pop(
                str(Path(path).expanduser().resolve()),
                None,
            )
        self.refresh_all()
        if added_paths:
            self._start_library_analysis(added_paths)

        added = len(added_paths)
        unchanged = len(value(result, "unchanged", ()) or ())
        rejected = len(value(result, "rejected", ()) or ())
        parts = [f"{added} projet{'s' if added != 1 else ''} ajouté{'s' if added != 1 else ''}"]
        if unchanged:
            parts.append(f"{unchanged} déjà présent{'s' if unchanged != 1 else ''}")
        if rejected:
            parts.append(f"{rejected} ignoré{'s' if rejected != 1 else ''}")
        message = " · ".join(parts)
        needs_configuration = any(
            str(
                value(
                    value(candidate, "status", ""),
                    "value",
                    value(candidate, "status", ""),
                )
            )
            == "configuration_required"
            for candidate in candidates
        )
        self.statusBar().showMessage(message, 6000)
        QMessageBox.information(
            self,
            "Import terminé",
            message
            + (
                "\n\nChaque projet marqué « configuration requise » peut être réglé "
                "depuis son menu ⋯, avec « Configurer le lancement »."
                if added and needs_configuration
                else ""
            ),
        )
        configuration_paths = [
            str(value(candidate, "canonical_path", ""))
            for candidate in candidates
            if str(
                value(
                    value(candidate, "status", ""),
                    "value",
                    value(candidate, "status", ""),
                )
            )
            == "configuration_required"
            and str(value(candidate, "canonical_path", "")) in added_paths
        ]
        if len(configuration_paths) == 1:
            answer = QMessageBox.question(
                self,
                "Configurer le lancement",
                "Ce projet a été ajouté, mais son lancement doit être configuré. "
                "Voulez-vous choisir sa commande maintenant ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                QTimer.singleShot(
                    0,
                    lambda path=configuration_paths[0]: self.configure_launch(path),
                )
        return result

    def _project_primary_action(self, path: str) -> None:
        canonical = self._canonical_project_path(path)
        if value(self.project_analyses.get(canonical), "reason_code", "") == "volume_unavailable":
            self.statusBar().showMessage("Rebranchez le disque du projet, puis réessayez l'analyse.", 7000)
            self.reanalyze_project(canonical)
            return
        if not Path(canonical).is_dir():
            self.relocate_project(path)
            return
        active = self._active_server_for_path(canonical)
        if (
            active is not None
            and str(value(active, "status", "running")).lower() == "running"
        ):
            self._open_url(str(value(active, "url", "")))
            return
        if active is not None:
            server_id = str(value(active, "id", ""))
            share_closed, share_error = self._close_remote_share_before_relaunch(
                server_id
            )
            if not share_closed:
                QMessageBox.warning(
                    self,
                    "Relance impossible",
                    "L'accès Internet actif n'a pas pu être fermé. "
                    f"Le serveur reste inchangé. {share_error}",
                )
                return
            try:
                stopped = bool(self.manager.stop(server_id))
            except Exception as exc:
                stopped = False
                stop_error = str(exc)
            else:
                stop_error = "Le serveur qui ne répond plus n'a pas pu être arrêté."
            if not stopped:
                QMessageBox.warning(
                    self,
                    "Relance impossible",
                    stop_error,
                )
                self._notify_project_result(
                    False,
                    canonical,
                    stop_error,
                )
                return
            self.refresh_all()
        analysis = self.project_analyses.get(str(Path(path).expanduser().resolve()))
        if analysis is not None and state_value(analysis) == "error":
            self.reanalyze_project(canonical)
            return
        if (
            analysis is not None
            and state_value(analysis) == "unknown"
            and not value(analysis, "launch_profiles", ())
            and self._saved_launch_profile(canonical) is None
        ):
            self._show_analysis_warning("Diagnostic du projet", analysis)
            return
        self.start_server(path)

    def relocate_project(self, old_path: str) -> None:
        replacement = QFileDialog.getExistingDirectory(
            self,
            "Retrouver le projet",
            str(Path(old_path).expanduser().parent),
            QFileDialog.Option.ShowDirsOnly,
        )
        if not replacement:
            return
        previous = next(
            (
                dict(entry)
                for entry in self._library()
                if str(value(entry, "projectPath", value(entry, "project_path", ""))) == old_path
            ),
            {},
        )
        metadata = {
            key: content
            for key, content in previous.items()
            if key not in {"projectPath", "project_path", "projectName"}
        }
        remover = getattr(self.store, "remove_project", None) or getattr(
            self.store, "remove_history", None
        )
        adder = getattr(self.store, "add_project", None)
        try:
            relocator = getattr(self.store, "relocate_project", None)
            if callable(relocator):
                relocator(old_path, replacement)
            elif callable(adder):
                adder(replacement, metadata)
            if not callable(relocator) and callable(remover):
                remover(old_path)
        except Exception as exc:
            QMessageBox.warning(self, "Projet non déplacé", str(exc))
            return
        self.project_analyses.pop(str(Path(old_path).expanduser().resolve()), None)
        canonical = str(Path(replacement).expanduser().resolve())
        self.refresh_all()
        self._start_library_analysis([canonical])

    def set_favorite(self, path: str, favorite: bool) -> None:
        setter = getattr(self.store, "set_favorite", None)
        try:
            if callable(setter):
                setter(path, favorite)
        except OSError as exc:
            QMessageBox.warning(self, "Favori non enregistré", str(exc))
            return
        self.refresh_all()

    def rebuild_project(self, path: str) -> None:
        self.start_server(path, force_rebuild=True)

    def restart_on_alternate_port(self, path: str) -> None:
        canonical = str(Path(path).expanduser().resolve())
        server = self._active_by_path().get(canonical)
        if server is None:
            self.statusBar().showMessage("Ce projet n'est plus actif.", 5000)
            self.refresh_all()
            return
        current_port = safe_int(value(server, "port", 0), self._next_port())
        finder = getattr(self.manager, "find_available_port", None)
        try:
            next_port = (
                safe_int(finder(current_port + 1), current_port + 1)
                if callable(finder)
                else current_port + 1
            )
        except Exception as exc:
            QMessageBox.warning(self, "Aucun port disponible", str(exc))
            return
        answer = QMessageBox.question(
            self,
            "Relancer sur un autre port",
            f"Le site actif sur le port {current_port} sera arrêté puis relancé "
            f"à partir du port {next_port}. Continuer ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        server_id = str(value(server, "id", ""))

        def restart() -> tuple[bool, str]:
            replacement = self._start_previous_server_copy(
                server,
                next_port,
                allow_parallel_project=True,
            )
            if replacement is None:
                return (
                    False,
                    "Le nouveau port n'a pas fonctionné. L'ancien serveur reste en ligne.",
                )
            replacement_id = str(value(replacement, "id", ""))
            if not replacement_id or replacement_id == server_id:
                return False, "Le nouveau serveur n'a pas pu être validé."
            share_closed, _share_error = self._close_remote_share_before_relaunch(
                server_id
            )
            if share_closed and self.manager.stop(server_id):
                try:
                    self.activity_journal.record(
                        "site_restarted",
                        canonical,
                        f"Relancé sur le port {next_port}.",
                        "success",
                    )
                except (OSError, ValueError):
                    pass
                return True, f"Le site a été relancé sur le port {next_port}."
            self.manager.stop(replacement_id)
            return (
                False,
                "L'ancien serveur n'a pas pu être arrêté. Il reste disponible.",
            )

        self._start_recovery_action(restart, "Changement de port…")

    def configure_launch(self, path: str) -> None:
        self.start_server(path, configure_launch=True)

    def _install_dynamic_dependencies(self, analysis: Any, profile: Any) -> bool:
        command = value(analysis, "install_command", None)
        if not command:
            argv = tuple(value(profile, "command", ()) or ())
            if argv and value(profile, "package_manager", None):
                command = (str(argv[0]), "install")
        if not command:
            QMessageBox.warning(
                self,
                "Installation indisponible",
                "Les dépendances manquent, mais aucune commande d'installation sûre "
                "n'a été détectée.",
            )
            return False
        answer = QMessageBox.question(
            self,
            "Installer les dépendances",
            "ServerPilot doit installer les dépendances avant de démarrer ce serveur.\n\n"
            "Cette opération peut télécharger des paquets, exécuter les scripts prévus "
            "par le projet et mettre à jour son lockfile. Continuer ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        install_analysis = replace(
            analysis,
            install_command=tuple(command),
            package_manager=value(profile, "package_manager", None),
        )
        dialog = DependencyInstallDialog(install_analysis, self)
        dialog.setStyleSheet(APP_STYLESHEET)
        self._preparation_dialogs.add(dialog)
        try:
            accepted = dialog.exec() == dialog.DialogCode.Accepted
        finally:
            self._preparation_dialogs.discard(dialog)
        return bool(accepted and dialog.succeeded)

    def _start_previous_server_copy(
        self,
        server: Any,
        preferred_port: int,
        *,
        allow_parallel_project: bool = False,
    ) -> Any | None:
        profile_factory = getattr(server, "launch_profile", None)
        if callable(profile_factory):
            try:
                profile = profile_factory()
            except (TypeError, ValueError):
                return None
            if profile is not None:
                try:
                    return self.manager.start_profile(
                        profile,
                        preferred_port=preferred_port,
                        allow_parallel_project=allow_parallel_project,
                    )
                except TypeError:
                    if allow_parallel_project:
                        return None
                    try:
                        return self.manager.start_profile(
                            profile,
                            preferred_port=preferred_port,
                        )
                    except Exception:
                        return None
                except Exception:
                    return None
        if str(value(server, "server_type", "")) == "development-server":
            return None
        from serverpilot_local.core.models import ProjectTarget

        target = ProjectTarget(
            project_path=Path(str(value(server, "project_path", ""))),
            serve_path=Path(str(value(server, "serve_path", ""))),
            note=str(value(server, "note", "")),
            project_type=str(value(server, "project_type", "Site statique")),
            spa_fallback=bool(value(server, "spa_fallback", False)),
        )
        try:
            starter = getattr(self.manager, "start_target", None)
            if not callable(starter):
                return None
            return starter(
                target,
                preferred_port=preferred_port,
                allow_parallel_project=allow_parallel_project,
            )
        except TypeError:
            if allow_parallel_project:
                return None
            try:
                return self._start_target(target, preferred_port)
            except Exception:
                return None
        except Exception:
            return None

    def _restore_previous_server(self, server: Any, preferred_port: int) -> bool:
        return self._start_previous_server_copy(server, preferred_port) is not None

    def _invoke_start_continuation(
        self,
        project_path: str,
        server: Any,
        continuation: Callable[[Any], None] | None,
    ) -> None:
        if continuation is None:
            return
        current = self._active_server_for_path(project_path)
        if (
            not self._server_can_be_shared(current)
            or str(value(current, "id", "")) != str(value(server, "id", ""))
        ):
            self.statusBar().showMessage(
                "Le serveur lancé n'est plus actif. L'action demandée a été annulée.",
                6000,
            )
            return
        try:
            continuation(current)
        except Exception as exc:
            LOGGER.warning("Action après lancement impossible : %s", exc)
            self.statusBar().showMessage(
                "Le site est lancé, mais l'action suivante a échoué.",
                6000,
            )

    def _launch_dynamic_profile(
        self,
        profile: Any,
        analysis: Any,
        active_server: Any | None,
        *,
        on_started: Callable[[Any], None] | None = None,
        open_after_start: bool | None = None,
    ) -> None:
        if not bool(value(profile, "dependencies_present", True)):
            if not self._install_dynamic_dependencies(analysis, profile):
                self.statusBar().showMessage("Installation annulée. Aucun serveur n'a été modifié.", 5000)
                return
            profile = replace(profile, dependencies_present=True)

        preferred = safe_int(value(profile, "requested_port", 0), 0) or self._last_port_for_path(
            str(value(profile, "project_path", ""))
        )
        previous = active_server
        if previous is not None:
            answer = QMessageBox.question(
                self,
                "Changer de mode de lancement",
                "Le serveur actuel fonctionne encore. Les serveurs de développement ne "
                "peuvent pas être remplacés en parallèle pour le même projet.\n\n"
                "ServerPilot va l'arrêter, lancer le nouveau mode, puis tenter de restaurer "
                "l'ancien si le démarrage échoue. Continuer ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            previous_id = str(value(previous, "id", ""))
            share_closed, share_error = self._close_remote_share_before_relaunch(
                previous_id
            )
            if not share_closed:
                QMessageBox.warning(
                    self,
                    "Changement impossible",
                    "L'accès Internet du serveur actuel n'a pas pu être fermé. "
                    f"Le serveur reste disponible. {share_error}",
                )
                return
            share_closed, stop_detail = self._close_remote_share_before_relaunch(
                previous_id
            )
            if share_closed:
                try:
                    previous_stopped = bool(self.manager.stop(previous_id))
                    stop_detail = "Le serveur précédent n'a pas pu être arrêté."
                except Exception as exc:
                    previous_stopped = False
                    stop_detail = str(exc)
            else:
                previous_stopped = False
            if not previous_stopped:
                project_path = str(value(profile, "project_path", ""))
                QMessageBox.warning(
                    self,
                    "Changement impossible",
                    "Le serveur actuel n'a pas pu être arrêté. Il reste disponible.",
                )
                self._notify_project_result(
                    False,
                    project_path,
                    stop_detail,
                )
                return

        self.statusBar().showMessage("Démarrage…")
        dialog = DynamicStartDialog(self.manager, profile, preferred, self)
        dialog.setStyleSheet(APP_STYLESHEET)
        self._preparation_dialogs.add(dialog)
        try:
            accepted = dialog.exec() == dialog.DialogCode.Accepted
        finally:
            self._preparation_dialogs.discard(dialog)
        server = dialog.server
        if not accepted or server is None:
            cancelled = bool(getattr(dialog, "cancelled", False))
            modify_requested = bool(getattr(dialog, "modify_requested", False))
            restored = bool(
                previous is not None
                and self._restore_previous_server(
                    previous,
                    safe_int(value(previous, "port", preferred), preferred),
                )
            )
            self.refresh_all()
            if cancelled:
                self.statusBar().showMessage(
                    "Lancement annulé. L'ancien serveur a été restauré."
                    if restored
                    else "Lancement annulé.",
                    5000,
                )
                return
            detail = str(
                getattr(dialog, "error", "")
                or "Le serveur de développement n'a pas démarré."
            )
            self.statusBar().showMessage(
                "Échec du démarrage. L'ancien serveur a été restauré."
                if restored
                else "Échec du démarrage. Aucun serveur n'a été enregistré.",
                8000,
            )
            self._notify_project_result(
                False,
                str(value(profile, "project_path", "")),
                detail,
            )
            if modify_requested:
                project_path = str(value(profile, "project_path", ""))
                QTimer.singleShot(0, lambda: self.configure_launch(project_path))
            return

        project_path = str(Path(str(value(profile, "project_path", ""))).expanduser().resolve())
        self.project_analyses[project_path] = analysis
        self._record_activity(
            "site_started",
            project_path,
            f"Serveur de développement lancé sur le port {safe_int(value(server, 'port', preferred), preferred)}.",
            "success",
        )
        self.refresh_all()
        actual_port = safe_int(value(server, "port", preferred), preferred)
        message = "En ligne."
        if actual_port != preferred:
            message = (
                f"Le port {preferred} était occupé. ServerPilot a choisi le port "
                f"{actual_port}. En ligne."
            )
        self.statusBar().showMessage(message, 8000)
        self._notify_project_result(
            True,
            project_path,
            f"Le site est en ligne sur le port {actual_port}.",
        )
        self._invoke_start_continuation(project_path, server, on_started)
        should_open = (
            bool(self.settings.get("open_after_start", True))
            if open_after_start is None
            else bool(open_after_start)
        )
        if should_open:
            self._open_url(str(value(server, "url", "")))
        self.check_project_changes(project_path, establish=True)

    def show_project_diagnostic(self, path: str) -> None:
        self.show_project_details(path)

    def check_project_changes(self, path: str, establish: bool = False) -> None:
        canonical = str(Path(path).expanduser().resolve())
        running = next(
            (worker for worker in self.change_workers if worker.project_path == canonical),
            None,
        )
        if running is not None:
            if establish:
                self.change_pending_reset_paths.add(canonical)
                running.requestInterruption()
            return
        if establish and self._change_checks_busy():
            if canonical not in self._change_queue:
                self._change_queue.append(canonical)
            return
        if establish:
            self.change_reset_paths.add(canonical)
        worker = ChangeCheckThread(canonical, self)
        self.change_workers.add(worker)
        worker.completed.connect(self._change_check_completed)
        worker.finished.connect(
            lambda current=worker: self._change_worker_finished(current)
        )
        worker.finished.connect(worker.deleteLater)
        worker.start()
        if not establish:
            self.statusBar().showMessage("Verification des changements…")

    def _change_check_completed(self, path: str, result: Any, error: str) -> None:
        canonical = str(Path(path).expanduser().resolve())
        reset = canonical in self.change_reset_paths
        self.change_reset_paths.discard(canonical)
        if error == "__cancelled__":
            return
        if error or result is None:
            if not reset:
                self.statusBar().showMessage(
                    f"Verification impossible : {error or 'erreur inconnue'}", 6000
                )
            return
        if bool(value(result, "truncated", False)):
            self.statusBar().showMessage(
                "Controle limite : ce projet est trop volumineux pour confirmer "
                "fiablement les changements.",
                8000,
            )
            return
        previous = self.project_fingerprints.get(canonical)
        if reset or previous is None:
            self.project_fingerprints[canonical] = result
            self.changed_projects.discard(canonical)
            message = "Référence des fichiers mise à jour."
        else:
            from serverpilot_local.core.change_tracker import fingerprints_differ

            if fingerprints_differ(previous, result):
                self.changed_projects.add(canonical)
                self.project_analyses.pop(canonical, None)
                self.analysis_cache.invalidate(canonical)
                message = "Modifications détectées. Aucune reconstruction automatique."
            else:
                self.changed_projects.discard(canonical)
                message = "Aucune modification détectée."
        self._detail_render_signature = None
        self.refresh_all()
        if not reset:
            self.statusBar().showMessage(message, 6000)

    MAX_CHANGE_WORKERS = 2

    def _change_checks_busy(self) -> bool:
        analysing = self.analysis_worker is not None and self.analysis_worker.isRunning()
        return analysing or len(self.change_workers) >= self.MAX_CHANGE_WORKERS

    def _drain_change_queue(self) -> None:
        while (
            self._change_queue
            and not self._change_checks_busy()
            and not self._closing
            and not self._quit_requested
        ):
            self.check_project_changes(self._change_queue.pop(0), establish=True)

    def _change_worker_finished(self, worker: ChangeCheckThread) -> None:
        self.change_workers.discard(worker)
        QTimer.singleShot(0, self._drain_change_queue)
        path = worker.project_path
        if path in self.change_pending_reset_paths:
            self.change_pending_reset_paths.discard(path)
            if not self._closing and not self._quit_requested:
                QTimer.singleShot(
                    0,
                    lambda current=path: self.check_project_changes(
                        current, establish=True
                    ),
                )

    def _record_build_outcome(self, path: str, outcome: dict[str, Any]) -> None:
        result = outcome.get("result")
        succeeded = bool(outcome.get("ok"))
        duration = float(value(result, "elapsed_seconds", 0.0) or 0.0)
        reason = str(outcome.get("error") or outcome.get("reason") or "").strip()
        if not reason and result is not None and not succeeded:
            reason = f"La commande s'est terminée avec le code {value(result, 'returncode', 'inconnu')}."
        summary = (
            "La construction est terminée et le site est prêt."
            if succeeded
            else f"La construction a échoué. {reason or 'Consultez les détails techniques.'}"
        )
        details = str(value(result, "output", "") or reason).strip()
        command_value = value(result, "command", ())
        command = " ".join(str(part) for part in command_value) if command_value else ""
        recorder = getattr(self.store, "record_build", None)
        try:
            if callable(recorder):
                recorder(
                    path,
                    succeeded=succeeded,
                    duration_seconds=duration,
                    summary=summary,
                    details=details,
                    command=command,
                )
        except Exception as exc:
            self.statusBar().showMessage(f"Historique non enregistré : {exc}", 5000)
        self._send_notification(
            "Construction terminée" if succeeded else "Échec de la construction",
            f"{Path(path).name} · {summary}",
        )
        if self.selected_project_path == str(Path(path).expanduser().resolve()):
            self._refresh_project_detail()
        if succeeded:
            self.check_project_changes(path, establish=True)
        self._record_activity(
            "build_succeeded" if succeeded else "build_failed",
            path,
            summary,
            "success" if succeeded else "failure",
        )

    def _last_port_for_path(self, path: str) -> int:
        canonical = str(Path(path).expanduser().resolve())
        for entry in self._library():
            entry_path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if str(Path(entry_path).expanduser().resolve()) == canonical:
                port = safe_int(value(entry, "lastPort", 0), 0)
                if port:
                    return port
        return self._next_port()

    def _show_analysis_warning(self, title: str, analysis: Any) -> None:
        command_lines = []
        for name in ("install_command", "build_command"):
            command = value(analysis, name, None)
            if command:
                command_lines.append(" ".join(command))
        details = [
            f"État : {state_value(analysis)}",
            f"Type : {value(analysis, 'framework', 'inconnu')}",
            f"Gestionnaire : {value(analysis, 'package_manager', 'non détecté') or 'non détecté'}",
            *command_lines,
        ]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title)
        box.setText(str(value(analysis, "diagnostic", "Configuration inconnue.")))
        box.setDetailedText("\n".join(details))
        box.exec()

    def _start_target(self, target: Any, preferred_port: int) -> Any:
        starter = getattr(self.manager, "start_target", None)
        if callable(starter):
            return starter(target, preferred_port=preferred_port)
        return self.manager.start(str(value(target, "project_path", "")), preferred_port=preferred_port)

    def _create_build_staging(self, project: Path, analysis: Any) -> tuple[Any, Path]:
        staging_root = Path(getattr(self.store, "data_dir", Path.home())) / "build-staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        container = Path(tempfile.mkdtemp(prefix="build-", dir=staging_root))
        staged_project = container / "project"
        try:
            ignored = shutil.ignore_patterns(
                "node_modules", ".git", ".serverpilot", "dist", "build", "out"
            )
            shutil.copytree(project, staged_project, symlinks=True, ignore=ignored)
            dependencies = project / "node_modules"
            if dependencies.is_dir():
                (staged_project / "node_modules").symlink_to(
                    dependencies, target_is_directory=True
                )
            return replace(
                analysis,
                project_path=staged_project,
                display_project_path=project,
            ), container
        except Exception:
            shutil.rmtree(container, ignore_errors=True)
            raise

    @staticmethod
    def _remove_path(path: Path) -> None:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            shutil.rmtree(path, ignore_errors=True)

    def _cleanup_build_staging(self, staging: Path | None) -> None:
        if staging is None:
            return
        root = (Path(getattr(self.store, "data_dir", Path.home())) / "build-staging").resolve()
        try:
            staging.resolve().relative_to(root)
        except (OSError, ValueError):
            return
        shutil.rmtree(staging, ignore_errors=True)

    def _prepare_output_swap(
        self, project: Path, prepared_analysis: Any
    ) -> tuple[Path, Path, Path]:
        built_output = Path(str(value(prepared_analysis, "serve_path", "")))
        if not (built_output / "index.html").is_file():
            raise OSError("La construction isolée n'a produit aucun index.html.")
        control = project / ".serverpilot"
        control.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        candidate = control / f"rebuild-next-{token}"
        backup = control / f"rebuild-previous-{token}"
        final_output = project / built_output.name
        shutil.copytree(built_output, candidate, symlinks=True)
        return candidate, final_output, backup

    def _rollback_output_swap(self, final_output: Path, backup: Path) -> None:
        self._remove_path(final_output)
        if os.path.lexists(backup):
            backup.rename(final_output)

    def start_server(
        self,
        path: str,
        force_rebuild: bool = False,
        configure_launch: bool = False,
        *,
        on_started: Callable[[Any], None] | None = None,
        open_after_start: bool | None = None,
    ) -> None:
        from serverpilot_local.core.models import ProjectTarget
        try:
            selected_path = Path(path).expanduser().resolve()
        except OSError:
            selected_path = Path(path).expanduser()
        active_server = None
        for active in self._manager_servers():
            if str(Path(str(value(active, "project_path", ""))).expanduser().resolve()) == str(selected_path):
                active_server = active
                break
        if active_server is not None and not force_rebuild and not configure_launch:
                self.refresh_all()
                self.statusBar().showMessage("Ce projet est déjà actif.", 5000)
                self._invoke_start_continuation(str(selected_path), active_server, on_started)
                should_open = (
                    bool(self.settings.get("open_after_start", True))
                    if open_after_start is None
                    else bool(open_after_start)
                )
                if should_open:
                    self._open_url(str(value(active_server, "url", "")))
                return

        canonical = str(selected_path)
        analysis = self.project_analyses.get(canonical)
        if analysis is None and self.isVisible():
            self._pending_starts[canonical] = (
                force_rebuild,
                configure_launch,
                on_started,
                open_after_start,
            )
            self.statusBar().showMessage(
                f"Analyse prioritaire de {selected_path.name}…"
            )
            self._start_library_analysis([canonical])
            return
        if analysis is None:
            try:
                from serverpilot_local.core.project_analyzer import analyze_project

                analysis = analyze_project(selected_path, force_build=force_rebuild)
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    "Impossible d'analyser le projet",
                    str(exc),
                )
                self._notify_project_result(False, str(selected_path), str(exc))
                return
        already_known = any(
            str(
                Path(
                    str(value(entry, "projectPath", value(entry, "project_path", "")))
                ).expanduser().resolve()
            )
            == canonical
            for entry in self._library()
            if value(entry, "projectPath", value(entry, "project_path", ""))
        )
        adder = getattr(self.store, "add_project", None)
        if not already_known and callable(adder):
            try:
                adder(selected_path)
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    "Projet non enregistré",
                    "Le projet ne peut pas être préparé tant qu'il n'est pas ajouté à la "
                    f"bibliothèque. {exc}",
                )
                self._notify_project_result(False, str(selected_path), str(exc))
                return

        launch_profiles = tuple(value(analysis, "launch_profiles", ()) or ())
        saved_profile = self._saved_launch_profile(str(selected_path))
        if saved_profile is not None:
            refreshed_profile = next(
                (
                    profile
                    for profile in launch_profiles
                    if str(value(profile, "id", "")) == str(value(saved_profile, "id", ""))
                ),
                None,
            )
            if refreshed_profile is not None:
                saved_profile = replace(
                    saved_profile,
                    dependencies_present=bool(
                        value(refreshed_profile, "dependencies_present", True)
                    ),
                )
        if not force_rebuild and (launch_profiles or saved_profile is not None or configure_launch):
            selected_profile = saved_profile if saved_profile is not None and not configure_launch else None
            selected_static = False
            if selected_profile is None:
                dialog = LaunchConfigurationDialog(
                    analysis,
                    self._last_port_for_path(str(selected_path)),
                    saved_profile,
                    self,
                )
                dialog.setStyleSheet(APP_STYLESHEET)
                if dialog.exec() != dialog.DialogCode.Accepted:
                    self.statusBar().showMessage("Lancement annulé.", 4000)
                    return
                selected_static = dialog.selected_kind == "static"
                selected_profile = dialog.selected_profile
            if selected_static:
                if active_server is not None:
                    answer = QMessageBox.question(
                        self,
                        "Passer à l'aperçu construit",
                        "Le serveur actuel fonctionne encore. ServerPilot va préparer "
                        "l'aperçu construit, puis remplacer le mode actuel seulement "
                        "lorsqu'il sera prêt. Continuer ?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                        QMessageBox.StandardButton.Cancel,
                    )
                    if answer != QMessageBox.StandardButton.Yes:
                        self.statusBar().showMessage("Changement de mode annulé.", 4000)
                        return
                    self.start_server(
                        str(selected_path),
                        force_rebuild=True,
                        on_started=on_started,
                        open_after_start=open_after_start,
                    )
                    return
            elif selected_profile is not None:
                self._launch_dynamic_profile(
                    selected_profile,
                    analysis,
                    active_server,
                    on_started=on_started,
                    open_after_start=open_after_start,
                )
                return

        current_state = state_value(analysis)
        build_staging: Path | None = None
        candidate_output: Path | None = None
        final_output: Path | None = None
        backup_output: Path | None = None
        if current_state != "ready":
            preparable = current_state in {
                "build_required",
                "build_needed",
                "needs_build",
                "dependencies_missing",
            }
            if not preparable or not value(analysis, "build_command", None):
                self._show_analysis_warning("Projet non prêt", analysis)
                self._notify_project_result(
                    False,
                    str(selected_path),
                    str(value(analysis, "diagnostic", "Le projet n'est pas prêt.")),
                )
                return
            if active_server is not None and force_rebuild:
                try:
                    analysis, build_staging = self._create_build_staging(
                        selected_path, analysis
                    )
                except Exception as exc:
                    QMessageBox.warning(
                        self,
                        "Reconstruction non démarrée",
                        f"La construction isolée n'a pas pu être préparée : {exc}",
                    )
                    self._notify_project_result(False, str(selected_path), str(exc))
                    return
            preparation_key = str(selected_path)
            if preparation_key in self._preparing_paths:
                self.statusBar().showMessage("Ce projet est déjà en préparation.", 5000)
                return
            dialog = BuildDialog(analysis, self)
            build_finished = getattr(dialog, "build_finished", None)
            if build_finished is not None and hasattr(build_finished, "connect"):
                build_finished.connect(
                    lambda outcome, current_path=str(selected_path): self._record_build_outcome(
                        current_path, outcome
                    )
                )
            self._preparing_paths.add(preparation_key)
            try:
                self._preparation_dialogs.add(dialog)
                dialog.setStyleSheet(APP_STYLESHEET)
                accepted = dialog.exec() == BuildDialog.DialogCode.Accepted
            finally:
                self._preparing_paths.discard(preparation_key)
                self._preparation_dialogs.discard(dialog)
            if not accepted:
                self._cleanup_build_staging(build_staging)
                message = "Préparation annulée."
                if active_server is not None and force_rebuild:
                    message += " La version précédente reste en ligne."
                self.statusBar().showMessage(message, 5000)
                return
            analysis = dialog.prepared_analysis
            if analysis is None or state_value(analysis) != "ready":
                QMessageBox.warning(
                    self,
                    "Sortie introuvable",
                    "La construction s'est terminée sans produire de site statique utilisable.",
                )
                self._cleanup_build_staging(build_staging)
                self._notify_project_result(
                    False,
                    str(selected_path),
                    "La construction n'a produit aucun site statique utilisable.",
                )
                return

            if build_staging is not None:
                try:
                    candidate_output, final_output, backup_output = self._prepare_output_swap(
                        selected_path, analysis
                    )
                except Exception as exc:
                    self._cleanup_build_staging(build_staging)
                    QMessageBox.warning(
                        self,
                        "Nouvelle version non préparée",
                        f"La version précédente reste en ligne. {exc}",
                    )
                    self._notify_project_result(False, str(selected_path), str(exc))
                    return

        target_factory = getattr(analysis, "to_target", None)
        if final_output is not None:
            target = ProjectTarget(
                project_path=selected_path,
                serve_path=final_output,
                note="Reconstruction terminée dans un espace isolé.",
                project_type=str(value(analysis, "framework", "Site statique")),
                spa_fallback=bool(value(analysis, "spa_fallback", False)),
            )
        elif callable(target_factory):
            target = target_factory()
        else:
            serve_path = value(analysis, "serve_path", None)
            if serve_path is None:
                detail = str(value(analysis, "diagnostic", "Sortie introuvable."))
                QMessageBox.warning(self, "Sortie introuvable", detail)
                self._notify_project_result(False, str(selected_path), detail)
                return
            framework = str(value(analysis, "framework", "Site statique"))
            target = ProjectTarget(
                project_path=Path(value(analysis, "project_path")),
                serve_path=Path(serve_path),
                note=str(value(analysis, "diagnostic", "")),
                project_type=framework,
                spa_fallback=bool(value(analysis, "spa_fallback", False)),
            )

        preferred = (
            safe_int(value(active_server, "port", 0), 0)
            if active_server is not None
            else self._last_port_for_path(str(selected_path))
        ) or self._next_port()
        previous_target = None
        previous_id = ""
        if active_server is not None and force_rebuild:
            previous_id = str(value(active_server, "id", ""))
            previous_target = ProjectTarget(
                project_path=Path(str(value(active_server, "project_path", selected_path))),
                serve_path=Path(str(value(active_server, "serve_path", selected_path))),
                note=str(value(active_server, "note", "")),
                project_type=str(value(active_server, "project_type", "Site statique")),
                spa_fallback=bool(value(active_server, "spa_fallback", False)),
            )
            if (
                candidate_output is not None
                and final_output is not None
                and backup_output is not None
            ):
                try:
                    if os.path.lexists(final_output):
                        final_output.rename(backup_output)
                    candidate_output.rename(final_output)
                except Exception as exc:
                    self._rollback_output_swap(final_output, backup_output)
                    self._cleanup_build_staging(build_staging)
                    QMessageBox.warning(
                        self,
                        "Mise en ligne interrompue",
                        f"La version précédente reste en ligne. {exc}",
                    )
                    self._notify_project_result(False, str(selected_path), str(exc))
                    return
            try:
                previous_stopped = bool(self.manager.stop(previous_id))
                stop_detail = "Le serveur précédent n'a pas pu être arrêté."
            except Exception as exc:
                previous_stopped = False
                stop_detail = str(exc)
            if not previous_stopped:
                if final_output is not None and backup_output is not None:
                    self._rollback_output_swap(final_output, backup_output)
                self._cleanup_build_staging(build_staging)
                QMessageBox.warning(
                    self,
                    "Relance impossible",
                    "L'ancien serveur n'a pas pu être arrêté. Il reste disponible.",
                )
                self.refresh_all()
                self._notify_project_result(
                    False,
                    str(selected_path),
                    stop_detail,
                )
                return
        start_dialog = StaticStartDialog(self.manager, target, preferred, self)
        start_dialog.setStyleSheet(APP_STYLESHEET)
        self._preparation_dialogs.add(start_dialog)
        try:
            accepted = start_dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._preparation_dialogs.discard(start_dialog)
        server = start_dialog.server
        if not accepted or server is None:
            cancelled = bool(getattr(start_dialog, "cancelled", False))
            restored = False
            if final_output is not None and backup_output is not None:
                self._rollback_output_swap(final_output, backup_output)
            if previous_target is not None:
                restored = self._restore_previous_server(active_server, preferred)
            self.refresh_all()
            self._cleanup_build_staging(build_staging)
            if cancelled:
                self.statusBar().showMessage(
                    "Lancement annulé. L'ancienne version a été restaurée."
                    if restored
                    else "Lancement annulé.",
                    5000,
                )
                return
            detail = str(
                getattr(start_dialog, "error", "")
                or "Aucun serveur n'a été démarré."
            )
            QMessageBox.critical(
                self,
                "Impossible de lancer le site",
                f"{detail}\n\n"
                + (
                    "L'ancienne version a été remise en ligne."
                    if restored
                    else "Vérifiez que le projet existe et contient un site statique."
                ),
            )
            self._notify_project_result(False, str(selected_path), detail)
            return
        if backup_output is not None:
            self._remove_path(backup_output)
        self._cleanup_build_staging(build_staging)
        self.project_analyses[str(selected_path)] = analysis
        self._record_activity(
            "site_started",
            str(selected_path),
            f"Site lancé sur le port {safe_int(value(server, 'port', preferred), preferred)}.",
            "success",
        )
        self.refresh_all()
        actual_port = int(value(server, "port", preferred))
        note = str(value(server, "note", "")).strip()
        message = note or f"Le site est disponible sur le port {actual_port}."
        if actual_port != preferred:
            message = (
                f"Le port {preferred} est occupé. Le site a été lancé sur {actual_port}. "
                f"{message}"
            )
        self.statusBar().showMessage(message, 8000)
        self._notify_project_result(
            True,
            str(selected_path),
            f"Le site est en ligne sur le port {actual_port}.",
        )
        self._invoke_start_continuation(str(selected_path), server, on_started)
        should_open = (
            bool(self.settings.get("open_after_start", True))
            if open_after_start is None
            else bool(open_after_start)
        )
        if should_open:
            self._open_url(str(value(server, "url", "")))
        self.check_project_changes(str(selected_path), establish=True)

    def _find_server(self, server_id: str) -> Any | None:
        for server in self._manager_servers():
            if str(value(server, "id")) == server_id:
                return server
        return None

    def cancel_preparations(self) -> bool:
        completed = True
        for dialog in list(self._preparation_dialogs):
            completed = dialog.cancel_and_wait() and completed
        return completed

    def cancel_background_tasks(self) -> bool:
        """Best-effort final guard for direct QApplication shutdown paths."""
        completed = self.cancel_preparations()
        completed = self.cancel_remote_operations() and completed
        workers = [*self.analysis_workers, *self.change_workers]
        for worker in workers:
            worker.requestInterruption()
        for worker in workers:
            completed = bool(worker.wait(3000)) and completed
        if self.health_worker is not None and self.health_worker.isRunning():
            self.health_worker.request_cancel()
            completed = bool(self.health_worker.wait(3000)) and completed
        if (
            self.recovery_action_worker is not None
            and self.recovery_action_worker.isRunning()
        ):
            self.recovery_action_worker.request_cancel()
            completed = bool(self.recovery_action_worker.wait(5000)) and completed
        if self.maintenance_worker is not None and self.maintenance_worker.isRunning():
            self.maintenance_worker.requestInterruption()
            completed = bool(self.maintenance_worker.wait(5000)) and completed
        return completed

    def cancel_remote_operations(self) -> bool:
        completed = True
        workers = [
            dialog.worker
            for dialog in self._remote_dialogs.values()
            if dialog.worker is not None and dialog.worker.isRunning()
        ]
        workers.extend(
            worker for worker in self._remote_action_workers if worker.isRunning()
        )
        for worker in workers:
            worker.request_cancel()
        for worker in workers:
            completed = bool(worker.wait(8000)) and completed
        return completed

    def open_server(self, server_id: str) -> None:
        server = self._find_server(server_id)
        if server:
            self._open_url(str(value(server, "url", "")))

    def _open_url(self, url: str) -> None:
        if not url:
            return
        parts = urlsplit(url)
        query = [
            (name, content)
            for name, content in parse_qsl(parts.query, keep_blank_values=True)
            if name != "serverpilot"
        ]
        query.append(("serverpilot", str(int(time.time() * 1000))))
        url = urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
        )
        browser = str(self.settings.get("preferred_browser", "Google Chrome"))
        if browser == "Google Chrome":
            try:
                result = subprocess.run(
                    ["open", "-a", "Google Chrome", url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
                if result.returncode == 0:
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass
        QDesktopServices.openUrl(QUrl(url))

    def stop_server(self, server_id: str) -> bool:
        errors: list[str] = []
        server = self._find_server(server_id)
        if server is None:
            self.statusBar().showMessage("Ce site n'est plus actif.", 5000)
            self.refresh_all()
            return False
        project_path = str(value(server, "project_path", ""))
        if self.remote_shares is not None:
            try:
                self.remote_shares.stop(server_id)
            except Exception as exc:
                errors.append(f"Partage Internet : {exc}")
        if self.lan_exposure is not None:
            try:
                self.lan_exposure.stop(server_id)
            except Exception as exc:
                errors.append(f"Partage réseau : {exc}")
        try:
            result = self.manager.stop(server_id)
            if result is False:
                raise RuntimeError("Le processus n'a pas pu être arrêté.")
        except Exception as exc:
            errors.append(str(exc))
        self.refresh_all()
        if errors:
            QMessageBox.warning(self, "Arrêt incomplet", "\n".join(errors))
            self._notify_project_result(
                False,
                project_path,
                "Le site n'a pas pu être arrêté complètement.",
                action="arrêt",
            )
            return False
        else:
            self._record_activity(
                "site_stopped",
                project_path,
                "Le site et ses accès ont été arrêtés.",
                "success",
            )
            self._notify_project_result(
                True,
                project_path,
                "Le site et ses accès ont été arrêtés.",
                action="arrêt",
            )
            return True

    def _notify_project_result(
        self,
        succeeded: bool,
        project_path: str,
        message: str,
        *,
        action: str = "lancement",
    ) -> None:
        try:
            entry = self._entry_for_path(project_path)
            name = str(
                entry.get("displayName")
                or entry.get("projectName")
                or Path(project_path).name
            )
        except Exception:
            name = Path(project_path).name
        if succeeded:
            title = f"{action.capitalize()} terminé"
        else:
            article = "de l'" if action[:1].lower() in "aeiouyh" else "du "
            title = f"Échec {article}{action}"
        self._send_notification(title, f"{name or 'Projet local'} · {message}")

    def _send_notification(self, title: str, message: str) -> None:
        if self._notifier is None:
            return
        try:
            self._notifier(title, message)
        except Exception as exc:
            LOGGER.warning("Notification macOS impossible : %s", exc)

    def stop_all(self) -> bool:
        if not self._manager_servers():
            errors: list[str] = []
            if self.remote_shares is not None:
                try:
                    self.remote_shares.stop_all()
                except Exception as exc:
                    errors.append(f"Partage Internet : {exc}")
            if self.lan_exposure is not None:
                try:
                    self.lan_exposure.stop_all()
                except Exception as exc:
                    errors.append(f"Partage réseau : {exc}")
            if errors:
                details = "\n".join(errors)
                QMessageBox.warning(self, "Arrêt incomplet", details)
                self._send_notification("Arrêt incomplet", details)
                return False
            self.statusBar().showMessage("Aucun site à arrêter.", 4000)
            return True
        lan_error = ""
        remote_error = ""
        if self.remote_shares is not None:
            try:
                self.remote_shares.stop_all()
            except Exception as exc:
                remote_error = str(exc)
        if self.lan_exposure is not None:
            try:
                self.lan_exposure.stop_all()
            except Exception as exc:
                lan_error = str(exc)
        try:
            failures = self.manager.stop_all()
        except Exception as exc:
            details = str(exc)
            if lan_error:
                details = f"{details}\nPartage réseau : {lan_error}"
            if remote_error:
                details = f"{details}\nPartage Internet : {remote_error}"
            QMessageBox.critical(self, "Arrêt incomplet", details)
            self.refresh_all()
            self._send_notification(
                "Échec de l'arrêt",
                f"Tous les sites n'ont pas pu être arrêtés. {details}",
            )
            return False
        self.refresh_all()
        if failures or lan_error or remote_error:
            names = ", ".join(str(item) for item in failures)
            details = (
                f"ServerPilot n'a pas pu arrêter : {names}"
                if failures
                else "Les sites sont arrêtés."
            )
            if lan_error:
                details += f"\nPartage réseau : {lan_error}"
            if remote_error:
                details += f"\nPartage Internet : {remote_error}"
            QMessageBox.warning(
                self,
                "Certains serveurs répondent encore",
                details,
            )
            self._send_notification(
                "Arrêt incomplet",
                details,
            )
            return not failures and not lan_error and not remote_error
        self.statusBar().showMessage("Tous les sites ont été arrêtés.", 5000)
        self._send_notification(
            "Arrêt terminé",
            "Tous les sites et leurs accès ont été arrêtés.",
        )
        return True

    def toggle_mobile_preview(self, server_id: str) -> None:
        if self.lan_exposure is None:
            QMessageBox.warning(
                self,
                "Aperçu indisponible",
                "Le service de partage local n'est pas disponible.",
            )
            return
        server = self._find_server(server_id)
        if server is None:
            return
        if str(value(server, "server_type", "")) == "development-server":
            QMessageBox.information(
                self,
                "Aperçu téléphone indisponible",
                "Ce projet utilise un serveur de développement. ServerPilot ne "
                "l'expose pas au réseau local tant qu'un profil compatible n'a pas "
                "été validé.",
            )
            return
        exposure = self.lan_exposure.exposure_for(server_id)
        if exposure is None:
            answer = QMessageBox.question(
                self,
                "Activer l'aperçu sur téléphone",
                "Le site sera visible temporairement par les appareils connectés au "
                "même réseau Wi-Fi. Cette adresse n'est ni publique ni protégée par un "
                "mot de passe. Continuer ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            try:
                exposure = self.lan_exposure.start(server)
            except Exception as exc:
                QMessageBox.warning(self, "Partage impossible", str(exc))
                return
        dialog = MobilePreviewDialog(exposure, self)
        dialog.setStyleSheet(APP_STYLESHEET)
        dialog.copy_requested.connect(
            lambda url: self._copy_text(url, "Adresse réseau copiée.")
        )
        dialog.stop_requested.connect(self.stop_mobile_preview)
        self._detail_render_signature = None
        self.refresh_all()
        self._mobile_dialogs[server_id] = dialog
        try:
            dialog.exec()
        finally:
            if self._mobile_dialogs.get(server_id) is dialog:
                self._mobile_dialogs.pop(server_id, None)

    def stop_mobile_preview(self, server_id: str) -> None:
        if self.lan_exposure is not None:
            self.lan_exposure.stop(server_id)
        self._detail_render_signature = None
        self.refresh_all()
        self.statusBar().showMessage("Partage sur le réseau arrêté.", 5000)

    def _current_remote_share(self, path: str) -> tuple[Any | None, Any | None]:
        if self.remote_shares is None:
            return None, None
        server = self._active_server_for_path(path)
        if server is None:
            return None, None
        snapshot = self._remote_share_for_server(str(value(server, "id", "")))
        return server, snapshot

    def _close_remote_share_before_relaunch(
        self,
        server_id: str,
    ) -> tuple[bool, str]:
        if self._remote_share_for_server(server_id) is None:
            return True, ""
        try:
            self.remote_shares.stop(server_id)
        except Exception as exc:
            return False, str(exc)
        if self._remote_share_for_server(server_id) is not None:
            return False, "L'ancien accès Internet n'a pas pu être fermé."
        return True, ""

    def _stop_server_after_closing_share(self, server_id: str) -> bool:
        share_closed, _error = self._close_remote_share_before_relaunch(server_id)
        if not share_closed:
            return False
        return bool(self.manager.stop(server_id))

    def share_project(self, path: str) -> None:
        if self.remote_shares is None:
            QMessageBox.warning(
                self,
                "Partage indisponible",
                "Le gestionnaire de partage Internet n'est pas disponible.",
            )
            return
        canonical = self._canonical_project_path(path)
        if not Path(canonical).is_dir():
            self.relocate_project(path)
            return
        server = self._active_server_for_path(canonical)
        if self._server_can_be_shared(server):
            self.show_remote_share(str(value(server, "id", "")))
            return
        if server is not None:
            server_id = str(value(server, "id", ""))
            share_closed, share_error = self._close_remote_share_before_relaunch(
                server_id
            )
            if not share_closed:
                QMessageBox.warning(
                    self,
                    "Partage impossible",
                    "L'ancien accès Internet n'a pas pu être fermé. "
                    f"Le serveur n'a pas été relancé. {share_error}",
                )
                self.refresh_all()
                return
            try:
                stopped = bool(self.manager.stop(server_id))
            except Exception as exc:
                stopped = False
                error = str(exc)
            else:
                error = "Le serveur qui ne répond plus n'a pas pu être arrêté."
            if not stopped:
                QMessageBox.warning(self, "Partage impossible", error)
                return
            self.refresh_all()
        self.statusBar().showMessage("Lancement du projet avant le partage…")
        self.start_server(
            canonical,
            on_started=lambda _server, current=canonical: self._share_started_project(
                current
            ),
            open_after_start=False,
        )

    def _share_started_project(self, path: str) -> None:
        server = self._active_server_for_path(path)
        if not self._server_can_be_shared(server):
            self.statusBar().showMessage(
                "Le site n'est plus actif. Aucun partage n'a été préparé.",
                6000,
            )
            self.refresh_all()
            return
        self.show_remote_share(str(value(server, "id", "")))

    def _menu_share_stop_completed(
        self,
        path: str,
        server_id: str,
        succeeded: bool,
        error: str,
    ) -> None:
        self._stopping_share_ids.discard(server_id)
        self.refresh_all()
        if succeeded:
            self.statusBar().showMessage("Partage Internet fermé.", 5000)
            return
        QMessageBox.warning(
            self,
            "Fermeture impossible",
            error or "Ce partage n'est plus actif.",
        )

    def _remote_action_worker_finished(
        self,
        worker: RemoteShareActionThread,
        server_id: str = "",
    ) -> None:
        self._remote_action_workers.discard(worker)
        if server_id:
            self._stopping_share_ids.discard(server_id)

    def _remote_share_state_changed(self, _server_id: str) -> None:
        self._detail_render_signature = None
        self.refresh_all()

    def _remote_share_manager_event(self, server_id: str, active: bool) -> None:
        was_active = server_id in self._known_remote_share_ids
        if active:
            self._known_remote_share_ids.add(server_id)
        else:
            self._known_remote_share_ids.discard(server_id)
        if active == was_active or self._closing:
            return
        self._detail_render_signature = None
        self.refresh_all()

    def show_remote_share(self, server_id: str) -> None:
        if self.remote_shares is None:
            QMessageBox.warning(
                self,
                "Partage indisponible",
                "Le gestionnaire de partage Internet n'est pas disponible.",
            )
            return
        server = self._find_server(server_id)
        if server is None:
            QMessageBox.warning(
                self,
                "Site introuvable",
                "Ce site n'est plus actif. Aucun accès Internet n'a été créé.",
            )
            return
        if not self._server_can_be_shared(server):
            self.share_project(str(value(server, "project_path", "")))
            return
        existing = self._remote_dialogs.get(server_id)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return
        dialog = RemoteShareDialog(self.remote_shares, server, self)
        dialog.setStyleSheet(APP_STYLESHEET)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._remote_dialogs[server_id] = dialog
        dialog.state_changed.connect(self._remote_share_state_changed)
        dialog.finished.connect(
            lambda _result, current_id=server_id, current=dialog: self._remote_share_closed(
                current_id,
                current,
            )
        )
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _remote_share_closed(
        self,
        server_id: str,
        dialog: RemoteShareDialog,
    ) -> None:
        if self._remote_dialogs.get(server_id) is dialog:
            self._remote_dialogs.pop(server_id, None)
        if not self._closing:
            self._detail_render_signature = None
            self.refresh_all()

    def show_logs(self, server_id: str) -> None:
        server = self._find_server(server_id)
        if not server:
            return
        window = LogsWindow(server, self)
        window.setStyleSheet(APP_STYLESHEET)
        window.destroyed.connect(lambda: self._forget_log_window(window))
        window.show()
        self._log_windows.append(window)

    def _forget_log_window(self, window: LogsWindow) -> None:
        if window in self._log_windows:
            self._log_windows.remove(window)

    def copy_url(self, server_id: str) -> None:
        server = self._find_server(server_id)
        if server:
            QGuiApplication.clipboard().setText(str(value(server, "url", "")))
            self.statusBar().showMessage("Adresse copiée.", 2500)

    def reveal_server(self, server_id: str) -> None:
        server = self._find_server(server_id)
        if server:
            self.reveal_in_finder(str(value(server, "project_path", "")))

    def reveal_in_finder(self, path: str) -> None:
        if not path:
            return
        try:
            target = Path(path).expanduser()
            if target.exists():
                subprocess.Popen(["open", "-R", str(target)])
                return
            parent = target.parent
            while parent != parent.parent and not parent.exists():
                parent = parent.parent
            subprocess.Popen(["open", str(parent)])
        except OSError as exc:
            QMessageBox.warning(self, "Finder indisponible", str(exc))

    def remove_history(self, path: str) -> None:
        answer = QMessageBox.question(
            self,
            "Retirer ce projet de ServerPilot",
            "Le projet restera intact sur votre Mac. Seule son entrée dans "
            "la bibliothèque de ServerPilot sera supprimée.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        remover = getattr(self.store, "remove_history", None)
        if not callable(remover):
            remover = getattr(self.store, "remove_history_entry", None)
        if callable(remover):
            remover(path)
        self.refresh_all()

    def save_settings(self) -> None:
        candidate = {
            **self.settings,
            "start_port": self.port_input.value(),
            "preferred_browser": self.browser_input.currentText(),
            "open_after_start": self.open_after_input.isChecked(),
            "stop_on_quit": self.stop_on_quit_input.isChecked(),
            "log_retention_days": self.log_retention_input.value(),
        }
        saver = getattr(self.store, "save_settings", None)
        try:
            if callable(saver):
                saver(candidate)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Réglages non enregistrés", str(exc))
            return
        self.settings = candidate
        self.statusBar().showMessage("Réglages enregistrés.", 4000)
        self.refresh_all()

    def cleanup_old_logs(self, checked: bool = False, *, silent: bool = False) -> None:
        del checked
        if self.maintenance_worker is not None and self.maintenance_worker.isRunning():
            if not silent:
                self.statusBar().showMessage("Un entretien est déjà en cours.", 4000)
            return
        cleaner = getattr(self.store, "cleanup_serverpilot_logs", None)
        if not callable(cleaner):
            if not silent:
                QMessageBox.warning(
                    self,
                    "Entretien indisponible",
                    "Cette installation ne prend pas en charge le nettoyage des journaux.",
                )
            return
        retention_days = self.log_retention_input.value()
        active_records = self._manager_servers()
        worker = MaintenanceThread(
            lambda: list(
                cleaner(
                    retention_days=retention_days,
                    active_records=active_records,
                )
            ),
            self,
        )
        self.maintenance_worker = worker
        worker.completed.connect(
            lambda removed, error, quiet=silent: self._maintenance_completed(
                list(removed or []),
                str(error),
                silent=quiet,
            )
        )
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _maintenance_completed(
        self,
        removed: list[Path],
        error: str,
        *,
        silent: bool,
    ) -> None:
        self.maintenance_worker = None
        if error:
            if not silent:
                QMessageBox.warning(self, "Nettoyage impossible", error)
            return
        if removed:
            self._record_activity(
                "logs_cleaned",
                "",
                f"{len(removed)} ancien{'s' if len(removed) != 1 else ''} "
                f"journal{'aux' if len(removed) != 1 else ''} supprimé"
                f"{'s' if len(removed) != 1 else ''}.",
                "success",
            )
        if not silent:
            self.statusBar().showMessage(
                (
                    f"{len(removed)} ancien(s) journal(aux) supprimé(s)."
                    if removed
                    else "Aucun ancien journal à supprimer."
                ),
                5000,
            )

    def _run_scheduled_maintenance(self) -> None:
        if self._closing or self._quit_requested:
            return
        self.cleanup_old_logs(silent=True)

    def _show_first_run_guide(self, automatic: bool = False) -> None:
        if automatic and (not self.isVisible() or self._closing):
            return
        dialog = WelcomeDialog(self)
        if automatic:
            self._welcome_dialog = dialog
            dialog.accepted.connect(self._complete_onboarding)
            dialog.finished.connect(lambda _result: setattr(self, "_welcome_dialog", None))
            dialog.open()
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._complete_onboarding()

    def _complete_onboarding(self) -> None:
        self.settings = {**self.settings, "onboarding_completed": True}
        saver = getattr(self.store, "save_settings", None)
        if callable(saver):
            saver(self.settings)

    def export_backup(self) -> None:
        suggested = (
            Path.home()
            / "Desktop"
            / f"ServerPilot-Sauvegarde-{datetime.now().strftime('%Y-%m-%d')}.serverpilot-backup"
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Exporter une sauvegarde",
            str(suggested),
            "Sauvegarde ServerPilot (*.serverpilot-backup)",
        )
        if not path:
            return
        if not path.endswith(".serverpilot-backup"):
            path += ".serverpilot-backup"
        try:
            BackupService(self.store, __version__).export_to(path)
        except (OSError, BackupError) as exc:
            QMessageBox.warning(self, "Sauvegarde impossible", str(exc))
            return
        self.statusBar().showMessage("Sauvegarde exportée.", 5000)

    def restore_backup(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Restaurer une sauvegarde",
            str(Path.home() / "Desktop"),
            "Sauvegarde ServerPilot (*.serverpilot-backup)",
        )
        if not path:
            return
        active_count = len(self._manager_servers())
        suffix = (
            f"\n\n{active_count} site{'s' if active_count != 1 else ''} "
            "actif(s) sera/seront arrêté(s) avant la restauration."
            if active_count
            else ""
        )
        answer = QMessageBox.question(
            self,
            "Restaurer cette sauvegarde ?",
            "La bibliothèque, les espaces et les réglages actuels seront remplacés."
            + suffix,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if active_count and not self.stop_all():
            return
        try:
            counts = BackupService(self.store, __version__).restore_from(path)
        except BackupError as exc:
            QMessageBox.warning(self, "Restauration impossible", str(exc))
            return
        self.settings = self._load_settings()
        self.port_input.setValue(safe_int(self.settings.get("start_port"), 4174))
        self.browser_input.setCurrentText(
            str(self.settings.get("preferred_browser", "Google Chrome"))
        )
        self.open_after_input.setChecked(
            bool(self.settings.get("open_after_start", True))
        )
        self.stop_on_quit_input.setChecked(
            bool(self.settings.get("stop_on_quit", True))
        )
        self.log_retention_input.setValue(
            safe_int(self.settings.get("log_retention_days"), 30)
        )
        self.project_analyses.clear()
        self.refresh_all()
        self._start_library_analysis()
        QMessageBox.information(
            self,
            "Sauvegarde restaurée",
            f"{counts['projects']} projet(s) et {counts['workspaces']} espace(s) restaurés.",
        )

    def check_for_updates(self) -> None:
        if self.update_worker is not None and self.update_worker.isRunning():
            return
        self.check_update_button.setEnabled(False)
        self.update_status_label.setText("Vérification en cours…")
        self.update_worker = UpdateCheckThread(
            __version__,
            str(self.settings.get("update_manifest_url", "")),
            self,
        )
        self.update_worker.completed.connect(self._update_check_finished)
        self.update_worker.finished.connect(
            lambda: self.check_update_button.setEnabled(True)
        )
        self.update_worker.start()

    def _update_check_finished(self, result: Any) -> None:
        self.update_status_label.setText(str(value(result, "message", "")))
        if str(value(result, "status", "")) != "available":
            return
        box = QMessageBox(self)
        box.setWindowTitle("Mise à jour disponible")
        box.setText(str(value(result, "message", "")))
        notes = str(value(result, "notes", "")).strip()
        if notes:
            box.setInformativeText(notes)
        download = box.addButton(
            "Télécharger", QMessageBox.ButtonRole.AcceptRole
        )
        box.addButton("Plus tard", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == download:
            QDesktopServices.openUrl(
                QUrl(str(value(result, "download_url", "")))
            )

    def _tick(self) -> None:
        for card in self.server_cards:
            card.refresh()
        if self.selected_project_path and self.pages.currentIndex() == 6:
            self._update_detail_uptime(
                self._active_by_path().get(self.selected_project_path)
            )

    def _reconcile(self) -> None:
        stale_shares: list[str] = []
        if self.remote_shares is not None:
            try:
                stale_shares = list(
                    self.remote_shares.sync_servers(self._manager_servers()) or ()
                )
            except Exception:
                pass
        if stale_shares:
            self._detail_render_signature = None
            self.refresh_all()
        else:
            self._ensure_site_previews(self._manager_servers())
        self._start_health_check()

    def resizeEvent(self, event) -> None:  # noqa: N802
        compact = self.width() < 1120
        detail_layout_changed = compact != self._detail_compact_mode
        self._detail_compact_mode = compact
        if hasattr(self, "sidebar"):
            self.sidebar.setFixedWidth(200 if compact else 224)
        margins = (20, 20, 20, 20) if compact else (28, 24, 28, 24)
        for layout in self._content_layouts:
            layout.setContentsMargins(*margins)
        super().resizeEvent(event)
        if detail_layout_changed and self.selected_project_path:
            self._detail_render_signature = None
            QTimer.singleShot(0, self._render_project_detail)
        if self.project_view == "grid" and hasattr(self, "gallery_resize_timer"):
            self.gallery_resize_timer.start()

    def _refill_gallery_if_needed(self) -> None:
        geometry = self._gallery_geometry()
        if geometry != getattr(self, "_last_gallery_geometry", None):
            self._fill_projects()

    # --- Glisser-déposer de dossiers sur toute la fenêtre -----------------
    @staticmethod
    def _dropped_paths(event) -> list[str]:
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return []
        return [url.toLocalFile() for url in mime.urls() if url.isLocalFile() and url.toLocalFile()]

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        paths = self._dropped_paths(event)
        if not paths:
            event.ignore()
            return
        self._show_page(0)
        self.project_drop_zone.setVisible(True)
        self.project_drop_zone._set_active(True, len(paths))
        event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._dropped_paths(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self.project_drop_zone._set_active(False)
        self.project_drop_zone.setVisible(False)
        event.accept()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = self._dropped_paths(event)
        self.project_drop_zone._set_active(False)
        self.project_drop_zone.setVisible(False)
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.review_project_import(paths)

    # --- Aperçus manquants --------------------------------------------------
    def _preview_candidates(self) -> list[str]:
        """Projets prêts, sans aperçu, qu'on peut lancer sans rien installer."""
        active = self._active_by_path()
        candidates: list[str] = []
        for entry in self._library():
            path = str(value(entry, "projectPath", value(entry, "project_path", "")))
            if not path or stale_reason(path) is not None:
                continue
            key = self._canonical_project_path(path)
            if key in active or site_preview.existing_preview(self.store.data_dir, key):
                continue
            analysis = self.project_analyses.get(path, self.project_analyses.get(key))
            if analysis is None:
                continue
            profiles = tuple(value(analysis, "launch_profiles", ()) or ())
            static_ready = state_value(analysis) == "ready" and bool(value(analysis, "serve_path", ""))
            dynamic_ready = bool(profiles) and bool(value(profiles[0], "dependencies_present", False))
            if static_ready or dynamic_ready:
                candidates.append(key)
        return candidates

    def create_missing_previews(self) -> None:
        if self._preview_batch_running:
            return
        if site_preview.find_browser() is None:
            QMessageBox.information(
                self,
                "Aperçus indisponibles",
                "Les aperçus demandent Google Chrome, Chromium, Edge ou Brave.",
            )
            return
        candidates = self._preview_candidates()
        if not candidates:
            self.statusBar().showMessage("Tous les projets prêts ont déjà un aperçu.", 6000)
            return
        count = len(candidates)
        answer = QMessageBox.question(
            self,
            "Créer les aperçus manquants",
            f"ServerPilot va lancer {count} site{'s' if count != 1 else ''} un par un, "
            "le temps de prendre une capture de la page d'accueil, puis les arrêter.\n\n"
            "Les sites Node utilisent leur script habituel (npm run dev…). "
            "Rien n'est installé ni modifié dans les projets.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._preview_batch_running = True
        self.previews_button.setEnabled(False)
        notifier = self._preview_notifier
        manager = self.manager
        data_dir = Path(self.store.data_dir)

        def run() -> None:
            from serverpilot_local.core.project_analyzer import analyze_project

            done = 0
            for path in candidates:
                notifier.progress.emit(done, count)
                server = None
                try:
                    analysis = analyze_project(path)
                    profiles = tuple(analysis.launch_profiles or ())
                    if profiles and profiles[0].dependencies_present:
                        server = manager.start_profile(profiles[0])
                    elif analysis.state.value == "ready":
                        server = manager.start_target(analysis.to_target())
                    if server is not None:
                        url = str(getattr(server, "loopback_url", "") or getattr(server, "url", ""))
                        site_preview.capture_preview(url, site_preview.preview_path(data_dir, path))
                except Exception:
                    pass
                finally:
                    if server is not None:
                        try:
                            manager.stop(server.id)
                        except Exception:
                            pass
                done += 1
            notifier.progress.emit(done, count)
            notifier.batch_finished.emit(done)

        threading.Thread(target=run, name="serverpilot-preview-batch", daemon=True).start()

    def _preview_batch_progress(self, done: int, total: int) -> None:
        self.previews_button.setText(f"Aperçus {done} sur {total}…")
        if done:
            self._fill_projects()

    def _preview_batch_finished(self, _done: int) -> None:
        self._preview_batch_running = False
        self.previews_button.setEnabled(True)
        self.previews_button.setText("Créer les aperçus manquants")
        self.statusBar().showMessage("Aperçus créés.", 6000)
        self.refresh_all()

    def _stop_background_threads(self) -> None:
        """Dernier filet avant de quitter, quelle que soit la façon (Dock, macOS…).

        Qt arrête brutalement l'app si un QThread est détruit pendant qu'il tourne :
        on demande à chaque tâche de s'interrompre, puis on l'attend un peu.
        """
        self._closing = True
        try:
            threads = [thread for thread in self.findChildren(QThread) if thread.isRunning()]
        except RuntimeError:
            return
        for thread in threads:
            for stopper in ("requestInterruption", "request_cancel"):
                method = getattr(thread, stopper, None)
                if callable(method):
                    try:
                        method()
                    except RuntimeError:
                        pass
        for thread in threads:
            try:
                if not thread.wait(3000):
                    thread.terminate()
                    thread.wait(1000)
            except RuntimeError:
                pass

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self._closing:
            event.accept()
            return
        if self._menu_bar_available and not self._quit_requested:
            self.hide()
            event.ignore()
            return
        for worker in list(self.analysis_workers):
            worker.requestInterruption()
        for worker in list(self.change_workers):
            worker.requestInterruption()
        analysis_stopped = True
        for worker in list(self.analysis_workers):
            analysis_stopped = worker.wait(2500) and analysis_stopped
        for worker in list(self.change_workers):
            analysis_stopped = worker.wait(2500) and analysis_stopped
        if self.health_worker is not None and self.health_worker.isRunning():
            self.health_worker.request_cancel()
            analysis_stopped = self.health_worker.wait(3000) and analysis_stopped
        if (
            self.recovery_action_worker is not None
            and self.recovery_action_worker.isRunning()
        ):
            self.recovery_action_worker.request_cancel()
            analysis_stopped = (
                self.recovery_action_worker.wait(5000) and analysis_stopped
            )
        if self.maintenance_worker is not None and self.maintenance_worker.isRunning():
            self.maintenance_worker.requestInterruption()
            analysis_stopped = (
                self.maintenance_worker.wait(5000) and analysis_stopped
            )
        if not analysis_stopped:
            QMessageBox.warning(
                self,
                "Analyse encore active",
                "L'analyse des projets se termine. Réessayez dans un instant.",
            )
            self._quit_requested = False
            event.ignore()
            return
        if not self.cancel_preparations():
            QMessageBox.warning(
                self,
                "Préparation encore active",
                "Le processus de préparation ne s'est pas encore arrêté. Réessayez dans un instant.",
            )
            self._quit_requested = False
            event.ignore()
            return
        if not self.cancel_remote_operations():
            QMessageBox.warning(
                self,
                "Partage encore en préparation",
                "Le lien Internet est en cours de fermeture. Réessayez dans un instant.",
            )
            self._quit_requested = False
            event.ignore()
            return
        servers = self._manager_servers()
        if not servers or not bool(self.settings.get("stop_on_quit", True)):
            if self.remote_shares is not None:
                self.remote_shares.stop_all()
            if self.lan_exposure is not None:
                self.lan_exposure.stop_all()
            self._closing = True
            event.accept()
            if self._menu_bar_available:
                QTimer.singleShot(0, QCoreApplication.quit)
            return

        count = len(servers)
        answer = QMessageBox.question(
            self,
            "Quitter ServerPilot Local",
            f"{count} site{'s' if count > 1 else ''} "
            f"{'sont' if count > 1 else 'est'} encore actif{'s' if count > 1 else ''}.\n\n"
            "ServerPilot va les arrêter avant de quitter.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Ok,
        )
        if answer != QMessageBox.StandardButton.Ok:
            self._start_library_analysis()
            self._quit_requested = False
            event.ignore()
            return
        if not self.stop_all():
            self._start_library_analysis()
            self._quit_requested = False
            event.ignore()
            return
        self._closing = True
        event.accept()
        if self._menu_bar_available:
            QTimer.singleShot(0, QCoreApplication.quit)
