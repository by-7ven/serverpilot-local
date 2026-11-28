"""Reusable Qt widgets for the ServerPilot Local interface."""

from __future__ import annotations

import io
import inspect
import queue
import shlex
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QRectF, QSize, QThread, QTimer, Qt, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QMenu,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .styles import COLORS
from .icons import ui_icon, ui_pixmap


SHARE_DURATION_PRESETS = (
    ("15 minutes", 15 * 60),
    ("30 minutes", 30 * 60),
    ("1 heure", 60 * 60),
    ("2 heures", 2 * 60 * 60),
    ("4 heures", 4 * 60 * 60),
    ("8 heures", 8 * 60 * 60),
    ("24 heures", 24 * 60 * 60),
    ("3 jours", 3 * 24 * 60 * 60),
)
MAX_CUSTOM_SHARE_SECONDS = 7 * 24 * 60 * 60


def custom_share_duration_seconds(amount: int, multiplier: int) -> int:
    duration = int(amount) * int(multiplier)
    if duration < 5 * 60:
        raise ValueError("La durée minimale est de 5 minutes.")
    if duration > MAX_CUSTOM_SHARE_SECONDS:
        raise ValueError("La durée maximale est de 7 jours.")
    return duration


def format_share_remaining(seconds: int) -> str:
    remaining = max(0, int(seconds))
    if remaining < 60:
        return "moins d'une minute"
    minutes = remaining // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h" + (f" {minutes} min" if minutes else "")
    days, hours = divmod(hours, 24)
    return f"{days} j" + (f" {hours} h" if hours else "")


def value(item: Any, name: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def safe_int(raw: Any, default: int = 0) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def parse_datetime(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def format_uptime(started_at: Any) -> str:
    started = parse_datetime(started_at)
    if not started:
        return "Durée inconnue"
    seconds = max(0, int((datetime.now(timezone.utc) - started).total_seconds()))
    if seconds < 60:
        return f"Actif depuis {seconds} s"
    minutes = seconds // 60
    if minutes < 60:
        return f"Actif depuis {minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"Actif depuis {hours} h {minutes:02d}"
    days, hours = divmod(hours, 24)
    return f"Actif depuis {days} j {hours} h"


class StatusDot(QWidget):
    def __init__(self, color: str = COLORS["success"], parent: QWidget | None = None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(10, 10)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(1, 1, 8, 8)


class NavButton(QPushButton):
    def __init__(self, text: str, icon_name: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("NavButton")
        self.setIcon(ui_icon(icon_name))
        self.setIconSize(QSize(17, 17))
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(text)


class ProjectDropZone(QFrame):
    """Compact project drop target used above the library."""

    paths_dropped = Signal(list)
    choose_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ProjectDropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Importer des dossiers de projets")
        self.setToolTip("Cliquer pour choisir un dossier ou déposer plusieurs dossiers")
        self.setProperty("active", False)
        self.setMinimumHeight(60)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 9, 10, 9)
        layout.setSpacing(10)

        mark = QLabel()
        mark.setObjectName("DropMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(32, 32)
        mark.setPixmap(ui_pixmap("plus", 20))
        layout.addWidget(mark)

        copy = QVBoxLayout()
        copy.setSpacing(2)
        self.title = QLabel("Déposez un ou plusieurs dossiers")
        self.title.setObjectName("SectionTitle")
        copy.addWidget(self.title)
        detail = QLabel("Analyse avant ajout · aucune commande exécutée")
        detail.setObjectName("Muted")
        copy.addWidget(detail)
        layout.addLayout(copy, 1)

        choose = QPushButton("Choisir un dossier")
        choose.clicked.connect(self.choose_requested)
        layout.addWidget(choose)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.choose_requested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    @staticmethod
    def _local_paths(event) -> list[str]:
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return []
        return [
            url.toLocalFile()
            for url in mime.urls()
            if url.isLocalFile() and url.toLocalFile()
        ]

    def _set_active(self, active: bool, count: int = 0) -> None:
        self.setProperty("active", bool(active))
        self.title.setText(
            f"Relâchez pour analyser {count} élément{'s' if count != 1 else ''}"
            if active
            else "Déposez un ou plusieurs dossiers"
        )
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        paths = self._local_paths(event)
        if paths:
            self._set_active(True, len(paths))
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._local_paths(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_active(False)
        event.accept()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = self._local_paths(event)
        self._set_active(False)
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.paths_dropped.emit(paths)


class ImportAnalysisThread(QThread):
    candidate_ready = Signal(int, object)
    failed = Signal(str)
    completed = Signal(bool)

    def __init__(
        self,
        paths: list[str],
        known_paths: list[str],
        saved_profiles: dict[str, Any],
        requested_port: int,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.paths = list(paths)
        self.known_paths = list(known_paths)
        self.saved_profiles = dict(saved_profiles)
        self.requested_port = int(requested_port)
        self.results: tuple[Any, ...] = ()

    def run(self) -> None:
        from serverpilot_local.core.import_planner import analyze_import_candidates

        try:
            self.results = analyze_import_candidates(
                self.paths,
                known_paths=self.known_paths,
                saved_profiles=self.saved_profiles,
                requested_port=self.requested_port,
                cancel_requested=self.isInterruptionRequested,
                on_candidate=lambda index, candidate: self.candidate_ready.emit(
                    index, candidate
                ),
            )
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.completed.emit(self.isInterruptionRequested())


class ProjectImportDialog(QDialog):
    """Review one or more project folders before adding them to the library."""

    ADDABLE_STATUSES = {
        "ready",
        "action_required",
        "configuration_required",
    }

    def __init__(
        self,
        paths: list[str],
        *,
        known_paths: list[str],
        saved_profiles: dict[str, Any],
        requested_port: int,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._paths = [str(path) for path in paths if str(path)]
        self._known_paths = list(known_paths)
        self._saved_profiles = dict(saved_profiles)
        self._requested_port = int(requested_port)
        self._items: list[QTreeWidgetItem] = []
        self._candidates: dict[int, Any] = {}
        self._analysis_running = False
        self._current_suggestions: tuple[Path, ...] = ()
        self.worker: ImportAnalysisThread | None = None
        self.selected_candidates: tuple[Any, ...] = ()

        self.setWindowTitle("Importer des projets")
        self.setObjectName("ProjectImportDialog")
        self.setModal(True)
        self.setMinimumSize(900, 600)
        self.resize(980, 650)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        title = QLabel("Importer des projets")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        intro = QLabel(
            "Vérifiez ce que ServerPilot a détecté avant d'ajouter les dossiers. "
            "Aucune installation, construction ou commande ne sera exécutée pendant l'import."
        )
        intro.setObjectName("PageSubtitle")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        list_card = QFrame()
        list_card.setObjectName("Card")
        list_layout = QVBoxLayout(list_card)
        list_layout.setContentsMargins(12, 12, 12, 12)
        list_layout.setSpacing(9)
        list_title = QLabel("Dossiers à analyser")
        list_title.setObjectName("SectionTitle")
        list_layout.addWidget(list_title)
        self.tree = QTreeWidget()
        self.tree.setObjectName("ImportTree")
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Projet", "Détecté", "État"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.itemSelectionChanged.connect(self._render_selected)
        self.tree.itemChanged.connect(lambda *_: self._update_primary())
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        list_layout.addWidget(self.tree, 1)
        add_more = QPushButton("Ajouter un autre dossier…")
        add_more.setObjectName("LinkButton")
        add_more.clicked.connect(self._choose_more)
        list_layout.addWidget(add_more, 0, Qt.AlignmentFlag.AlignLeft)
        self.add_more_button = add_more
        splitter.addWidget(list_card)

        detail_card = QFrame()
        detail_card.setObjectName("Card")
        detail_layout = QVBoxLayout(detail_card)
        detail_layout.setContentsMargins(16, 15, 16, 15)
        detail_layout.setSpacing(9)
        self.detail_title = QLabel("Analyse en cours…")
        self.detail_title.setObjectName("SectionTitle")
        self.detail_title.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_title.setWordWrap(True)
        detail_layout.addWidget(self.detail_title)
        self.detail_status = QLabel("En attente")
        self.detail_status.setObjectName("ProjectStatus")
        detail_layout.addWidget(
            self.detail_status, 0, Qt.AlignmentFlag.AlignLeft
        )
        self.detected_label = self._detail_block(
            detail_layout, "Détecté", "Analyse en cours…"
        )
        self.reason_label = self._detail_block(
            detail_layout, "Pourquoi", "Les marqueurs du projet seront affichés ici."
        )
        self.launch_label = self._detail_block(
            detail_layout, "Au lancement", "Aucun mode proposé pour le moment."
        )
        self.command_label = self._detail_block(
            detail_layout,
            "Commande au lancement",
            "Aucune commande exécutée pendant l'import.",
            monospace=True,
        )
        self.directory_label = self._detail_block(
            detail_layout, "Dossier de travail", "Non disponible", monospace=True
        )
        self.diagnostic_label = self._detail_block(
            detail_layout, "À savoir", "Analyse en cours…"
        )
        self.suggestions_button = QPushButton("Analyser les projets trouvés")
        self.suggestions_button.clicked.connect(self._use_suggestions)
        self.suggestions_button.setVisible(False)
        detail_layout.addWidget(
            self.suggestions_button, 0, Qt.AlignmentFlag.AlignLeft
        )
        detail_layout.addStretch()
        detail_scroll = QScrollArea()
        detail_scroll.setObjectName("ImportDetailScroll")
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        detail_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        detail_scroll.setWidget(detail_card)
        splitter.addWidget(detail_scroll)
        splitter.setSizes([430, 500])
        layout.addWidget(splitter, 1)

        footer = QHBoxLayout()
        self.summary = QLabel("Préparation de l'analyse…")
        self.summary.setObjectName("Muted")
        footer.addWidget(self.summary, 1)
        self.cancel_button = QPushButton("Annuler l'analyse")
        self.cancel_button.clicked.connect(self._cancel_or_close)
        footer.addWidget(self.cancel_button)
        self.primary_button = QPushButton("Ajouter les projets")
        self.primary_button.setObjectName("PrimaryButton")
        self.primary_button.setEnabled(False)
        self.primary_button.clicked.connect(self._accept_selected)
        footer.addWidget(self.primary_button)
        layout.addLayout(footer)

        self._start_analysis()

    @staticmethod
    def _detail_block(
        layout: QVBoxLayout,
        caption: str,
        text: str,
        *,
        monospace: bool = False,
    ) -> QLabel:
        heading = QLabel(caption.upper())
        heading.setObjectName("Eyebrow")
        layout.addWidget(heading)
        value_label = QLabel(text)
        value_label.setWordWrap(True)
        value_label.setTextFormat(Qt.TextFormat.PlainText)
        value_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        value_label.setObjectName("ImportCommand" if monospace else "Muted")
        layout.addWidget(value_label)
        return value_label

    def _start_analysis(self) -> None:
        if self.worker is not None:
            try:
                if self.worker.isRunning():
                    return
            except RuntimeError:
                self.worker = None
        self.tree.clear()
        self._items = []
        self._candidates.clear()
        self._current_suggestions = ()
        self.suggestions_button.setVisible(False)
        self.detail_title.setText("Analyse en cours…")
        self.detail_status.setText("En attente")
        self.detected_label.setText("Analyse en cours…")
        self.reason_label.setText("Les marqueurs du projet seront affichés ici.")
        self.launch_label.setText("Aucun mode proposé pour le moment.")
        self.command_label.setText("Aucune commande exécutée pendant l'import.")
        self.directory_label.setText("Non disponible")
        self.diagnostic_label.setText("Analyse en cours…")
        self.selected_candidates = ()
        for raw_path in self._paths:
            path = Path(raw_path).expanduser()
            item = QTreeWidgetItem(
                [path.name or str(path), "Analyse…", "En attente"]
            )
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            item.setToolTip(0, str(path))
            self.tree.addTopLevelItem(item)
            self._items.append(item)
        if self._items:
            self.tree.setCurrentItem(self._items[0])

        self._analysis_running = True
        self.add_more_button.setEnabled(False)
        self.primary_button.setEnabled(False)
        self.cancel_button.setText("Annuler l'analyse")
        self.summary.setText(
            f"Analyse de {len(self._paths)} élément"
            f"{'s' if len(self._paths) != 1 else ''}…"
        )
        worker = ImportAnalysisThread(
            self._paths,
            self._known_paths,
            self._saved_profiles,
            self._requested_port,
            self,
        )
        self.worker = worker
        worker.candidate_ready.connect(self._candidate_ready)
        worker.failed.connect(self._analysis_failed)
        worker.completed.connect(self._analysis_completed)
        worker.finished.connect(
            lambda current=worker: self._worker_finished(current)
        )
        worker.start()

    def _worker_finished(self, worker: ImportAnalysisThread) -> None:
        if self.worker is worker:
            self.worker = None
        worker.deleteLater()

    def _analysis_failed(self, message: str) -> None:
        self.detail_status.setText("Analyse impossible")
        self.detail_status.setProperty("state", "error")
        self.detail_status.style().unpolish(self.detail_status)
        self.detail_status.style().polish(self.detail_status)
        self.diagnostic_label.setText(
            "L'analyse a rencontré une erreur interne. "
            f"Aucun projet n'a été ajouté.\n\nDétail : {message}"
        )

    @staticmethod
    def _status_presentation(candidate: Any) -> tuple[str, str]:
        status = str(value(value(candidate, "status", ""), "value", value(candidate, "status", "")))
        mapping = {
            "ready": ("Prêt", "ready"),
            "action_required": ("Préparation requise", "warning"),
            "configuration_required": ("Configuration requise", "warning"),
            "existing": ("Déjà ajouté", "ready"),
            "duplicate": ("Déjà ajouté", "warning"),
            "invalid": ("Entrée invalide", "error"),
            "container": ("Projets trouvés", "warning"),
        }
        return mapping.get(status, ("À vérifier", "warning"))

    def _candidate_ready(self, index: int, candidate: Any) -> None:
        if not 0 <= index < len(self._items):
            return
        item = self._items[index]
        self._candidates[index] = candidate
        analysis = value(candidate, "analysis", None)
        label, _state = self._status_presentation(candidate)
        item.setText(1, str(value(analysis, "framework", "Non reconnu")))
        item.setText(2, label)
        item.setToolTip(1, item.text(1))
        item.setToolTip(2, label)
        status = str(value(value(candidate, "status", ""), "value", value(candidate, "status", "")))
        if status in self.ADDABLE_STATUSES:
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                0,
                Qt.CheckState.Unchecked
                if status == "configuration_required"
                else Qt.CheckState.Checked,
            )
        else:
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
        self._refresh_summary()
        if self.tree.currentItem() is item:
            self._render_candidate(candidate)

    def _analysis_completed(self, cancelled: bool) -> None:
        self._analysis_running = False
        self.add_more_button.setEnabled(True)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Fermer")
        self._refresh_summary(
            "Analyse interrompue. Les résultats terminés restent disponibles."
            if cancelled
            else ""
        )
        self._render_selected()
        self._update_primary()

    def _refresh_summary(self, prefix: str = "") -> None:
        labels = [
            self._status_presentation(candidate)[0]
            for candidate in self._candidates.values()
        ]
        ready = sum(label == "Prêt" for label in labels)
        attention = sum(
            label in {"Préparation requise", "Configuration requise"}
            for label in labels
        )
        ignored = len(labels) - ready - attention
        text = (
            (
                f"{len(labels)} sur {len(self._paths)} analysé"
                f"{'s' if len(labels) != 1 else ''} · "
                if self._analysis_running
                else ""
            )
            +
            f"{ready} prêt{'s' if ready != 1 else ''} · "
            f"{attention} à vérifier · {ignored} ignoré{'s' if ignored != 1 else ''}"
        )
        self.summary.setText(f"{prefix}  {text}".strip())
        self._update_primary()

    def _selected(self) -> tuple[Any, ...]:
        selected: list[Any] = []
        for index, item in enumerate(self._items):
            candidate = self._candidates.get(index)
            if candidate is None:
                continue
            status = str(
                value(
                    value(candidate, "status", ""),
                    "value",
                    value(candidate, "status", ""),
                )
            )
            if (
                item.checkState(0) == Qt.CheckState.Checked
                and status in self.ADDABLE_STATUSES
            ):
                selected.append(candidate)
        return tuple(selected)

    def _update_primary(self) -> None:
        count = len(self._selected())
        self.primary_button.setText(
            f"Ajouter {count} projet{'s' if count != 1 else ''}"
        )
        self.primary_button.setEnabled(not self._analysis_running and count > 0)

    def _render_selected(self) -> None:
        item = self.tree.currentItem()
        if item is None:
            return
        index = self.tree.indexOfTopLevelItem(item)
        candidate = self._candidates.get(index)
        if candidate is not None:
            self._render_candidate(candidate)

    def _render_candidate(self, candidate: Any) -> None:
        analysis = value(candidate, "analysis", None)
        proposal = value(candidate, "proposal", None)
        path = value(candidate, "canonical_path", None) or value(
            candidate, "requested_path", ""
        )
        label, state = self._status_presentation(candidate)
        self.detail_title.setText(Path(str(path)).name or str(path))
        self.detail_status.setText(label)
        self.detail_status.setProperty("state", state)
        self.detail_status.style().unpolish(self.detail_status)
        self.detail_status.style().polish(self.detail_status)

        self.detected_label.setText(
            str(value(analysis, "framework", "Aucun projet reconnu"))
        )
        evidence = tuple(value(analysis, "evidence", ()) or ())
        self.reason_label.setText(
            " · ".join(str(part) for part in evidence)
            if evidence
            else str(value(analysis, "diagnostic", "Ce chemin ne peut pas être analysé."))
        )
        mode = value(proposal, "mode", None)
        mode_value = str(value(mode, "value", mode or ""))
        mode_labels = {
            "dev": "Serveur de développement",
            "preview": "Aperçu de la technologie",
            "start": "Démarrage du projet",
            "static": "Aperçu statique intégré",
        }
        self.launch_label.setText(
            mode_labels.get(mode_value, "Configuration manuelle nécessaire")
            + (
                f" · port demandé {value(proposal, 'requested_port', self._requested_port)}"
                if proposal is not None
                else ""
            )
        )
        command = ()
        materialize = getattr(proposal, "materialize_command", None)
        if callable(materialize):
            try:
                command = materialize()
            except (TypeError, ValueError):
                command = tuple(value(proposal, "command_argv", ()) or ())
        self.command_label.setText(
            format_command(command)
            if command
            else "Aucune commande sûre proposée."
        )
        self.directory_label.setText(
            str(value(proposal, "working_directory", path))
        )
        issues = tuple(value(candidate, "issues", ()) or ())
        diagnostic = str(value(analysis, "diagnostic", "")).strip()
        issue_text = "\n".join(
            f"• {value(issue, 'message', '')} "
            f"Action : {value(issue, 'action_label', 'Vérifier le projet')}."
            for issue in issues
        )
        self.diagnostic_label.setText(
            issue_text or diagnostic or "Le projet peut être ajouté tel quel."
        )
        suggestions = tuple(value(candidate, "suggested_children", ()) or ())
        self._current_suggestions = suggestions
        self.suggestions_button.setVisible(
            bool(suggestions) and not self._analysis_running
        )

    def _use_suggestions(self) -> None:
        if self._analysis_running:
            return
        suggestions = self._current_suggestions
        if not suggestions:
            return
        combined = [*self._paths, *(str(path) for path in suggestions)]
        self._paths = combined
        self._start_analysis()

    def _choose_more(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "Ajouter un dossier à l'import",
            str(Path.home() / "Documents"),
            QFileDialog.Option.ShowDirsOnly,
        )
        if not path:
            return
        self._paths = [*self._paths, path]
        self._start_analysis()

    def _cancel_or_close(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.requestInterruption()
            self.cancel_button.setText("Arrêt en cours…")
            self.cancel_button.setEnabled(False)
            return
        self.reject()

    def _accept_selected(self) -> None:
        selected = self._selected()
        if not selected:
            QMessageBox.warning(
                self,
                "Aucun projet sélectionné",
                "Cochez au moins un projet à ajouter.",
            )
            return
        self.selected_candidates = selected
        self.accept()

    def reject(self) -> None:
        if not self.cancel_and_wait():
            self.detail_status.setText("Arrêt en cours")
            self.diagnostic_label.setText(
                "ServerPilot termine l'analyse en cours avant de fermer cette fenêtre."
            )
            return
        super().reject()

    def cancel_and_wait(self, timeout_ms: int = 4000) -> bool:
        try:
            running = self.worker is not None and self.worker.isRunning()
        except RuntimeError:
            self.worker = None
            running = False
        if not running:
            return True
        assert self.worker is not None
        self.worker.requestInterruption()
        return bool(self.worker.wait(timeout_ms))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        try:
            running = self.worker is not None and self.worker.isRunning()
        except RuntimeError:
            self.worker = None
            running = False
        if running:
            assert self.worker is not None
            self.worker.requestInterruption()
            if not self.worker.wait(4000):
                event.ignore()
                return
        event.accept()


class ServerCard(QFrame):
    open_requested = Signal(str)
    stop_requested = Signal(str)
    logs_requested = Signal(str)
    copy_requested = Signal(str)
    finder_requested = Signal(str)
    mobile_requested = Signal(str)
    remote_requested = Signal(str)

    def __init__(
        self,
        server: Any,
        parent: QWidget | None = None,
        *,
        lan_shared: bool = False,
        internet_shared: bool = False,
    ):
        super().__init__(parent)
        self.server = server
        self.server_id = str(value(server, "id"))
        self.setObjectName("Card")
        self.setMinimumHeight(124)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.dot = StatusDot()
        top.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop)

        identity = QVBoxLayout()
        identity.setSpacing(3)
        name = QLabel(str(value(server, "project_name", "Projet local")))
        name.setObjectName("SectionTitle")
        identity.addWidget(name)
        self.meta = QLabel()
        self.meta.setObjectName("CardMeta")
        identity.addWidget(self.meta)
        top.addLayout(identity, 1)

        self.uptime = QLabel()
        self.uptime.setObjectName("Muted")
        top.addWidget(self.uptime, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.url_label = QLabel()
        self.url_label.setStyleSheet(
            'font-family: "SF Mono", Menlo, monospace; color: #79C0FF;'
        )
        self.url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bottom.addWidget(self.url_label, 1)

        menu_button = QToolButton()
        menu_button.setObjectName("MoreButton")
        menu_button.setIcon(ui_icon("more"))
        menu_button.setIconSize(QSize(18, 18))
        menu_button.setToolTip("Plus d'actions")
        menu_button.setAccessibleName("Plus d'actions pour ce site")
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(menu_button)
        copy_action = menu.addAction("Copier l'adresse")
        copy_action.triggered.connect(lambda: defer(self, lambda: self.copy_requested.emit(self.server_id)))
        logs_action = menu.addAction("Afficher le journal")
        logs_action.triggered.connect(lambda: defer(self, lambda: self.logs_requested.emit(self.server_id)))
        mobile_action = menu.addAction(
            "Gérer l'aperçu sur téléphone" if lan_shared else "Aperçu sur téléphone"
        )
        mobile_supported = str(value(server, "server_type", "")) != "development-server"
        mobile_action.setEnabled(mobile_supported or lan_shared)
        if not mobile_supported:
            mobile_action.setToolTip(
                "Disponible uniquement pour les sites statiques dans cette version"
            )
        mobile_action.triggered.connect(lambda: defer(self, lambda: self.mobile_requested.emit(self.server_id)))
        remote_action = menu.addAction(
            "Gérer le partage Internet"
            if internet_shared
            else "Partager sur Internet"
        )
        remote_action.triggered.connect(lambda: defer(self, lambda: self.remote_requested.emit(self.server_id)))
        finder_action = menu.addAction("Afficher dans Finder")
        finder_action.triggered.connect(lambda: defer(self, lambda: self.finder_requested.emit(self.server_id)))
        menu_button.setMenu(menu)
        bottom.addWidget(menu_button)

        stop_button = QPushButton("Arrêter")
        stop_button.setObjectName("DangerButton")
        stop_button.setToolTip("Arrêter ce site local")
        stop_button.clicked.connect(lambda: self.stop_requested.emit(self.server_id))
        bottom.addWidget(stop_button)

        open_button = QPushButton("Ouvrir")
        open_button.setObjectName("PrimaryButton")
        open_button.setToolTip("Ouvrir le site dans le navigateur")
        open_button.clicked.connect(lambda: self.open_requested.emit(self.server_id))
        bottom.addWidget(open_button)
        outer.addLayout(bottom)

        self.refresh()

    def refresh(self) -> None:
        project_path = Path(str(value(self.server, "project_path", "")))
        serve_path = Path(str(value(self.server, "serve_path", project_path)))
        try:
            served = serve_path.relative_to(project_path)
            served_text = "racine" if str(served) == "." else f"{served}/"
        except ValueError:
            served_text = str(serve_path)
        note = str(value(self.server, "note", "")).strip()
        pid = safe_int(value(self.server, "pid", 0))
        project_type = str(value(self.server, "project_type", "Site statique"))
        details = f"{project_type} · dossier servi : {served_text}"
        self.meta.setText(details)
        tooltip = f"Dossier : {serve_path}\nPID : {pid or 'non disponible'}"
        if note:
            tooltip += f"\n{note}"
        self.meta.setToolTip(tooltip)
        url = str(value(self.server, "url", ""))
        self.url_label.setText(url)
        self.url_label.setToolTip(url)
        self.uptime.setText(format_uptime(value(self.server, "started_at")))
        status = str(value(self.server, "status", "running")).lower()
        healthy = status in {"running", "active", "en ligne"}
        self.dot.set_color(COLORS["success"] if healthy else COLORS["warning"])
        if not healthy:
            self.uptime.setText("Le processus existe mais le site ne répond plus")


class RecoveryCard(QFrame):
    action_requested = Signal(str, str)
    logs_requested = Signal(str)

    def __init__(self, issue: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.issue = issue
        self.issue_id = str(value(issue, "id", ""))
        self.action = str(value(issue, "action", "dismiss"))
        self.server_id = str(value(issue, "server_id", ""))
        severity = str(value(issue, "severity", "info"))
        palette = {
            "error": (COLORS["danger"], "À réparer"),
            "warning": (COLORS["warning"], "À vérifier"),
            "info": (COLORS["accent"], "Corrigé"),
        }
        color, state_label = palette.get(severity, palette["info"])

        self.setObjectName("RecoveryCard")
        self.setProperty("severity", severity)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(12)

        dot = StatusDot(color)
        outer.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)

        copy = QVBoxLayout()
        copy.setSpacing(4)
        heading = QHBoxLayout()
        title = QLabel(str(value(issue, "title", "Vérification nécessaire")))
        title.setObjectName("SectionTitle")
        heading.addWidget(title)
        state = QLabel(state_label)
        state.setObjectName("HealthStatus")
        state.setProperty("severity", severity)
        heading.addWidget(state)
        heading.addStretch()
        copy.addLayout(heading)

        message = QLabel(str(value(issue, "message", "")))
        message.setObjectName("CardMeta")
        message.setWordWrap(True)
        copy.addWidget(message)

        project_path = str(value(issue, "project_path", "")).strip()
        port = safe_int(value(issue, "port", 0))
        details = " · ".join(
            part
            for part in (
                Path(project_path).name if project_path else "",
                f"port {port}" if port else "",
            )
            if part
        )
        if details:
            meta = QLabel(details)
            meta.setObjectName("Eyebrow")
            meta.setToolTip(project_path)
            copy.addWidget(meta)
        outer.addLayout(copy, 1)

        actions = QVBoxLayout()
        actions.setSpacing(8)
        action_button = QPushButton(
            str(value(issue, "action_label", "Masquer"))
        )
        if self.action == "stop_server":
            action_button.setObjectName("DangerButton")
        elif self.action not in {"dismiss", "reveal_data"}:
            action_button.setObjectName("PrimaryButton")
        action_button.setAccessibleName(
            f"{action_button.text()} : {title.text()}"
        )
        action_button.clicked.connect(
            lambda: self.action_requested.emit(self.issue_id, self.action)
        )
        actions.addWidget(action_button)
        if self.server_id and self.action in {"restart_server", "stop_server"}:
            logs = QPushButton("Journal")
            logs.setToolTip("Afficher les dernières lignes du journal")
            logs.clicked.connect(lambda: self.logs_requested.emit(self.server_id))
            actions.addWidget(logs)
        actions.addStretch()
        outer.addLayout(actions)


class EmptyState(QFrame):
    choose_requested = Signal()

    def __init__(self, kind: str = "servers", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumHeight(280)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)

        icon = QLabel()
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setPixmap(ui_pixmap("projects" if kind == "projects" else "servers", 28))
        icon.setStyleSheet(
            "font-size: 34px; color: #8C959F; background: #1C2128;"
            "border: 1px solid #30363D; border-radius: 8px; padding: 10px;"
        )
        icon.setFixedSize(58, 58)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)

        is_library = kind == "projects"
        title = QLabel("Aucun projet enregistré" if is_library else "Aucun site actif")
        title.setObjectName("SectionTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        description = QLabel(
            "Ajoutez vos sites pour les retrouver, les analyser\net les lancer sans utiliser le Terminal."
            if is_library
            else "Choisissez un projet pour le rendre disponible\nsur votre Mac, sans utiliser le Terminal."
        )
        description.setObjectName("Muted")
        description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(description)

        button = QPushButton("Ajouter un projet" if is_library else "Choisir un projet")
        button.setObjectName("PrimaryButton")
        button.clicked.connect(self.choose_requested)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)


def state_value(analysis: Any) -> str:
    state = value(analysis, "state", "error")
    return str(getattr(state, "value", state)).lower()


def normalize_search_text(text: Any) -> str:
    normalized = unicodedata.normalize("NFD", str(text or "").casefold())
    return "".join(character for character in normalized if unicodedata.category(character) != "Mn")


class LibraryAnalysisThread(QThread):
    analyzed = Signal(str, object, int)
    progress = Signal(int, int)
    completed = Signal(int, int)
    _analysis_slots = threading.BoundedSemaphore(3)

    def __init__(
        self,
        paths: list[str],
        generation: int,
        parent=None,
        *,
        cache: Any | None = None,
        max_workers: int = 3,
        timeout_seconds: float = 12.0,
    ):
        super().__init__(parent)
        self.paths = paths
        self.generation = generation
        self.cache = cache
        self.max_workers = max(1, min(int(max_workers), 3))
        self.timeout_seconds = max(0.05, float(timeout_seconds))
        self.results: dict[str, Any] = {}

    def run(self) -> None:
        from serverpilot_local.core.project_analyzer import analyze_project

        started = time.perf_counter()
        total = len(self.paths)
        completed = 0

        def analyze_one(path: str) -> Any:
            deadline = time.monotonic() + self.timeout_seconds

            def cancelled() -> bool:
                return (
                    self.isInterruptionRequested()
                    or time.monotonic() >= deadline
                )

            try:
                if self.cache is not None:
                    analysis: Any = self.cache.analyze(
                        path,
                        cancel_requested=cancelled,
                    )
                else:
                    parameters = inspect.signature(analyze_project).parameters
                    analysis = (
                        analyze_project(
                            path,
                            cancel_requested=cancelled,
                        )
                        if "cancel_requested" in parameters
                        else analyze_project(path)
                    )
            except InterruptedError:
                raise
            except Exception as exc:
                analysis = {
                    "project_path": path,
                    "framework": "Projet web",
                    "state": "error",
                    "diagnostic": (
                        "L'analyse n'a pas pu être terminée. "
                        f"Détail technique : {exc}"
                    ),
                }
            return analysis

        def timeout_result(path: str) -> dict[str, Any]:
            return {
                "project_path": path,
                "framework": "Projet web",
                "state": "error",
                "reason_code": "analysis_timeout",
                "diagnostic": (
                    "L'analyse a été interrompue car elle prenait trop de temps. "
                    "Vous pouvez la relancer uniquement pour ce projet."
                ),
                "analysis_duration_ms": round(self.timeout_seconds * 1000),
            }

        def quick_fallback(path: str) -> Any | None:
            """Analyse rapide (sans parcourir les sources) quand la complète est trop lente.

            Au démarrage, le disque externe est sollicité de partout : l'analyse
            complète peut dépasser le délai alors que package.json suffit pour
            proposer « Lancer ». On ne garde le résultat que s'il est utile.
            """
            found: queue.Queue[Any] = queue.Queue(maxsize=1)

            def execute() -> None:
                try:
                    found.put(analyze_project(path, shallow=True))
                except BaseException:
                    found.put(None)

            helper = threading.Thread(
                target=execute, name="serverpilot-analysis-fallback", daemon=True
            )
            helper.start()
            helper.join(3.0)
            try:
                analysis = found.get_nowait()
            except queue.Empty:
                return None
            if analysis is None:
                return None
            if value(analysis, "launch_profiles", ()) or state_value(analysis) == "ready":
                return analysis
            return None

        def slow_result(path: str) -> Any:
            if self.isInterruptionRequested():
                return timeout_result(path)
            return quick_fallback(path) or timeout_result(path)

        def run_one(path: str) -> tuple[str, Any]:
            outcomes: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
            # Attendre qu'un créneau se libère au lieu d'échouer aussitôt :
            # sinon les projets en file d'attente passaient tous en
            # « Analyse interrompue » sans avoir été analysés.
            if not self._analysis_slots.acquire(timeout=self.timeout_seconds):
                return path, timeout_result(path)

            def execute() -> None:
                try:
                    outcomes.put((True, analyze_one(path)))
                except BaseException as exc:
                    outcomes.put((False, exc))
                finally:
                    self._analysis_slots.release()

            task = threading.Thread(
                target=execute,
                name="serverpilot-analysis-task",
                daemon=True,
            )
            task.start()
            deadline = time.monotonic() + self.timeout_seconds
            while task.is_alive() and time.monotonic() < deadline:
                if self.isInterruptionRequested():
                    raise InterruptedError
                task.join(min(0.02, max(0.0, deadline - time.monotonic())))
            if task.is_alive():
                return path, slow_result(path)
            succeeded, outcome = outcomes.get_nowait()
            if succeeded:
                return path, outcome
            if isinstance(outcome, InterruptedError):
                if time.monotonic() >= deadline:
                    return path, slow_result(path)
                raise outcome
            return path, {
                "project_path": path,
                "framework": "Projet web",
                "state": "error",
                "diagnostic": (
                    "L'analyse n'a pas pu être terminée. "
                    f"Détail technique : {outcome}"
                ),
            }

        def publish(result: tuple[str, Any]) -> None:
            nonlocal completed
            path, analysis = result
            self.results[path] = analysis
            self.analyzed.emit(path, analysis, self.generation)
            completed += 1
            self.progress.emit(completed, total)

        if self.paths and not self.isInterruptionRequested():
            try:
                publish(run_one(self.paths[0]))
            except InterruptedError:
                pass

        remaining = self.paths[1:] if completed else []
        if remaining and not self.isInterruptionRequested():
            executor = ThreadPoolExecutor(
                max_workers=min(self.max_workers, len(remaining)),
                thread_name_prefix="serverpilot-analysis",
            )
            futures = {executor.submit(run_one, path): path for path in remaining}
            try:
                for future in as_completed(futures):
                    if self.isInterruptionRequested():
                        break
                    try:
                        publish(future.result())
                    except InterruptedError:
                        continue
            finally:
                for future in futures:
                    future.cancel()
                executor.shutdown(wait=True, cancel_futures=True)
        elapsed_ms = max(1, round((time.perf_counter() - started) * 1000))
        self.completed.emit(self.generation, elapsed_ms)


class HealthCheckThread(QThread):
    completed = Signal(str)

    def __init__(self, manager: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.manager = manager
        self.cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self.cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            reconcile = getattr(self.manager, "reconcile", None)
            if callable(reconcile):
                parameters = inspect.signature(reconcile).parameters
                if "cancel_event" in parameters:
                    reconcile(cancel_event=self.cancel_event)
                else:
                    reconcile()
        except Exception as exc:
            self.completed.emit(str(exc))
            return
        self.completed.emit("")


class RecoveryActionThread(QThread):
    completed = Signal(bool, str)

    def __init__(
        self,
        operation: Callable[..., tuple[bool, str]],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.operation = operation
        self.cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self.cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            parameters = inspect.signature(self.operation).parameters
            if parameters:
                succeeded, message = self.operation(self.cancel_event)
            else:
                succeeded, message = self.operation()
        except Exception as exc:
            self.completed.emit(False, str(exc))
            return
        self.completed.emit(bool(succeeded), str(message))


class MaintenanceThread(QThread):
    completed = Signal(object, str)

    def __init__(self, operation: Callable[[], Any], parent=None):
        super().__init__(parent)
        self.operation = operation

    def run(self) -> None:
        if self.isInterruptionRequested():
            self.completed.emit([], "")
            return
        try:
            result = self.operation()
        except Exception as exc:
            self.completed.emit([], str(exc))
            return
        self.completed.emit(result, "")


class RemoteShareActionThread(QThread):
    completed = Signal(bool, object, str)

    def __init__(
        self,
        operation: Callable[[], Any],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.operation = operation
        self.cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self.cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            parameters = inspect.signature(self.operation).parameters
            result = (
                self.operation(self.cancel_event)
                if parameters
                else self.operation()
            )
        except Exception as exc:
            self.completed.emit(False, None, str(exc))
            return
        self.completed.emit(True, result, "")


def defer(owner: QObject, callback: Callable[[], None]) -> None:
    """Exécute une action de menu juste après la fermeture du menu.

    Une action peut rafraîchir la liste (ou ouvrir une boîte de dialogue) et
    détruire la ligne qui porte le menu. Si c'est fait pendant le clic, Qt
    plante dans QMenu::mouseReleaseEvent. Avec un délai nul, le menu a fini
    son travail ; et si la ligne a disparu entre-temps, l'action est annulée.
    """
    QTimer.singleShot(0, owner, callback)


class PreviewNotifier(QObject):
    """Relaie vers l'interface la fin d'une capture faite dans un thread Python."""

    finished = Signal(str, bool)
    progress = Signal(int, int)
    batch_finished = Signal(int)


def _thumbnail_colors(seed: str) -> tuple[QColor, QColor]:
    palette = (
        ("#3B2D5C", "#C0567A"),
        ("#0F3B4A", "#2CA39A"),
        ("#1C2541", "#5BC0BE"),
        ("#4A1D1D", "#E07A3A"),
        ("#1E3D2F", "#9CCF6A"),
        ("#2D2340", "#7B6CF6"),
    )
    index = sum(seed.encode("utf-8", "ignore")) % len(palette)
    first, second = palette[index]
    return QColor(first), QColor(second)


def project_thumbnail(
    preview: str | None,
    seed: str,
    letter: str,
    size: QSize,
    device_ratio: float = 2.0,
    *,
    radius: tuple[int, int, int, int] | int = 6,
) -> QPixmap:
    """Aperçu arrondi du site, ou à défaut un dégradé avec l'initiale du projet."""
    width, height = size.width(), size.height()
    canvas = QPixmap(int(width * device_ratio), int(height * device_ratio))
    canvas.setDevicePixelRatio(device_ratio)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    corners = (radius,) * 4 if isinstance(radius, int) else radius
    clip = _rounded_path(QRectF(0, 0, width, height), corners)
    painter.setClipPath(clip)
    image = QPixmap(preview) if preview else QPixmap()
    if not image.isNull():
        scaled = image.scaled(
            int(width * device_ratio),
            int(height * device_ratio),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(device_ratio)
        painter.drawPixmap(0, 0, scaled)
    else:
        first, second = _thumbnail_colors(seed)
        gradient = QLinearGradient(0, 0, width, height)
        gradient.setColorAt(0, first)
        gradient.setColorAt(1, second)
        painter.fillRect(QRectF(0, 0, width, height), gradient)
        painter.setPen(QColor(255, 255, 255, 220))
        font = painter.font()
        font.setPixelSize(int(height * 0.42))
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            QRectF(0, 0, width, height),
            Qt.AlignmentFlag.AlignCenter,
            (letter or "?")[:1].upper(),
        )
    painter.setClipping(False)
    painter.setPen(QColor(255, 255, 255, 28))
    painter.drawPath(_rounded_path(QRectF(0.5, 0.5, width - 1, height - 1), corners))
    painter.end()
    return canvas


def _rounded_path(rect: QRectF, corners: tuple[int, ...]) -> QPainterPath:
    """Rectangle aux coins arrondis indépendamment (haut-gauche, haut-droit, bas-droit, bas-gauche)."""
    tl, tr, br, bl = corners
    path = QPainterPath()
    path.moveTo(rect.left() + tl, rect.top())
    path.lineTo(rect.right() - tr, rect.top())
    path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + tr)
    path.lineTo(rect.right(), rect.bottom() - br)
    path.quadTo(rect.right(), rect.bottom(), rect.right() - br, rect.bottom())
    path.lineTo(rect.left() + bl, rect.bottom())
    path.quadTo(rect.left(), rect.bottom(), rect.left(), rect.bottom() - bl)
    path.lineTo(rect.left(), rect.top() + tl)
    path.quadTo(rect.left(), rect.top(), rect.left() + tl, rect.top())
    path.closeSubpath()
    return path


class ProjectRow(QFrame):
    details_requested = Signal(str)
    primary_requested = Signal(str)
    remote_requested = Signal(str)
    favorite_requested = Signal(str, bool)
    rebuild_requested = Signal(str)
    configure_requested = Signal(str)
    finder_requested = Signal(str)
    remove_requested = Signal(str)
    diagnostic_requested = Signal(str)
    changes_requested = Signal(str)
    reanalyze_requested = Signal(str)
    alternate_port_requested = Signal(str)

    def __init__(
        self,
        entry: Any,
        analysis: Any | None = None,
        active: Any | None = None,
        analyzing: bool = False,
        changed: bool = False,
        parent: QWidget | None = None,
        *,
        internet_shared: bool = False,
        preview: str | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("ProjectRow")
        self.setFixedHeight(60)
        self.setMinimumWidth(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.path = str(value(entry, "projectPath", value(entry, "project_path", "")))
        self.favorite = bool(value(entry, "favorite", False))

        layout = QHBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(12, 7, 10, 7)
        layout.setSpacing(10)

        favorite = QToolButton()
        favorite.setObjectName("FavoriteButton")
        favorite.setIcon(ui_icon("star-filled" if self.favorite else "star"))
        favorite.setIconSize(QSize(19, 19))
        favorite.setToolTip("Retirer des favoris" if self.favorite else "Ajouter aux favoris")
        favorite.clicked.connect(
            lambda: self.favorite_requested.emit(self.path, not self.favorite)
        )
        layout.addWidget(favorite)

        info = QVBoxLayout()
        info.setSpacing(2)
        name = str(
            value(
                entry,
                "displayName",
                value(entry, "projectName", value(entry, "project_name", Path(self.path).name)),
            )
        )
        thumbnail = QLabel()
        thumbnail.setObjectName("ProjectThumbnail")
        thumbnail.setFixedSize(72, 45)
        ratio = 2.0
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            ratio = max(1.0, float(screen.devicePixelRatio()))
        thumbnail.setPixmap(
            project_thumbnail(preview, self.path, name or Path(self.path).name, QSize(72, 45), ratio)
        )
        thumbnail.setToolTip("Aperçu du site" if preview else "Aperçu disponible après un lancement")
        layout.addWidget(thumbnail)
        self.thumbnail_label = thumbnail
        self.has_preview = bool(preview)
        title = QLabel(name or "Projet local")
        title.setObjectName("SectionTitle")
        title.setMinimumWidth(0)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        title.setToolTip(name or "Projet local")
        info.addWidget(title)
        self.title_label = title
        self._title_text = name or "Projet local"
        self.setAccessibleName(f"Projet {name or 'local'}")
        active_url = str(value(active, "url", ""))
        alias = str(value(entry, "localAlias", ""))
        port = safe_int(value(active, "port", value(entry, "lastPort", 0)), 0)
        address = active_url or (f"{alias}.localhost:{port}" if alias and port else self.path)
        recency = format_project_recency(
            value(entry, "lastStartedAt", value(entry, "last_started_at", ""))
        )
        if recency:
            address = f"{address} · {recency}"
        path_label = QLabel(address)
        path_label.setObjectName("CardMeta")
        path_label.setMinimumWidth(0)
        path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        path_label.setToolTip(self.path)
        info.addWidget(path_label)
        self.path_label = path_label
        self._address_text = address
        layout.addLayout(info, 1)

        state, label, action, _color = self._presentation(analysis, active, analyzing)
        framework = str(value(analysis, "framework", value(entry, "projectType", "Projet web")))
        self._framework_text = framework
        if changed:
            changes = QLabel("Modifications")
            changes.setObjectName("ChangeBadge")
            changes.setToolTip("Des fichiers ont changé depuis la dernière référence")
            layout.addWidget(changes)
            self.change_badge = changes
        else:
            self.change_badge = None
        meta = QLabel(framework)
        meta.setObjectName("ProjectType")
        meta.setToolTip(framework)
        meta.setMinimumWidth(96)
        meta.setMaximumWidth(118)
        layout.addWidget(meta)
        self.framework_label = meta

        status_container = QWidget()
        status_layout = QHBoxLayout(status_container)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(7)
        status_dot = StatusDot(_color)
        status_layout.addWidget(status_dot)
        status = QLabel(label)
        status.setObjectName("ProjectStatus")
        status.setProperty("state", state)
        status.setToolTip(label)
        status_layout.addWidget(status)
        status_layout.addStretch()
        status_container.setMinimumWidth(112)
        layout.addWidget(status_container)

        primary = QPushButton(action)
        primary.setObjectName("PrimaryButton" if active is None else "OpenButton")
        primary.setEnabled(not analyzing)
        primary.setToolTip(f"{action} ce projet")
        primary.clicked.connect(lambda: self.primary_requested.emit(self.path))
        layout.addWidget(primary)

        layout.addWidget(
            self._actions_button(analysis, active, analyzing, internet_shared)
        )

    def _actions_button(
        self,
        analysis: Any,
        active: Any,
        analyzing: bool,
        internet_shared: bool,
    ) -> QToolButton:
        menu_button = QToolButton()
        menu_button.setObjectName("MoreButton")
        menu_button.setIcon(ui_icon("more"))
        menu_button.setIconSize(QSize(18, 18))
        menu_button.setToolTip("Plus d'actions")
        menu_button.setAccessibleName("Plus d'actions pour ce projet")
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(menu_button)
        remote = menu.addAction(
            "Gérer le partage"
            if internet_shared
            else "Partager sur Internet"
            if active is not None
            else "Lancer puis partager"
        )
        remote.setEnabled(bool(self.path) and not analyzing)
        remote.triggered.connect(lambda: defer(self, lambda: self.remote_requested.emit(self.path)))
        rebuild = menu.addAction("Reconstruire puis relancer")
        rebuild.setEnabled(bool(value(analysis, "build_command", None)))
        rebuild.triggered.connect(lambda: defer(self, lambda: self.rebuild_requested.emit(self.path)))
        configure = menu.addAction("Configurer le lancement")
        configure.setEnabled(Path(self.path).is_dir())
        configure.triggered.connect(lambda: defer(self, lambda: self.configure_requested.emit(self.path)))
        finder = menu.addAction("Afficher dans Finder")
        finder.setEnabled(bool(self.path))
        finder.triggered.connect(lambda: defer(self, lambda: self.finder_requested.emit(self.path)))
        diagnostic = menu.addAction("Voir le diagnostic")
        diagnostic.setEnabled(analysis is not None)
        diagnostic.triggered.connect(lambda: defer(self, lambda: self.diagnostic_requested.emit(self.path)))
        changes = menu.addAction("Vérifier les changements")
        changes.setEnabled(Path(self.path).is_dir())
        changes.triggered.connect(lambda: defer(self, lambda: self.changes_requested.emit(self.path)))
        reanalyze = menu.addAction("Relancer l'analyse")
        reanalyze.setEnabled(Path(self.path).is_dir() and not analyzing)
        reanalyze.triggered.connect(lambda: defer(self, lambda: self.reanalyze_requested.emit(self.path)))
        alternate_port = menu.addAction("Relancer sur un autre port")
        alternate_port.setEnabled(active is not None)
        alternate_port.triggered.connect(
            lambda: defer(self, lambda: self.alternate_port_requested.emit(self.path))
        )
        menu.addSeparator()
        remove = menu.addAction("Retirer de la bibliothèque")
        remove.triggered.connect(lambda: defer(self, lambda: self.remove_requested.emit(self.path)))
        menu_button.setMenu(menu)
        return menu_button

    def resizeEvent(self, event) -> None:  # noqa: N802
        compact = self.width() < 780
        self.framework_label.setVisible(not compact)
        if self.change_badge is not None:
            self.change_badge.setVisible(self.width() >= 690)
        label = (
            f"{self._framework_text} · {self._address_text}"
            if compact
            else self._address_text
        )
        available = max(150, min(460, self.width() - (320 if compact else 520)))
        self.title_label.setText(
            QFontMetrics(self.title_label.font()).elidedText(
                self._title_text,
                Qt.TextElideMode.ElideRight,
                available,
            )
        )
        self.path_label.setText(
            QFontMetrics(self.path_label.font()).elidedText(
                label,
                Qt.TextElideMode.ElideMiddle,
                available,
            )
        )
        super().resizeEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.details_requested.emit(self.path)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in {
            Qt.Key.Key_Enter,
            Qt.Key.Key_Return,
            Qt.Key.Key_Space,
        }:
            self.details_requested.emit(self.path)
            event.accept()
            return
        super().keyPressEvent(event)

    @staticmethod
    def _presentation(analysis: Any, active: Any, analyzing: bool) -> tuple[str, str, str, str]:
        if active is not None:
            healthy = str(value(active, "status", "running")).lower() == "running"
            return (
                "active" if healthy else "warning",
                "Actif" if healthy else "À relancer",
                "Ouvrir" if healthy else "Relancer",
                COLORS["success"] if healthy else COLORS["warning"],
            )
        if analyzing or analysis is None:
            return "analyzing", "Analyse…", "Analyse…", COLORS["subtle"]
        if value(analysis, "launch_profiles", ()):
            return "ready", "Prêt", "Lancer", COLORS["success"]
        state = state_value(analysis)
        mapping = {
            "ready": ("Prêt", "Lancer", COLORS["success"]),
            "build_required": ("Construction nécessaire", "Construire", COLORS["warning"]),
            "dependencies_missing": ("À préparer", "Préparer", COLORS["warning"]),
            "unknown": ("Action requise", "Diagnostic", COLORS["subtle"]),
            "error": ("Échec d'analyse", "Réessayer", COLORS["danger"]),
        }
        label, action, color = mapping.get(state, ("Action requise", "Diagnostic", COLORS["subtle"]))
        diagnostic = str(value(analysis, "diagnostic", "")).casefold()
        if value(analysis, "reason_code", "") == "volume_unavailable":
            return "missing", "Disque débranché", "Réessayer", COLORS["warning"]
        if value(analysis, "reason_code", "") == "project_access_denied":
            return "error", "Accès refusé", "Diagnostic", COLORS["danger"]
        if not value(analysis, "project_path", "") or diagnostic.startswith("dossier introuvable"):
            return "missing", "Introuvable", "Retrouver", COLORS["danger"]
        return state, label, action, color



TECH_BADGES = (
    ("next", "N", "#111111"),
    ("react", "R", "#2F7FB8"),
    ("vite", "V", "#7C5CFF"),
    ("astro", "A", "#D9480F"),
    ("vue", "V", "#2F9E6E"),
    ("svelte", "S", "#E8590C"),
    ("angular", "A", "#C3283C"),
    ("html", "H", "#E4572E"),
    ("node", "N", "#3C873A"),
    ("apache", "A", "#C3283C"),
)


def tech_badge(framework: str) -> tuple[str, str]:
    """Lettre et couleur de la pastille de technologie."""
    lowered = framework.casefold()
    for key, letter, color in TECH_BADGES:
        if key in lowered:
            return letter, color
    return (framework[:1] or "W").upper(), "#4B5563"


class ProjectCard(ProjectRow):
    """Carte de la galerie : grand aperçu, puis nom, état et action principale.

    Elle émet exactement les mêmes signaux que ProjectRow : la fenêtre les
    branche de la même façon.
    """

    def __init__(
        self,
        entry: Any,
        analysis: Any | None = None,
        active: Any | None = None,
        analyzing: bool = False,
        changed: bool = False,
        parent: QWidget | None = None,
        *,
        internet_shared: bool = False,
        preview: str | None = None,
        card_width: int = 232,
    ):
        QFrame.__init__(self, parent)
        self.setObjectName("ProjectCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.path = str(value(entry, "projectPath", value(entry, "project_path", "")))
        self.favorite = bool(value(entry, "favorite", False))
        self.has_preview = bool(preview)
        card_width = max(180, int(card_width))
        self.setFixedWidth(card_width)
        name = str(
            value(
                entry,
                "displayName",
                value(entry, "projectName", value(entry, "project_name", Path(self.path).name)),
            )
        ) or "Projet local"
        self._title_text = name
        self.setAccessibleName(f"Projet {name}")
        state, label, action, color = self._presentation(analysis, active, analyzing)
        framework = str(value(analysis, "framework", value(entry, "projectType", "Projet web")))
        self._framework_text = framework

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        thumb_height = round(card_width * 9 / 16)
        ratio = 2.0
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            ratio = max(1.0, float(screen.devicePixelRatio()))
        picture = QLabel()
        picture.setObjectName("CardPreview")
        picture.setFixedSize(card_width, thumb_height)
        picture.setPixmap(
            project_thumbnail(
                preview, self.path, name, QSize(card_width, thumb_height), ratio,
                radius=(10, 10, 0, 0),
            )
        )
        picture.setToolTip(
            "Aperçu pris au dernier lancement" if preview else "Aperçu disponible après un lancement"
        )
        self.thumbnail_label = picture
        layout.addWidget(picture)

        if active is not None:
            live = QLabel("● En ligne", picture)
            live.setObjectName("CardLiveBadge")
            live.setStyleSheet(
                "background: rgba(20,22,26,0.85); color: #6FE0A6; font-size: 11px;"
                " font-weight: 600; padding: 3px 9px; border-radius: 9px;"
            )
            live.ensurePolished()
            live.adjustSize()
            live.resize(live.sizeHint())
            live.move(8, 8)
        favorite = QToolButton(picture)
        favorite.setObjectName("CardFavorite")
        favorite.setIcon(ui_icon("star-filled" if self.favorite else "star"))
        favorite.setIconSize(QSize(16, 16))
        favorite.setToolTip("Retirer des favoris" if self.favorite else "Ajouter aux favoris")
        favorite.clicked.connect(
            lambda: self.favorite_requested.emit(self.path, not self.favorite)
        )
        favorite.setFixedSize(26, 26)
        favorite.move(card_width - 34, 8)

        body = QWidget()
        body.setObjectName("CardBody")
        body_layout = QGridLayout(body)
        body_layout.setContentsMargins(10, 9, 8, 10)
        body_layout.setHorizontalSpacing(8)
        body_layout.setVerticalSpacing(2)

        letter, badge_color = tech_badge(framework)
        badge = QLabel(letter)
        badge.setObjectName("TechBadge")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(24, 24)
        badge.setStyleSheet(f"background:{badge_color};")
        badge.setToolTip(framework)
        body_layout.addWidget(badge, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
        body_layout.setVerticalSpacing(1)

        title = QLabel()
        title.setObjectName("CardTitle")
        title.setToolTip(name)
        self.title_label = title
        body_layout.addWidget(title, 0, 1, 1, 3)

        port = safe_int(value(active, "port", value(entry, "lastPort", 0)), 0)
        recency = format_project_recency(
            value(entry, "lastStartedAt", value(entry, "last_started_at", ""))
        )
        details = [f":{port}" if port else "", recency.replace("Lancé ", "")]
        meta_text = " · ".join(part for part in details if part) or framework
        meta = QLabel()
        meta.setObjectName("CardMeta")
        meta.setToolTip(self.path)
        self.path_label = meta
        self._address_text = meta_text
        body_layout.addWidget(meta, 1, 1, 1, 3)

        status = QLabel(label)
        status.setObjectName("CardStatus")
        status.setProperty("state", state)
        status.setStyleSheet(f"color:{color};")
        status.setToolTip(label)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 8, 0, 0)
        footer.setSpacing(6)
        footer.addWidget(status, 1)

        primary = QPushButton(action)
        primary.setObjectName("PrimaryButton" if active is None else "OpenButton")
        primary.setProperty("compact", True)
        primary.setEnabled(not analyzing)
        primary.setToolTip(f"{action} ce projet")
        primary.clicked.connect(lambda: self.primary_requested.emit(self.path))
        footer.addWidget(primary)
        footer.addWidget(self._actions_button(analysis, active, analyzing, internet_shared))
        body_layout.addLayout(footer, 2, 0, 1, 4)
        body_layout.setColumnStretch(1, 1)
        self.status_label = status
        self._status_text = label
        layout.addWidget(body)
        self.change_badge = None
        self.framework_label = badge
        self._elide(card_width)

    def _elide(self, card_width: int) -> None:
        available = max(80, card_width - 24 - 10 - 8 - 14)
        self.status_label.setText(
            QFontMetrics(self.status_label.font()).elidedText(
                self._status_text, Qt.TextElideMode.ElideRight, max(60, card_width - 150)
            )
        )
        self.title_label.setText(
            QFontMetrics(self.title_label.font()).elidedText(
                self._title_text, Qt.TextElideMode.ElideRight, available
            )
        )
        self.path_label.setText(
            QFontMetrics(self.path_label.font()).elidedText(
                self._address_text, Qt.TextElideMode.ElideRight, available
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        QFrame.resizeEvent(self, event)


def format_uptime(started_at: Any, now: datetime | None = None) -> str:
    try:
        started = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    minutes = max(0, int((current - started).total_seconds()) // 60)
    if minutes < 1:
        return "à l'instant"
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h {rest:02d}" if rest else f"{hours} h"


class LiveSiteHero(QFrame):
    """Le site en ligne mis en avant en haut de la page Projets."""

    open_requested = Signal(str)
    share_requested = Signal(str)
    details_requested = Signal(str)
    stop_requested = Signal(str)

    def __init__(
        self,
        name: str,
        project_path: str,
        server: Any,
        *,
        preview: str | None = None,
        framework: str = "",
        shared: bool = False,
        others: int = 0,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("LiveHero")
        self.project_path = project_path
        self.server_id = str(value(server, "id", ""))
        url = str(value(server, "url", ""))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 14, 16, 14)
        layout.setSpacing(18)

        ratio = 2.0
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            ratio = max(1.0, float(screen.devicePixelRatio()))
        picture = QLabel()
        picture.setObjectName("HeroPreview")
        picture.setFixedSize(256, 160)
        picture.setPixmap(project_thumbnail(preview, project_path, name, QSize(256, 160), ratio))
        picture.setCursor(Qt.CursorShape.PointingHandCursor)
        picture.setToolTip("Ouvrir le site")
        picture.mousePressEvent = lambda _event: self.open_requested.emit(url)  # type: ignore[method-assign]
        layout.addWidget(picture)

        info = QVBoxLayout()
        info.setSpacing(8)
        uptime = format_uptime(value(server, "started_at", ""))
        top = QLabel(
            "● En ligne" + (f" depuis {uptime}" if uptime else "")
            + (f"  ·  {framework}" if framework else "")
            + ("  ·  Partagé sur Internet" if shared else "")
        )
        top.setObjectName("HeroState")
        info.addWidget(top)
        title = QLabel(name)
        title.setObjectName("HeroTitle")
        title.setToolTip(project_path)
        info.addWidget(title)
        address = QLabel(url)
        address.setObjectName("HeroUrl")
        address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(address)
        info.addStretch()
        actions = QHBoxLayout()
        actions.setSpacing(8)
        open_button = QPushButton("Ouvrir le site")
        open_button.setObjectName("PrimaryButton")
        open_button.clicked.connect(lambda: self.open_requested.emit(url))
        actions.addWidget(open_button)
        share = QPushButton("Gérer le partage" if shared else "Partager")
        share.clicked.connect(lambda: self.share_requested.emit(project_path))
        actions.addWidget(share)
        details = QPushButton("Logs et détails")
        details.clicked.connect(lambda: self.details_requested.emit(project_path))
        actions.addWidget(details)
        stop = QPushButton("Arrêter")
        stop.setObjectName("DangerButton")
        stop.clicked.connect(lambda: self.stop_requested.emit(self.server_id))
        actions.addWidget(stop)
        actions.addStretch()
        info.addLayout(actions)
        if others:
            more = QLabel(
                f"+ {others} autre{'s' if others != 1 else ''} site{'s' if others != 1 else ''} en ligne, "
                "visible{} dans la galerie".format("s" if others != 1 else "")
            )
            more.setObjectName("Muted")
            info.addWidget(more)
        layout.addLayout(info, 1)

def format_project_recency(raw_value: Any, now: datetime | None = None) -> str:
    """Return a compact French last-launch label for project rows."""
    if not raw_value:
        return ""
    try:
        started = datetime.fromisoformat(str(raw_value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    seconds = max(0, int((current - started).total_seconds()))
    if seconds < 60:
        return "Lancé à l'instant"
    if seconds < 3600:
        return f"Lancé il y a {seconds // 60} min"
    if seconds < 86400:
        return f"Lancé il y a {seconds // 3600} h"
    days = seconds // 86400
    if days == 1:
        return "Lancé hier"
    if days < 30:
        return f"Lancé il y a {days} j"
    return f"Lancé le {started.astimezone().strftime('%d/%m/%Y')}"


class ChangeCheckThread(QThread):
    completed = Signal(str, object, str)

    def __init__(self, project_path: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.project_path = str(project_path)

    def run(self) -> None:
        from serverpilot_local.core.change_tracker import fingerprint_project

        try:
            result = fingerprint_project(
                self.project_path,
                cancel_requested=self.isInterruptionRequested,
            )
            self.completed.emit(self.project_path, result, "")
        except InterruptedError:
            self.completed.emit(self.project_path, None, "__cancelled__")
        except Exception as exc:
            self.completed.emit(self.project_path, None, str(exc))


class UpdateCheckThread(QThread):
    completed = Signal(object)

    def __init__(
        self,
        current_version: str,
        manifest_url: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.current_version = current_version
        self.manifest_url = manifest_url

    def run(self) -> None:
        from serverpilot_local.core.updates import check_for_update

        self.completed.emit(
            check_for_update(self.current_version, self.manifest_url)
        )


class WelcomeDialog(QDialog):
    """Short first-run orientation without blocking experienced users."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Bienvenue dans ServerPilot Local")
        self.setModal(True)
        self.setMinimumWidth(540)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 24)
        layout.setSpacing(16)

        title = QLabel("Vos sites locaux, sans terminal à surveiller")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        intro = QLabel(
            "ServerPilot reconnaît votre projet, choisit la bonne commande "
            "et garde chaque serveur visible jusqu'à son arrêt."
        )
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        steps = (
            ("1. Ajoutez un dossier", "Déposez-le dans Projets ou utilisez le bouton Ajouter."),
            ("2. Vérifiez le diagnostic", "ServerPilot indique ce qui est prêt et ce qui manque."),
            ("3. Lancez puis arrêtez", "Le port, l'adresse et les actions restent accessibles dans Sites actifs."),
        )
        for heading, description in steps:
            card = QFrame()
            card.setObjectName("Card")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 12, 16, 12)
            card_layout.setSpacing(3)
            heading_label = QLabel(heading)
            heading_label.setObjectName("SectionTitle")
            card_layout.addWidget(heading_label)
            description_label = QLabel(description)
            description_label.setObjectName("Muted")
            description_label.setWordWrap(True)
            card_layout.addWidget(description_label)
            layout.addWidget(card)

        actions = QHBoxLayout()
        actions.addStretch()
        later = QPushButton("Plus tard")
        later.clicked.connect(self.reject)
        actions.addWidget(later)
        start = QPushButton("Commencer")
        start.setObjectName("PrimaryButton")
        start.clicked.connect(self.accept)
        actions.addWidget(start)
        layout.addLayout(actions)


class WorkspaceCard(QFrame):
    start_requested = Signal(str)
    stop_requested = Signal(str)
    edit_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(
        self,
        workspace: Any,
        project_names: list[str],
        active_count: int,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("Card")
        workspace_id = str(value(workspace, "id", ""))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        info = QVBoxLayout()
        info.setSpacing(4)
        title = QLabel(str(value(workspace, "name", "Espace")))
        title.setObjectName("SectionTitle")
        info.addWidget(title)
        count = len(project_names)
        summary = QLabel(
            f"{count} projet{'s' if count != 1 else ''} · {active_count} actif"
            f"{'s' if active_count != 1 else ''}"
        )
        summary.setObjectName("Muted")
        info.addWidget(summary)
        names = QLabel(" · ".join(project_names[:4]) or "Aucun projet")
        names.setObjectName("CardMeta")
        names.setWordWrap(True)
        info.addWidget(names)
        layout.addLayout(info, 1)

        stop = QPushButton("Tout arrêter")
        stop.setObjectName("DangerButton")
        stop.setEnabled(active_count > 0)
        stop.setToolTip("Arrêter uniquement les sites de cet espace")
        stop.clicked.connect(lambda: self.stop_requested.emit(workspace_id))
        layout.addWidget(stop)
        start = QPushButton("Tout lancer")
        start.setObjectName("PrimaryButton")
        start.setEnabled(count > 0)
        start.setToolTip("Lancer les projets de cet espace, un par un")
        start.clicked.connect(lambda: self.start_requested.emit(workspace_id))
        layout.addWidget(start)
        menu_button = QToolButton()
        menu_button.setObjectName("MoreButton")
        menu_button.setIcon(ui_icon("more"))
        menu_button.setIconSize(QSize(18, 18))
        menu_button.setToolTip("Plus d'actions")
        menu_button.setAccessibleName("Plus d'actions pour cet espace")
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(menu_button)
        edit = menu.addAction("Modifier l'espace")
        edit.triggered.connect(lambda: defer(self, lambda: self.edit_requested.emit(workspace_id)))
        remove = menu.addAction("Supprimer l'espace")
        remove.triggered.connect(lambda: defer(self, lambda: self.delete_requested.emit(workspace_id)))
        menu_button.setMenu(menu)
        layout.addWidget(menu_button)


class MobilePreviewDialog(QDialog):
    stop_requested = Signal(str)
    copy_requested = Signal(str)

    def __init__(self, exposure: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.exposure = exposure
        self.setWindowTitle("Aperçu sur téléphone")
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        title = QLabel("Aperçu sur téléphone actif")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        warning = QLabel(
            "Visible temporairement par les appareils connectés au même réseau Wi-Fi."
        )
        warning.setObjectName("Muted")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        url = str(value(exposure, "url", ""))
        qr_label = QLabel()
        qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            import qrcode

            image = qrcode.make(url)
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            pixmap = QPixmap()
            if not pixmap.loadFromData(buffer.getvalue(), "PNG"):
                raise ValueError("Image QR invalide")
            qr_label.setPixmap(
                pixmap.scaled(
                    220,
                    220,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:
            qr_label.setText("QR indisponible · utilisez l'adresse ci-dessous")
            qr_label.setObjectName("Muted")
        layout.addWidget(qr_label)
        address = QLabel(url)
        address.setObjectName("AddressLabel")
        address.setAlignment(Qt.AlignmentFlag.AlignCenter)
        address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(address)
        actions = QHBoxLayout()
        copy = QPushButton("Copier l'adresse")
        copy.setToolTip("Copier l'adresse à ouvrir sur le téléphone")
        copy.clicked.connect(lambda: self.copy_requested.emit(url))
        actions.addWidget(copy)
        actions.addStretch()
        stop = QPushButton("Arrêter le partage")
        stop.setObjectName("DangerButton")
        stop.setToolTip("Rendre cette adresse inaccessible sur le réseau local")
        stop.clicked.connect(
            lambda: self.stop_requested.emit(str(value(exposure, "server_id", "")))
        )
        stop.clicked.connect(self.accept)
        actions.addWidget(stop)
        close = QPushButton("Fermer")
        close.setObjectName("PrimaryButton")
        close.setToolTip("Fermer cette fenêtre sans arrêter le partage")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        layout.addLayout(actions)


class RemoteShareDialog(QDialog):
    """Create and manage one temporary Internet share."""

    state_changed = Signal(str)

    def __init__(
        self,
        manager: Any,
        server: Any,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.manager = manager
        self.server = server
        self.server_id = str(value(server, "id", ""))
        self.access_code = ""
        self.worker: RemoteShareActionThread | None = None
        self._close_after_operation = False
        self._share_was_active = self._share_snapshot() is not None
        self.setWindowTitle("Partage Internet")
        self.setMinimumSize(560, 520)
        self.resize(680, 760)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("ContentPage")
        self.root = QVBoxLayout(content)
        self.root.setContentsMargins(26, 24, 26, 24)
        self.root.setSpacing(12)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        self.content_scroll = scroll
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self._refresh_stats)
        self.refresh_timer.start(1000)
        self._render()

    def _share_snapshot(self) -> Any | None:
        try:
            return self.manager.share_for(self.server_id)
        except Exception:
            return None

    def _clear(self) -> None:
        self._clear_layout(self.root)

    def _clear_layout(self, layout: QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            child = item.layout()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
            elif child is not None:
                self._clear_layout(child)
                child.deleteLater()

    def _render(self) -> None:
        self._clear()
        snapshot = self._share_snapshot()
        if snapshot is None:
            self._render_setup()
        else:
            self._render_active(snapshot)

    def _render_setup(self) -> None:
        project_name = str(value(self.server, "project_name", "ce site"))
        title = QLabel(f"Partager « {project_name} » sur Internet")
        title.setObjectName("PageTitle")
        title.setWordWrap(True)
        self.root.addWidget(title)
        explanation = QLabel(
            "ServerPilot va créer un lien HTTPS temporaire que vous pourrez "
            "envoyer à une autre personne."
        )
        explanation.setWordWrap(True)
        self.root.addWidget(explanation)
        self._add_duration_picker("Durée du partage", default_seconds=60 * 60)
        self.protect_access = QCheckBox("Protéger avec un code d'accès")
        self.protect_access.setChecked(True)
        self.protect_access.setAccessibleName(
            "Demander un code pour ouvrir le site partagé"
        )
        self.protect_access.toggled.connect(self._protection_changed)
        self.root.addWidget(self.protect_access)
        self.protection_hint = QLabel()
        self.protection_hint.setWordWrap(True)
        self.root.addWidget(self.protection_hint)
        self._protection_changed(True)
        warning = QLabel(
            "Votre Mac et le site doivent rester allumés. Ce partage est prévu "
            "pour un aperçu temporaire, pas pour des données sensibles."
        )
        warning.setObjectName("Muted")
        warning.setWordWrap(True)
        self.root.addWidget(warning)
        self.root.addStretch()
        actions = QHBoxLayout()
        cancel = QPushButton("Annuler")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        actions.addStretch()
        self.create_share_button = QPushButton("Créer le lien protégé")
        self.create_share_button.setObjectName("PrimaryButton")
        self.create_share_button.clicked.connect(self._start_share)
        actions.addWidget(self.create_share_button)
        self.root.addLayout(actions)

    def _protection_changed(self, protected: bool) -> None:
        if not hasattr(self, "protection_hint"):
            return
        if protected:
            self.protection_hint.setText(
                "Recommandé : le lien et un code temporaire seront nécessaires."
            )
            self.protection_hint.setObjectName("Hint")
            button_text = "Créer le lien protégé"
        else:
            self.protection_hint.setText(
                "Sans code, toute personne qui reçoit le lien pourra ouvrir le site "
                "jusqu'à son expiration. N'utilisez pas ce mode pour un projet sensible."
            )
            self.protection_hint.setObjectName("ShareWarning")
            button_text = "Créer le lien sans code"
        if hasattr(self, "create_share_button"):
            self.create_share_button.setText(button_text)
        self.protection_hint.style().unpolish(self.protection_hint)
        self.protection_hint.style().polish(self.protection_hint)

    def _render_active(self, snapshot: Any) -> None:
        title = QLabel("Partage Internet actif")
        title.setObjectName("PageTitle")
        self.root.addWidget(title)
        requires_code = bool(value(snapshot, "requires_access_code", True))
        access_badge = QLabel(
            "Protégé par un code · HTTPS temporaire"
            if requires_code
            else "Sans code · Toute personne ayant le lien peut entrer"
        )
        access_badge.setObjectName("SuccessBadge" if requires_code else "ShareWarning")
        self.root.addWidget(access_badge, 0, Qt.AlignmentFlag.AlignLeft)
        public_url = str(value(snapshot, "public_url", ""))
        qr_label = QLabel()
        qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_label.setAccessibleName(
            "Code QR contenant uniquement le lien du partage Internet"
        )
        try:
            import qrcode

            image = qrcode.make(public_url)
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            pixmap = QPixmap()
            if not pixmap.loadFromData(buffer.getvalue(), "PNG"):
                raise ValueError("Image QR invalide")
            qr_label.setPixmap(
                pixmap.scaled(
                    128,
                    128,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:
            qr_label.setText("QR indisponible")
            qr_label.setObjectName("Muted")
        self.root.addWidget(qr_label)
        self._add_copy_field("Lien à envoyer", public_url)
        if requires_code:
            code_text = (
                self._formatted_code(self.access_code)
                if self.access_code
                else "Code masqué"
            )
            self._add_copy_field(
                "Code d'accès",
                code_text,
                copy_value=self.access_code,
            )
        if requires_code and not self.access_code:
            hidden = QLabel(
                "Pour des raisons de sécurité, le code n'est pas conservé. "
                "Créez un nouveau code pour l'afficher."
            )
            hidden.setObjectName("Muted")
            hidden.setWordWrap(True)
            self.root.addWidget(hidden)
        self.expiration_label = QLabel()
        self.expiration_label.setObjectName("ShareCountdown")
        self.expiration_label.setWordWrap(True)
        self.stats_label = QLabel()
        self.stats_label.setObjectName("Muted")
        self.stats_label.setWordWrap(True)

        dashboard = QFrame()
        dashboard.setObjectName("ShareDashboard")
        dashboard_layout = QVBoxLayout(dashboard)
        dashboard_layout.setContentsMargins(14, 14, 14, 14)
        dashboard_layout.setSpacing(10)
        dashboard_layout.addWidget(self.expiration_label)
        dashboard_layout.addWidget(self.stats_label)

        quick_row = QHBoxLayout()
        quick_label = QLabel("Prolonger")
        quick_label.setObjectName("Hint")
        quick_row.addWidget(quick_label)
        self.quick_extension_buttons: list[QPushButton] = []
        for label, seconds in (
            ("+30 min", 30 * 60),
            ("+1 h", 60 * 60),
            ("+2 h", 2 * 60 * 60),
        ):
            button = QPushButton(label)
            button.setObjectName("CompactButton")
            button.setAccessibleName(f"Prolonger le partage de {label[1:]}")
            button.clicked.connect(
                lambda _checked=False, amount=seconds: self._extend_share_duration(
                    amount
                )
            )
            quick_row.addWidget(button)
            self.quick_extension_buttons.append(button)
        quick_row.addStretch()
        dashboard_layout.addLayout(quick_row)

        metrics = QGridLayout()
        metrics.setHorizontalSpacing(8)
        self.visitors_value = self._add_share_metric(metrics, 0, "0", "Sessions")
        self.active_value = self._add_share_metric(metrics, 1, "0", "Actives")
        self.requests_value = self._add_share_metric(metrics, 2, "0", "Requêtes")
        dashboard_layout.addLayout(metrics)
        self.root.addWidget(dashboard)

        activity_panel = QFrame()
        activity_panel.setObjectName("InlinePanel")
        activity_layout = QVBoxLayout(activity_panel)
        activity_layout.setContentsMargins(14, 12, 14, 12)
        activity_layout.setSpacing(8)
        activity_title = QLabel("Activité récente")
        activity_title.setObjectName("SectionTitle")
        activity_layout.addWidget(activity_title)
        activity_hint = QLabel(
            "Estimations anonymes conservées uniquement pendant ce partage."
        )
        activity_hint.setObjectName("Muted")
        activity_hint.setWordWrap(True)
        activity_layout.addWidget(activity_hint)
        self.sessions_layout = QVBoxLayout()
        self.sessions_layout.setSpacing(6)
        activity_layout.addLayout(self.sessions_layout)
        self._sessions_signature: tuple[Any, ...] | None = None
        self.root.addWidget(activity_panel)
        self._update_snapshot_labels(snapshot)
        duration_panel = QFrame()
        duration_panel.setObjectName("InlinePanel")
        duration_layout = QVBoxLayout(duration_panel)
        duration_layout.setContentsMargins(14, 12, 14, 12)
        duration_layout.setSpacing(8)
        duration_title = QLabel("Modifier l'expiration")
        duration_title.setObjectName("SectionTitle")
        duration_layout.addWidget(duration_title)
        self.duration_host = duration_layout
        self._add_duration_picker(
            "Nouvelle durée à partir de maintenant",
            default_seconds=self._remaining_duration_seconds(snapshot),
            target_layout=duration_layout,
        )
        apply_duration = QPushButton("Mettre à jour la durée")
        apply_duration.clicked.connect(self._update_share_duration)
        duration_layout.addWidget(apply_duration, 0, Qt.AlignmentFlag.AlignLeft)
        self.root.addWidget(duration_panel)
        self.root.addStretch()
        first_row = QHBoxLayout()
        share = QPushButton(
            "Copier le lien et le code" if self.access_code else "Copier le lien"
        )
        share.setAccessibleName(share.text())
        share.clicked.connect(lambda: self._copy_share(public_url))
        first_row.addWidget(share)
        rotate = QPushButton("Nouveau code" if requires_code else "Activer un code")
        rotate.clicked.connect(self._rotate_code)
        first_row.addWidget(rotate)
        first_row.addStretch()
        self.root.addLayout(first_row)
        second_row = QHBoxLayout()
        stop = QPushButton("Fermer l'accès")
        stop.setObjectName("DangerButton")
        stop.clicked.connect(self._stop_share)
        second_row.addWidget(stop)
        second_row.addStretch()
        close = QPushButton("Fermer")
        close.setObjectName("PrimaryButton")
        close.clicked.connect(self.accept)
        second_row.addWidget(close)
        self.root.addLayout(second_row)

    def _add_share_metric(
        self,
        layout: QGridLayout,
        column: int,
        metric: str,
        caption: str,
    ) -> QLabel:
        card = QFrame()
        card.setObjectName("ShareMetricCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 8, 10, 8)
        card_layout.setSpacing(1)
        number = QLabel(metric)
        number.setObjectName("ShareMetricValue")
        label = QLabel(caption)
        label.setObjectName("Muted")
        card_layout.addWidget(number)
        card_layout.addWidget(label)
        layout.addWidget(card, 0, column)
        return number

    def _populate_share_sessions(self, snapshot: Any) -> None:
        if not hasattr(self, "sessions_layout"):
            return
        sessions = tuple(value(snapshot, "sessions", ()) or ())
        signature = tuple(
            (
                value(session, "session_id", ""),
                bool(value(session, "active", False)),
                safe_int(value(session, "request_count", 0), 0),
                value(session, "device", ""),
                value(session, "browser", ""),
                value(session, "operating_system", ""),
                value(session, "country", None),
                value(session, "first_seen", None),
                value(session, "last_seen", None),
            )
            for session in sessions[:8]
        )
        if signature == self._sessions_signature:
            return
        self._sessions_signature = signature
        while self.sessions_layout.count():
            item = self.sessions_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        if not sessions:
            empty = QLabel(
                "Aucune visite pour le moment. Les sessions apparaîtront ici."
            )
            empty.setObjectName("ShareEmptyState")
            empty.setWordWrap(True)
            self.sessions_layout.addWidget(empty)
            return
        for session in sessions[:8]:
            row = QFrame()
            row.setObjectName("ShareSessionRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(10, 8, 10, 8)
            row_layout.setSpacing(10)
            identity = QVBoxLayout()
            identity.setSpacing(2)
            name = QLabel(str(value(session, "session_id", "Session")))
            name.setObjectName("SettingsRowTitle")
            identity.addWidget(name)
            details = " · ".join(
                part
                for part in (
                    str(value(session, "device", "")),
                    str(value(session, "browser", "")),
                    str(value(session, "operating_system", "")),
                    str(value(session, "country", "") or ""),
                )
                if part
            )
            profile = QLabel(details or "Profil non disponible")
            profile.setObjectName("Muted")
            identity.addWidget(profile)
            first_seen = parse_datetime(value(session, "first_seen", None))
            last_seen = parse_datetime(value(session, "last_seen", None))
            if first_seen is not None and last_seen is not None:
                timing = QLabel(
                    "Première activité à "
                    f"{first_seen.astimezone().strftime('%H:%M:%S')} · "
                    "dernière à "
                    f"{last_seen.astimezone().strftime('%H:%M:%S')}"
                )
                timing.setObjectName("Muted")
                identity.addWidget(timing)
            row_layout.addLayout(identity, 1)
            requests = safe_int(value(session, "request_count", 0), 0)
            request_label = QLabel(
                f"{requests} requête{'s' if requests != 1 else ''}"
            )
            request_label.setObjectName("Muted")
            row_layout.addWidget(request_label)
            active = bool(value(session, "active", False))
            state = QLabel("Active" if active else "Partie")
            state.setObjectName("ShareSessionState")
            state.setProperty("active", active)
            row_layout.addWidget(state)
            self.sessions_layout.addWidget(row)

    def _add_copy_field(
        self,
        label: str,
        display_value: str,
        *,
        copy_value: str | None = None,
    ) -> None:
        caption = QLabel(label)
        caption.setObjectName("Hint")
        self.root.addWidget(caption)
        row = QHBoxLayout()
        content = QLabel(display_value)
        content.setObjectName("AddressLabel")
        content.setWordWrap(True)
        content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(content, 1)
        copy = QPushButton("Copier")
        selected = display_value if copy_value is None else copy_value
        copy.setEnabled(bool(selected))
        copy.setAccessibleName(f"Copier {label.lower()}")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(selected))
        row.addWidget(copy)
        self.root.addLayout(row)

    def _add_duration_picker(
        self,
        label_text: str,
        *,
        default_seconds: int | None,
        target_layout: QVBoxLayout | None = None,
    ) -> None:
        layout = target_layout or self.root
        duration_label = QLabel(label_text)
        duration_label.setObjectName("Hint")
        layout.addWidget(duration_label)
        row = QHBoxLayout()
        self.duration = QComboBox()
        for label, seconds in SHARE_DURATION_PRESETS:
            self.duration.addItem(label, seconds)
        self.duration.addItem("Durée personnalisée…", "custom")
        self.duration.addItem("Jusqu'à l'arrêt du site", None)
        self.duration.setAccessibleName("Durée du partage Internet")
        duration_label.setBuddy(self.duration)
        row.addWidget(self.duration, 1)
        self.custom_duration = QSpinBox()
        self.custom_duration.setRange(5, 10080)
        self.custom_duration.setValue(90)
        self.custom_duration.setAccessibleName("Nombre d'unités de durée")
        row.addWidget(self.custom_duration)
        self.custom_unit = QComboBox()
        self.custom_unit.addItem("minutes", 60)
        self.custom_unit.addItem("heures", 60 * 60)
        self.custom_unit.addItem("jours", 24 * 60 * 60)
        self.custom_unit.setAccessibleName("Unité de durée")
        row.addWidget(self.custom_unit)
        default_index = self._duration_default_index(default_seconds)
        self.duration.setCurrentIndex(default_index)
        layout.addLayout(row)
        self.duration_preview = QLabel()
        self.duration_preview.setObjectName("DurationPreview")
        self.duration_preview.setWordWrap(True)
        layout.addWidget(self.duration_preview)
        self.duration.currentIndexChanged.connect(self._duration_selection_changed)
        self.custom_duration.valueChanged.connect(self._update_duration_preview)
        self.custom_unit.currentIndexChanged.connect(self._custom_unit_changed)
        self._duration_selection_changed()

    def _duration_default_index(self, default_seconds: int | None) -> int:
        if default_seconds is None:
            return next(
                index
                for index in range(self.duration.count())
                if self.duration.itemData(index) is None
            )
        seconds = max(0, int(default_seconds))
        closest_index = min(
            range(len(SHARE_DURATION_PRESETS)),
            key=lambda index: abs(int(self.duration.itemData(index)) - seconds),
        )
        if abs(int(self.duration.itemData(closest_index)) - seconds) <= 60:
            return closest_index

        custom_index = self.duration.findData("custom")
        for unit_index in (2, 1, 0):
            multiplier = int(self.custom_unit.itemData(unit_index))
            if seconds >= multiplier and seconds % multiplier == 0:
                self.custom_unit.setCurrentIndex(unit_index)
                self.custom_duration.setRange(
                    max(1, (5 * 60 + multiplier - 1) // multiplier),
                    MAX_CUSTOM_SHARE_SECONDS // multiplier,
                )
                self.custom_duration.setValue(seconds // multiplier)
                return custom_index
        self.custom_unit.setCurrentIndex(0)
        self.custom_duration.setRange(5, MAX_CUSTOM_SHARE_SECONDS // 60)
        self.custom_duration.setValue(max(5, (seconds + 59) // 60))
        return custom_index

    @staticmethod
    def _remaining_duration_seconds(snapshot: Any) -> int | None:
        expires = parse_datetime(value(snapshot, "expires_at", None))
        if expires is None:
            return None
        return max(0, int((expires - datetime.now(timezone.utc)).total_seconds()))

    def _custom_unit_changed(self) -> None:
        multiplier = int(self.custom_unit.currentData())
        minimum = max(1, (5 * 60 + multiplier - 1) // multiplier)
        maximum = MAX_CUSTOM_SHARE_SECONDS // multiplier
        self.custom_duration.setRange(minimum, maximum)
        if multiplier == 60 and self.custom_duration.value() < 5:
            self.custom_duration.setValue(5)
        self._update_duration_preview()

    def _duration_selection_changed(self) -> None:
        custom = self.duration.currentData() == "custom"
        self.custom_duration.setVisible(custom)
        self.custom_unit.setVisible(custom)
        self._update_duration_preview()

    def _selected_duration_seconds(self) -> int | None:
        selected = self.duration.currentData()
        if selected == "custom":
            return custom_share_duration_seconds(
                self.custom_duration.value(),
                int(self.custom_unit.currentData()),
            )
        return int(selected) if selected is not None else None

    def _update_duration_preview(self) -> None:
        try:
            duration = self._selected_duration_seconds()
        except ValueError as exc:
            self.duration_preview.setText(str(exc))
            self.duration_preview.setProperty("invalid", True)
        else:
            self.duration_preview.setProperty("invalid", False)
            if duration is None:
                text = "Le lien restera actif jusqu'à l'arrêt du site ou de l'application."
            else:
                deadline = datetime.now().astimezone() + timedelta(seconds=duration)
                text = (
                    f"Fin prévue le {deadline.strftime('%d/%m/%Y à %H:%M')} "
                    f"({format_share_remaining(duration)})."
                )
            self.duration_preview.setText(text)
        self.duration_preview.style().unpolish(self.duration_preview)
        self.duration_preview.style().polish(self.duration_preview)

    def _start_operation(
        self,
        operation: Callable[..., Any],
        message: str,
        *,
        cancellable: bool = False,
    ) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        self.refresh_timer.stop()
        self.setWindowTitle(message)
        worker = RemoteShareActionThread(operation, self)
        self.worker = worker
        worker.completed.connect(self._operation_completed)
        worker.finished.connect(
            lambda current=worker: self._remote_worker_finished(current)
        )
        worker.finished.connect(worker.deleteLater)
        self._render_busy(message, cancellable=cancellable)
        worker.start()

    def _render_busy(self, message: str, *, cancellable: bool) -> None:
        self._clear()
        title = QLabel(message)
        title.setObjectName("PageTitle")
        title.setWordWrap(True)
        title.setAccessibleName(message)
        self.root.addWidget(title)
        explanation = QLabel(
            "ServerPilot prépare le portail temporaire et attend le lien HTTPS. "
            "Cette étape peut prendre une vingtaine de secondes."
        )
        explanation.setObjectName("Muted")
        explanation.setWordWrap(True)
        self.root.addWidget(explanation)
        progress = QProgressBar()
        progress.setRange(0, 0)
        progress.setTextVisible(False)
        progress.setAccessibleName(message)
        self.root.addWidget(progress)
        self.root.addStretch()
        if cancellable:
            cancel = QPushButton("Annuler")
            cancel.clicked.connect(self._cancel_operation)
            self.root.addWidget(cancel, 0, Qt.AlignmentFlag.AlignRight)

    def _cancel_operation(self) -> None:
        if self.worker is None or not self.worker.isRunning():
            return
        self.worker.request_cancel()
        self.setWindowTitle("Annulation du partage…")

    def _start_share(self) -> None:
        try:
            duration = self._selected_duration_seconds()
        except ValueError as exc:
            QMessageBox.warning(self, "Durée invalide", str(exc))
            return
        require_code = self.protect_access.isChecked()
        self._start_operation(
            lambda cancel_event: self.manager.start(
                self.server,
                duration_seconds=duration,
                require_access_code=require_code,
                cancel_requested=cancel_event.is_set,
            ),
            "Création du lien Internet…",
            cancellable=True,
        )

    def _update_share_duration(self) -> None:
        try:
            duration = self._selected_duration_seconds()
        except ValueError as exc:
            QMessageBox.warning(self, "Durée invalide", str(exc))
            return
        self._start_operation(
            lambda: self.manager.update_duration(self.server_id, duration),
            "Mise à jour de l'expiration…",
        )

    def _extend_share_duration(self, additional_seconds: int) -> None:
        self._start_operation(
            lambda: self.manager.extend_duration(
                self.server_id,
                additional_seconds,
            ),
            "Prolongation du partage…",
        )

    def _rotate_code(self) -> None:
        snapshot = self._share_snapshot()
        requires_code = bool(value(snapshot, "requires_access_code", True))
        answer = QMessageBox.question(
            self,
            "Créer un nouveau code ?" if requires_code else "Activer un code ?",
            (
                "L'ancien code et toutes les sessions déjà ouvertes seront invalidés."
                if requires_code
                else "Le lien restera identique, mais un code sera immédiatement "
                "demandé à tous les visiteurs."
            ),
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_operation(
            lambda: self.manager.rotate_code(self.server_id),
            "Création d'un nouveau code…",
        )

    def _stop_share(self) -> None:
        answer = QMessageBox.question(
            self,
            "Fermer l'accès Internet ?",
            "Le lien et toutes les sessions ouvertes seront immédiatement invalidés.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_operation(
            lambda: self.manager.stop(self.server_id),
            "Fermeture de l'accès…",
        )

    def _operation_completed(self, succeeded: bool, result: Any, error: str) -> None:
        self.setWindowTitle("Partage Internet")
        if self._close_after_operation:
            self._emit_state_change()
            return
        if not succeeded:
            QMessageBox.warning(
                self,
                "Partage impossible",
                error
                or "Le lien n'a pas pu être créé. Vérifiez votre connexion puis réessayez.",
            )
            self._render()
            return
        code = str(value(result, "access_code", ""))
        snapshot = self._share_snapshot()
        if code:
            self.access_code = code
        elif snapshot is None or not bool(
            value(snapshot, "requires_access_code", True)
        ):
            self.access_code = ""
        self._render()
        self._emit_state_change()

    def _remote_worker_finished(self, worker: RemoteShareActionThread) -> None:
        if self.worker is worker:
            self.worker = None
        if self._close_after_operation:
            self._close_after_operation = False
            self.reject()
        elif not self.refresh_timer.isActive():
            self.refresh_timer.start(1000)

    def _copy_share(self, public_url: str) -> None:
        code = self._formatted_code(self.access_code) if self.access_code else ""
        text = public_url
        if code:
            text += f"\nCode d'accès : {code}"
        QGuiApplication.clipboard().setText(text)
        copied = (
            "Le lien et le code ont été copiés."
            if code
            else "Le lien a été copié. Aucun code ne sera demandé."
        )
        QMessageBox.information(
            self,
            "Informations copiées",
            f"{copied} Transmettez ces informations uniquement aux personnes autorisées.",
        )

    def _refresh_stats(self) -> None:
        snapshot = self._share_snapshot()
        if snapshot is None:
            if hasattr(self, "stats_label"):
                self.access_code = ""
                self._render()
            self._emit_state_change()
            return
        self._update_snapshot_labels(snapshot)
        self._emit_state_change()

    def _emit_state_change(self) -> None:
        active = self._share_snapshot() is not None
        if active == self._share_was_active:
            return
        self._share_was_active = active
        self.state_changed.emit(self.server_id)

    def _update_snapshot_labels(self, snapshot: Any) -> None:
        if not hasattr(self, "stats_label"):
            return
        expires = parse_datetime(value(snapshot, "expires_at", None))
        can_extend = False
        if expires is None:
            expiry = "Actif jusqu'à l'arrêt du site"
        else:
            remaining = max(
                0,
                int((expires - datetime.now(timezone.utc)).total_seconds()),
            )
            expiry = (
                f"Expire dans {format_share_remaining(remaining)} · "
                f"le {expires.astimezone().strftime('%d/%m à %H:%M')}"
            )
            can_extend = remaining > 0
        visitors = safe_int(value(snapshot, "visitor_count", 0), 0)
        active_sessions = safe_int(value(snapshot, "active_session_count", 0), 0)
        requests = safe_int(value(snapshot, "request_count", 0), 0)
        last = parse_datetime(value(snapshot, "last_connection", None))
        last_text = (
            f"dernière activité à {last.astimezone().strftime('%H:%M')}"
            if last is not None
            else "aucune ouverture"
        )
        self.expiration_label.setText(expiry)
        requires_code = bool(value(snapshot, "requires_access_code", True))
        access_text = "avec le code" if requires_code else "depuis le lien"
        self.stats_label.setText(
            f"{visitors} session{'s' if visitors != 1 else ''} estimée"
            f"{'s' if visitors != 1 else ''} {access_text} · {last_text}"
        )
        if hasattr(self, "visitors_value"):
            self.visitors_value.setText(str(visitors))
            self.active_value.setText(str(active_sessions))
            self.requests_value.setText(str(requests))
        for button in getattr(self, "quick_extension_buttons", ()):
            button.setEnabled(can_extend)
        self._populate_share_sessions(snapshot)

    @staticmethod
    def _formatted_code(code: str) -> str:
        compact = str(code).replace(" ", "")
        midpoint = len(compact) // 2
        return f"{compact[:midpoint]} {compact[midpoint:]}".strip()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.worker is not None and self.worker.isRunning():
            self._close_after_operation = True
            self.worker.request_cancel()
            self.setWindowTitle("Annulation du partage…")
            event.ignore()
            return
        super().closeEvent(event)


class PreparationThread(QThread):
    output_received = Signal(str)
    stage_changed = Signal(str)
    completed = Signal(object)

    def __init__(self, analysis: Any, install_dependencies: bool, parent=None):
        super().__init__(parent)
        from serverpilot_local.core.build_runner import BuildRunner

        self.analysis = analysis
        self.install_dependencies = install_dependencies
        self.runner = BuildRunner()
        self._cancel_requested = threading.Event()
        self._output_buffer: list[str] = []

    def _emit_output(self, line: str) -> None:
        self._output_buffer.append(line)
        if len(self._output_buffer) >= 20:
            self.output_received.emit("\n".join(self._output_buffer))
            self._output_buffer.clear()

    def _flush_output(self) -> None:
        if self._output_buffer:
            self.output_received.emit("\n".join(self._output_buffer))
            self._output_buffer.clear()

    def _finish_cancelled(self) -> None:
        self._flush_output()
        self.completed.emit({"ok": False, "cancelled": True})

    def run(self) -> None:
        from serverpilot_local.core.project_analyzer import analyze_project

        operation = "installation" if self.install_dependencies else "construction"
        try:
            if self.install_dependencies:
                self.stage_changed.emit("Installation des dépendances")
                install = self.runner.run(
                    value(self.analysis, "install_command"),
                    value(self.analysis, "project_path"),
                    self._emit_output,
                )
                self._flush_output()
                if not install.succeeded:
                    self.completed.emit(
                        {
                            "ok": False,
                            "cancelled": install.cancelled,
                            "result": install,
                            "operation": "installation",
                        }
                    )
                    return
                if self._cancel_requested.is_set():
                    self._finish_cancelled()
                    return
                refreshed = analyze_project(
                    value(self.analysis, "project_path"),
                    force_build=bool(value(self.analysis, "force_build", False)),
                )
                self.analysis = refreshed
                if state_value(refreshed) == "ready":
                    self.completed.emit(
                        {
                            "ok": True,
                            "cancelled": False,
                            "result": install,
                            "analysis": refreshed,
                            "operation": "installation",
                        }
                    )
                    return

            if self._cancel_requested.is_set():
                self._finish_cancelled()
                return
            self.stage_changed.emit("Construction du site")
            operation = "construction"
            build = self.runner.run(
                value(self.analysis, "build_command"),
                value(self.analysis, "project_path"),
                self._emit_output,
            )
            self._flush_output()
            if not build.succeeded:
                self.completed.emit(
                    {
                        "ok": False,
                        "cancelled": build.cancelled,
                        "result": build,
                        "operation": "construction",
                    }
                )
                return

            self.stage_changed.emit("Vérification de la sortie")
            refreshed = analyze_project(value(self.analysis, "project_path"))
            ready = state_value(refreshed) == "ready" and value(
                refreshed, "serve_path", None
            ) is not None
            self.completed.emit(
                {
                    "ok": ready,
                    "cancelled": False,
                    "result": build,
                    "analysis": refreshed,
                    "operation": "construction",
                    "reason": "" if ready else value(refreshed, "diagnostic", "Sortie introuvable."),
                }
            )
        except Exception as exc:
            self.completed.emit(
                {
                    "ok": False,
                    "cancelled": False,
                    "error": str(exc),
                    "operation": operation,
                }
            )

    def cancel(self) -> None:
        self._cancel_requested.set()
        self.runner.cancel()


class BuildDialog(QDialog):
    """Small, factual project preparation flow with real steps and elapsed time."""

    build_finished = Signal(object)

    def __init__(self, analysis: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.analysis = analysis
        self.prepared_analysis: Any | None = None
        self.worker: PreparationThread | None = None
        self.started_at = 0.0
        self._terminal = False
        self.setWindowTitle("Préparer le projet")
        self.setModal(True)
        self.setMinimumWidth(620)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        title = QLabel(
            str(
                value(analysis, "display_project_path", None)
                or value(analysis, "project_path", "Projet")
            )
        )
        title.setObjectName("SectionTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        framework = str(value(analysis, "framework", "Projet web"))
        manager = str(value(analysis, "package_manager", "") or "outil non détecté")
        meta = QLabel(f"{framework} · {manager}")
        meta.setObjectName("Muted")
        layout.addWidget(meta)

        self.stage = QLabel(str(value(analysis, "diagnostic", "Construction nécessaire")))
        self.stage.setWordWrap(True)
        layout.addWidget(self.stage)

        self.elapsed = QLabel("Prêt à commencer")
        self.elapsed.setObjectName("Muted")
        layout.addWidget(self.elapsed)

        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.document().setMaximumBlockCount(1200)
        self.details.setMinimumHeight(210)
        self.details.hide()
        commands = [
            value(analysis, "install_command", None),
            value(analysis, "build_command", None),
        ]
        preview = [" ".join(command) for command in commands if command]
        self.details.setPlainText(
            "Actions prévues par ServerPilot :\n"
            + "\n".join(preview)
            + "\n\nLe script de construction défini par ce projet sera exécuté."
        )
        layout.addWidget(self.details)

        actions = QHBoxLayout()
        self.details_button = QPushButton("Afficher les détails")
        self.details_button.clicked.connect(self._toggle_details)
        actions.addWidget(self.details_button)
        actions.addStretch()
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.clicked.connect(self._cancel)
        actions.addWidget(self.cancel_button)
        self.primary = QPushButton(
            "Installer, construire et démarrer"
            if state_value(analysis) == "dependencies_missing"
            else "Construire et démarrer"
        )
        self.primary.setObjectName("PrimaryButton")
        self.primary.clicked.connect(self._start)
        actions.addWidget(self.primary)
        layout.addLayout(actions)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update_elapsed)

    def _toggle_details(self) -> None:
        visible = not self.details.isVisible()
        self.details.setVisible(visible)
        self.details_button.setText("Masquer les détails" if visible else "Afficher les détails")
        self.adjustSize()

    def _start(self) -> None:
        self._terminal = False
        install = state_value(self.analysis) == "dependencies_missing"
        if install:
            answer = QMessageBox.question(
                self,
                "Installer les dépendances",
                "ServerPilot doit installer les dépendances de ce projet avant de le construire.\n\n"
                "Cette opération peut télécharger des paquets, exécuter les scripts prévus "
                "par le projet et mettre à jour son lockfile. Continuer ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        if not value(self.analysis, "build_command", None):
            QMessageBox.warning(self, "Construction indisponible", str(value(self.analysis, "diagnostic")))
            return
        if install and not value(self.analysis, "install_command", None):
            QMessageBox.warning(self, "Installation indisponible", str(value(self.analysis, "diagnostic")))
            return

        self.primary.setEnabled(False)
        self.started_at = time.monotonic()
        self.timer.start(250)
        self.details.show()
        self.details_button.setText("Masquer les détails")
        self.worker = PreparationThread(self.analysis, install, self)
        self.worker.output_received.connect(self._append_output)
        self.worker.stage_changed.connect(self.stage.setText)
        self.worker.completed.connect(self._completed)
        self.worker.start()

    def _append_output(self, line: str) -> None:
        cursor = self.details.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(("\n" if self.details.toPlainText() else "") + line)
        self.details.setTextCursor(cursor)

    def _update_elapsed(self) -> None:
        if self.started_at:
            elapsed = int(time.monotonic() - self.started_at)
            self.elapsed.setText(f"Temps écoulé : {elapsed // 60:02d}:{elapsed % 60:02d}")

    def _completed(self, outcome: dict[str, Any]) -> None:
        if self._terminal:
            return
        self.timer.stop()
        if self.worker is not None:
            self.worker.wait(1000)
        if (
            not outcome.get("cancelled")
            and outcome.get("operation", "construction") == "construction"
        ):
            self.build_finished.emit(dict(outcome))
        if outcome.get("ok"):
            self._terminal = True
            self.stage.setText("Projet prêt. Démarrage du serveur…")
            self.prepared_analysis = outcome.get("analysis")
            self.accept()
            return
        if outcome.get("cancelled"):
            self._terminal = True
            self.reject()
            return
        if outcome.get("analysis") is not None:
            self.analysis = outcome["analysis"]
        result = outcome.get("result")
        reason = outcome.get("error") or outcome.get("reason")
        if not reason and result is not None:
            reason = f"La commande s'est terminée avec le code {result.returncode}."
        self.stage.setText(f"La préparation a échoué. {reason or ''}".strip())
        self.primary.setText("Relancer")
        self.primary.setEnabled(True)

    def _cancel(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.stage.setText("Annulation en cours…")
            self.cancel_button.setEnabled(False)
            self.worker.cancel()
            return
        self._terminal = True
        self.reject()

    def cancel_and_wait(self, timeout_ms: int = 3500) -> bool:
        if self.worker is None or not self.worker.isRunning():
            return True
        self.worker.cancel()
        return self.worker.wait(timeout_ms)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.worker is not None and self.worker.isRunning():
            self._cancel()
            event.ignore()
            return
        event.accept()


def format_command(command: Any) -> str:
    """Render argv without changing how it will be executed."""
    return shlex.join(tuple(str(argument) for argument in (command or ())))


class LaunchConfigurationDialog(QDialog):
    """Review a static, detected, or custom project launch before execution."""

    def __init__(
        self,
        analysis: Any,
        requested_port: int,
        saved_profile: Any | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.analysis = analysis
        self.saved_profile = saved_profile
        self.selected_kind = ""
        self.selected_profile: Any | None = None
        self._profiles = tuple(value(analysis, "launch_profiles", ()) or ())
        self._choices: dict[int, tuple[str, Any | None]] = {}

        self.setWindowTitle("Lancer ce projet")
        self.setModal(True)
        self.setMinimumWidth(680)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)

        title = QLabel("Lancer ce projet")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        intro = QLabel(
            "Choisissez comment ServerPilot doit ouvrir ce projet. "
            "La commande et le port sont vérifiables avant le démarrage."
        )
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.choice_group = QButtonGroup(self)
        self.choice_group.setExclusive(True)
        choices = QVBoxLayout()
        choices.setSpacing(8)
        static_available = state_value(analysis) == "ready" or bool(
            value(analysis, "build_command", None)
        )
        if static_available:
            self._add_choice(
                choices,
                "static",
                None,
                "Aperçu construit",
                "Construit le projet si nécessaire, puis sert sa sortie statique.",
            )
        for profile in self._profiles:
            self._add_choice(
                choices,
                "dynamic",
                profile,
                str(value(profile, "label", "Serveur de développement")),
                f"Script {value(profile, 'script_name', 'détecté')} via "
                f"{value(profile, 'package_manager', 'le gestionnaire du projet')}.",
            )
        self._add_choice(
            choices,
            "custom",
            None,
            "Commande personnalisée",
            "Saisissez une commande structurée contenant le marqueur {port}.",
        )
        layout.addLayout(choices)

        custom_box = QFrame()
        custom_box.setObjectName("SettingsSection")
        custom_layout = QVBoxLayout(custom_box)
        custom_layout.setContentsMargins(14, 12, 14, 12)
        custom_layout.setSpacing(7)
        custom_label = QLabel("Commande personnalisée")
        custom_label.setObjectName("Hint")
        custom_layout.addWidget(custom_label)
        self.custom_command = QLineEdit()
        self.custom_command.setPlaceholderText("npm run dev -- --port {port}")
        self.custom_command.textChanged.connect(self._refresh_preview)
        custom_layout.addWidget(self.custom_command)
        custom_hint = QLabel(
            "Les guillemets sont analysés comme dans un Terminal, mais aucun shell n'est utilisé."
        )
        custom_hint.setObjectName("Muted")
        custom_hint.setWordWrap(True)
        custom_layout.addWidget(custom_hint)
        layout.addWidget(custom_box)
        self.custom_box = custom_box

        review = QFrame()
        review.setObjectName("Card")
        review_layout = QVBoxLayout(review)
        review_layout.setContentsMargins(14, 12, 14, 12)
        review_layout.setSpacing(7)
        review_title = QLabel("Avant d'exécuter")
        review_title.setObjectName("SectionTitle")
        review_layout.addWidget(review_title)
        self.command_preview = QLabel()
        self.command_preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.command_preview.setWordWrap(True)
        self.command_preview.setStyleSheet('font-family: "SF Mono", Menlo, monospace;')
        review_layout.addWidget(self.command_preview)
        self.directory_preview = QLabel()
        self.directory_preview.setObjectName("Muted")
        self.directory_preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.directory_preview.setWordWrap(True)
        review_layout.addWidget(self.directory_preview)
        port_row = QHBoxLayout()
        port_row.addWidget(QLabel("Port demandé"))
        self.port_input = QSpinBox()
        self.port_input.setRange(1024, 65535)
        self.port_input.setValue(max(1024, min(65535, int(requested_port or 4174))))
        self.port_input.valueChanged.connect(self._refresh_preview)
        port_row.addWidget(self.port_input)
        port_row.addStretch()
        review_layout.addLayout(port_row)
        port_hint = QLabel(
            "Si ce port est occupé, ServerPilot choisira automatiquement le prochain port libre."
        )
        port_hint.setObjectName("Muted")
        port_hint.setWordWrap(True)
        review_layout.addWidget(port_hint)
        layout.addWidget(review)

        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("Annuler")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.primary = QPushButton("Lancer")
        self.primary.setObjectName("PrimaryButton")
        self.primary.clicked.connect(self._validate_and_accept)
        actions.addWidget(self.primary)
        layout.addLayout(actions)

        preferred_id = str(value(saved_profile, "id", ""))
        checked = False
        for button_id, (_, profile) in self._choices.items():
            if profile is not None and str(value(profile, "id", "")) == preferred_id:
                self.choice_group.button(button_id).setChecked(True)
                checked = True
                break
        if not checked:
            dynamic = next(
                (button_id for button_id, (kind, _) in self._choices.items() if kind == "dynamic"),
                None,
            )
            first = dynamic if dynamic is not None else next(iter(self._choices))
            self.choice_group.button(first).setChecked(True)
        if bool(value(saved_profile, "custom", False)):
            custom = next(
                button_id
                for button_id, (kind, _) in self._choices.items()
                if kind == "custom"
            )
            self.choice_group.button(custom).setChecked(True)
            self.custom_command.setText(format_command(value(saved_profile, "command", ())))
        self._refresh_preview()

    def _add_choice(
        self,
        layout: QVBoxLayout,
        kind: str,
        profile: Any | None,
        label: str,
        description: str,
    ) -> None:
        radio = QRadioButton(label)
        radio.setToolTip(description)
        button_id = len(self._choices)
        self._choices[button_id] = (kind, profile)
        self.choice_group.addButton(radio, button_id)
        radio.toggled.connect(self._refresh_preview)
        layout.addWidget(radio)
        detail = QLabel(description)
        detail.setObjectName("Muted")
        detail.setContentsMargins(24, 0, 0, 3)
        detail.setWordWrap(True)
        layout.addWidget(detail)

    def _current_choice(self) -> tuple[str, Any | None]:
        return self._choices.get(self.choice_group.checkedId(), ("", None))

    def _custom_argv(self) -> tuple[str, ...]:
        try:
            return tuple(shlex.split(self.custom_command.text(), posix=True))
        except ValueError:
            return ()

    def _refresh_preview(self, *_args) -> None:
        kind, profile = self._current_choice()
        self.custom_box.setVisible(kind == "custom")
        if kind == "static":
            command = value(self.analysis, "build_command", None)
            command_text = format_command(command) if command else "Aucune commande : sortie déjà prête"
            directory = value(self.analysis, "project_path", "")
        elif kind == "custom":
            command = tuple(
                argument.replace("{port}", str(self.port_input.value()))
                for argument in self._custom_argv()
            )
            command_text = format_command(command) or "Commande à saisir"
            directory = value(self.analysis, "project_path", "")
        else:
            materialize = getattr(profile, "materialize_command", None)
            command = (
                materialize(self.port_input.value())
                if callable(materialize)
                else tuple(
                    str(argument).replace("{port}", str(self.port_input.value()))
                    for argument in value(profile, "command", ())
                )
            )
            command_text = format_command(command)
            directory = value(profile, "working_directory", value(self.analysis, "project_path", ""))
        self.command_preview.setText(f"Commande : {command_text}")
        self.directory_preview.setText(f"Dossier de travail : {directory}")

    def _validate_and_accept(self) -> None:
        from serverpilot_local.core.models import LaunchMode, LaunchProfile

        kind, profile = self._current_choice()
        if kind == "static":
            self.selected_kind = "static"
            self.selected_profile = None
            self.accept()
            return
        if kind == "custom":
            try:
                argv = tuple(shlex.split(self.custom_command.text(), posix=True))
            except ValueError as exc:
                QMessageBox.warning(self, "Commande invalide", str(exc))
                return
            if not argv:
                QMessageBox.warning(self, "Commande invalide", "Saisissez une commande à exécuter.")
                return
            if not any("{port}" in argument for argument in argv):
                QMessageBox.warning(
                    self,
                    "Port non défini",
                    "La commande personnalisée doit contenir le marqueur {port}.",
                )
                return
            project = Path(str(value(self.analysis, "project_path", ""))).expanduser().resolve()
            try:
                profile = LaunchProfile(
                    id="custom-command",
                    mode=LaunchMode.CUSTOM,
                    label="Commande personnalisée",
                    project_path=project,
                    working_directory=project,
                    command=argv,
                    requested_port=self.port_input.value(),
                    project_type=str(value(self.analysis, "framework", "Projet web")),
                    dependencies_present=bool(value(self.analysis, "dependencies_present", True)),
                    custom=True,
                )
            except ValueError as exc:
                QMessageBox.warning(self, "Commande refusée", str(exc))
                return
            saved_command = tuple(value(self.saved_profile, "command", ()) or ())
            if argv != saved_command:
                answer = QMessageBox.question(
                    self,
                    "Confirmer la commande personnalisée",
                    "ServerPilot va exécuter cette nouvelle commande dans le dossier du projet:\n\n"
                    f"{format_command(argv)}\n\nContinuer ?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
        if profile is None:
            QMessageBox.warning(self, "Mode indisponible", "Choisissez un mode de lancement.")
            return
        self.selected_kind = "dynamic"
        self.selected_profile = replace(profile, requested_port=self.port_input.value())
        self.accept()


class DependencyInstallThread(QThread):
    output_received = Signal(str)
    completed = Signal(object)

    def __init__(self, analysis: Any, parent: QWidget | None = None):
        super().__init__(parent)
        from serverpilot_local.core.build_runner import BuildRunner

        self.analysis = analysis
        self.runner = BuildRunner()

    def run(self) -> None:
        command = value(self.analysis, "install_command", None)
        if not command:
            self.completed.emit({"ok": False, "error": "Aucune commande d'installation disponible."})
            return
        chunks: list[str] = []

        def receive(line: str) -> None:
            chunks.append(line)
            if len(chunks) >= 12:
                self.output_received.emit("\n".join(chunks))
                chunks.clear()

        try:
            result = self.runner.run(command, value(self.analysis, "project_path"), receive)
            if chunks:
                self.output_received.emit("\n".join(chunks))
            self.completed.emit(
                {
                    "ok": bool(result.succeeded),
                    "cancelled": bool(result.cancelled),
                    "result": result,
                }
            )
        except Exception as exc:
            self.completed.emit({"ok": False, "error": str(exc)})

    def cancel(self) -> None:
        self.runner.cancel()


class DependencyInstallDialog(QDialog):
    def __init__(self, analysis: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.succeeded = False
        self.worker: DependencyInstallThread | None = None
        self.setWindowTitle("Installer les dépendances")
        self.setModal(True)
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        title = QLabel("Installation des dépendances")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.stage = QLabel("Préparation de la commande…")
        layout.addWidget(self.stage)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.document().setMaximumBlockCount(900)
        self.details.setMinimumHeight(220)
        self.details.setPlainText(
            f"Commande : {format_command(value(analysis, 'install_command', ()))}"
        )
        layout.addWidget(self.details)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.clicked.connect(self._cancel)
        layout.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignRight)
        self.worker = DependencyInstallThread(analysis, self)
        self.worker.output_received.connect(self._append_output)
        self.worker.completed.connect(self._completed)
        QTimer.singleShot(0, self._start)

    def _start(self) -> None:
        self.stage.setText("Installation en cours…")
        if self.worker is not None:
            self.worker.start()

    def _append_output(self, line: str) -> None:
        self.details.append(line)

    def _completed(self, outcome: dict[str, Any]) -> None:
        if self.worker is not None:
            self.worker.wait(1000)
        if outcome.get("ok"):
            self.succeeded = True
            self.stage.setText("Dépendances installées.")
            self.accept()
            return
        if outcome.get("cancelled"):
            self.reject()
            return
        result = outcome.get("result")
        reason = outcome.get("error") or (
            f"La commande s'est terminée avec le code {value(result, 'returncode', 'inconnu')}."
            if result is not None
            else "L'installation a échoué."
        )
        self.stage.setText(f"Échec. {reason}")
        self.cancel_button.setText("Fermer")

    def _cancel(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.stage.setText("Annulation en cours…")
            self.worker.cancel()
            return
        self.reject()

    def cancel_and_wait(self, timeout_ms: int = 3500) -> bool:
        if self.worker is None or not self.worker.isRunning():
            return True
        self.worker.cancel()
        return self.worker.wait(timeout_ms)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.worker is not None and self.worker.isRunning():
            self._cancel()
            event.ignore()
            return
        event.accept()


class StaticStartThread(QThread):
    completed = Signal(object)

    def __init__(self, manager: Any, target: Any, preferred_port: int, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.target = target
        self.preferred_port = preferred_port
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            starter = self.manager.start_target
            parameters = inspect.signature(starter).parameters
            kwargs: dict[str, Any] = {"preferred_port": self.preferred_port}
            if "cancel_event" in parameters:
                kwargs["cancel_event"] = self.cancel_event
            server = starter(self.target, **kwargs)
            if self.cancel_event.is_set():
                try:
                    stopped = server is None or self.manager.stop(
                        str(value(server, "id", ""))
                    )
                except Exception as exc:
                    self.completed.emit({"ok": False, "error": str(exc)})
                    return
                if stopped is False:
                    self.completed.emit(
                        {
                            "ok": False,
                            "error": "Le serveur démarré pendant l'annulation n'a pas pu être arrêté.",
                        }
                    )
                else:
                    self.completed.emit({"ok": False, "cancelled": True})
            elif server is None:
                self.completed.emit(
                    {"ok": False, "error": "Aucun serveur n'a été démarré."}
                )
            else:
                self.completed.emit({"ok": True, "server": server})
        except Exception as exc:
            if self.cancel_event.is_set():
                self.completed.emit({"ok": False, "cancelled": True})
            else:
                self.completed.emit({"ok": False, "error": str(exc)})

    def cancel(self) -> None:
        self.cancel_event.set()
        self.requestInterruption()


class StaticStartDialog(QDialog):
    def __init__(
        self,
        manager: Any,
        target: Any,
        preferred_port: int,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.server: Any | None = None
        self.error = ""
        self.cancelled = False
        self.worker: StaticStartThread | None = None
        self.manager = manager
        self.target = target
        self.preferred_port = preferred_port
        self.setWindowTitle("Démarrage du site")
        self.setModal(True)
        self.setMinimumWidth(500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        title = QLabel(str(value(target, "project_path", "Site local")))
        title.setObjectName("PageTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        self.stage = QLabel("Vérification du site…")
        self.stage.setObjectName("Muted")
        layout.addWidget(self.stage)
        progress = QProgressBar()
        progress.setRange(0, 0)
        progress.setTextVisible(False)
        layout.addWidget(progress)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.clicked.connect(self._cancel)
        layout.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignRight)
        QTimer.singleShot(0, self._start)

    def _start(self) -> None:
        self.worker = StaticStartThread(
            self.manager,
            self.target,
            self.preferred_port,
            self,
        )
        self.worker.completed.connect(self._completed)
        self.worker.start()

    def _completed(self, outcome: dict[str, Any]) -> None:
        if self.worker is not None:
            self.worker.wait(1000)
        if outcome.get("cancelled"):
            self.cancelled = True
            self.error = ""
            self.reject()
            return
        if outcome.get("ok") and outcome.get("server") is not None:
            self.server = outcome.get("server")
            self.accept()
            return
        self.error = str(outcome.get("error") or "Le démarrage a échoué.")
        self.reject()

    def _cancel(self) -> None:
        self.cancelled = True
        if self.worker is not None and self.worker.isRunning():
            self.stage.setText("Annulation en cours…")
            self.cancel_button.setEnabled(False)
            self.worker.cancel()
            return
        self.reject()

    def cancel_and_wait(self, timeout_ms: int = 5500) -> bool:
        if self.worker is None or not self.worker.isRunning():
            return True
        self.worker.cancel()
        return bool(self.worker.wait(timeout_ms))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.worker is not None and self.worker.isRunning():
            self._cancel()
            event.ignore()
            return
        event.accept()


class DynamicStartThread(QThread):
    completed = Signal(object)
    log_available = Signal(str)

    def __init__(self, manager: Any, profile: Any, preferred_port: int, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.profile = profile
        self.preferred_port = preferred_port
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            server = self.manager.start_profile(
                self.profile,
                preferred_port=self.preferred_port,
                cancel_event=self.cancel_event,
                progress_callback=self.log_available.emit,
            )
            if self.cancel_event.is_set():
                try:
                    stopped = server is None or self.manager.stop(
                        str(value(server, "id", ""))
                    )
                except Exception as exc:
                    self.completed.emit({"ok": False, "error": str(exc)})
                    return
                if stopped is False:
                    self.completed.emit(
                        {
                            "ok": False,
                            "error": "Le serveur démarré pendant l'annulation n'a pas pu être arrêté.",
                        }
                    )
                else:
                    self.completed.emit({"ok": False, "cancelled": True})
            elif server is None:
                self.completed.emit(
                    {"ok": False, "error": "Aucun serveur n'a été démarré."}
                )
            else:
                self.completed.emit({"ok": True, "server": server})
        except Exception as exc:
            if self.cancel_event.is_set():
                self.completed.emit({"ok": False, "cancelled": True})
            else:
                self.completed.emit({"ok": False, "error": str(exc)})

    def cancel(self) -> None:
        self.cancel_event.set()


class DynamicStartDialog(QDialog):
    def __init__(
        self,
        manager: Any,
        profile: Any,
        preferred_port: int,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.server: Any | None = None
        self.error = ""
        self.cancelled = False
        self.modify_requested = False
        self.manager = manager
        self.profile = profile
        self.preferred_port = preferred_port
        self.worker: DynamicStartThread | None = None
        self.log_path: Path | None = None
        self.setWindowTitle("Démarrage du serveur")
        self.setModal(True)
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        title = QLabel(str(value(profile, "label", "Serveur de développement")))
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.stage = QLabel("Démarrage…")
        self.stage.setStyleSheet(f"color: {COLORS['warning']};")
        layout.addWidget(self.stage)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.document().setMaximumBlockCount(500)
        self.details.setMinimumHeight(180)
        materialize = getattr(profile, "materialize_command", None)
        command = (
            materialize(preferred_port)
            if callable(materialize)
            else tuple(
                str(argument).replace("{port}", str(preferred_port))
                for argument in value(profile, "command", ())
            )
        )
        self._details_header = (
            f"Commande : {format_command(command)}\n"
            f"Dossier : {value(profile, 'working_directory', '')}\n"
            f"Port demandé : {preferred_port}"
        )
        self.details.setPlainText(self._details_header)
        self.details.hide()
        layout.addWidget(self.details)
        actions = QHBoxLayout()
        self.details_button = QPushButton("Afficher les détails techniques")
        self.details_button.clicked.connect(self._toggle_details)
        actions.addWidget(self.details_button)
        actions.addStretch()
        self.retry_button = QPushButton("Relancer")
        self.retry_button.clicked.connect(self._start_attempt)
        self.retry_button.hide()
        actions.addWidget(self.retry_button)
        self.dismiss_button = QPushButton("Fermer")
        self.dismiss_button.clicked.connect(self.reject)
        self.dismiss_button.hide()
        actions.addWidget(self.dismiss_button)
        self.close_button = QPushButton("Annuler")
        self.close_button.clicked.connect(self._close_or_cancel)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        self.log_timer = QTimer(self)
        self.log_timer.setInterval(250)
        self.log_timer.timeout.connect(self._refresh_log)
        QTimer.singleShot(0, self._start_attempt)

    def _start_attempt(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        self.server = None
        self.error = ""
        self.cancelled = False
        self.log_path = None
        self.details.setPlainText(self._details_header)
        self.stage.setText("Démarrage…")
        self.stage.setStyleSheet(f"color: {COLORS['warning']};")
        self.close_button.setText("Annuler")
        self.close_button.setEnabled(True)
        self.retry_button.hide()
        self.dismiss_button.hide()
        self.worker = DynamicStartThread(
            self.manager,
            self.profile,
            self.preferred_port,
            self,
        )
        self.worker.log_available.connect(self._set_log_path)
        self.worker.completed.connect(self._completed)
        self.log_timer.start()
        self.worker.start()

    def _set_log_path(self, path: str) -> None:
        self.log_path = Path(path)
        self._refresh_log()

    def _refresh_log(self) -> None:
        if self.log_path is None:
            return
        try:
            content = self.log_path.read_text(encoding="utf-8", errors="replace")[-24_000:]
        except OSError:
            return
        self.details.setPlainText(
            self._details_header + ("\n\nJournal du serveur :\n" + content if content else "")
        )
        cursor = self.details.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.details.setTextCursor(cursor)

    def _toggle_details(self) -> None:
        visible = not self.details.isVisible()
        self.details.setVisible(visible)
        self.details_button.setText(
            "Masquer les détails techniques" if visible else "Afficher les détails techniques"
        )
        self.adjustSize()

    def _completed(self, outcome: dict[str, Any]) -> None:
        self.log_timer.stop()
        self._refresh_log()
        if self.worker is not None:
            self.worker.wait(1000)
        if outcome.get("cancelled"):
            self.cancelled = True
            self.error = ""
            self.reject()
            return
        if outcome.get("ok") and outcome.get("server") is not None:
            self.server = outcome.get("server")
            self.stage.setText("En ligne")
            self.stage.setStyleSheet(f"color: {COLORS['success']};")
            actual_port = safe_int(value(self.server, "port", 0), 0)
            actual_url = str(value(self.server, "url", ""))
            if actual_port:
                self.details.append(
                    f"\nPort utilisé : {actual_port}"
                    + (f"\nAdresse : {actual_url}" if actual_url else "")
                )
            self.accept()
            return
        self.error = str(outcome.get("error") or "Le démarrage a échoué.")[-24_000:]
        self.stage.setText("Échec")
        self.stage.setStyleSheet(f"color: {COLORS['danger']};")
        self.details.append("\n\n" + self.error)
        self.details.show()
        self.details_button.setText("Masquer les détails techniques")
        self.close_button.setText("Modifier")
        self.retry_button.show()
        self.dismiss_button.show()

    def _close_or_cancel(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.cancelled = True
            self.close_button.setEnabled(False)
            self.stage.setText("Annulation en cours…")
            self.worker.cancel()
            return
        if self.error:
            self.modify_requested = True
        self.reject()

    def cancel_and_wait(self, timeout_ms: int = 3000) -> bool:
        if self.worker is None or not self.worker.isRunning():
            return True
        self.worker.cancel()
        return bool(self.worker.wait(timeout_ms))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.worker is not None and self.worker.isRunning():
            self.cancelled = True
            self.worker.cancel()
            event.ignore()
            return
        event.accept()
