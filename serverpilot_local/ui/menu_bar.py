"""macOS menu-bar shortcuts backed by MainWindow actions."""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

def create_menu_bar_icon() -> QIcon:
    """Draw a compact server rack as a macOS template icon."""
    pixmap = QPixmap(44, 44)
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor("#FFFFFF")
    painter.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for top in (4, 10, 16):
        painter.drawRoundedRect(3, top, 16, 5, 1.5, 1.5)
        painter.setBrush(color)
        painter.drawEllipse(15, top + 1.5, 2, 2)
        painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.end()
    icon = QIcon(pixmap)
    icon.setIsMask(True)
    return icon


class MenuBarController(QObject):
    def __init__(
        self,
        *,
        show_window: Callable[[], None],
        stop_all: Callable[[], Any],
        request_quit: Callable[[], None],
        snapshot: Callable[[], dict[str, Any]] | None = None,
        primary_project: Callable[[str], None] | None = None,
        show_project: Callable[[str], None] | None = None,
        stop_project: Callable[[str], None] | None = None,
        locate_project: Callable[[str], None] | None = None,
        share_project: Callable[[str], None] | None = None,
        copy_share: Callable[[str], None] | None = None,
        stop_share: Callable[[str], None] | None = None,
        parent: QObject | None = None,
        show_icon: bool = True,
    ):
        super().__init__(parent)
        self.show_window = show_window
        self.stop_all = stop_all
        self.request_quit = request_quit
        self.snapshot = snapshot or (lambda: {})
        self.primary_project = primary_project
        self.show_project = show_project
        self.stop_project = stop_project
        self.locate_project = locate_project
        self.share_project = share_project
        self.copy_share = copy_share
        self.stop_share = stop_share
        self.menu = QMenu()
        self._project_menus: list[QMenu] = []
        self.tray = QSystemTrayIcon(create_menu_bar_icon(), self)
        self.tray.setContextMenu(self.menu)
        self.menu.aboutToShow.connect(self.refresh_menu)
        self.tray.activated.connect(self._activated)
        self.refresh_menu()
        if show_icon:
            self.tray.show()

    @staticmethod
    def is_available() -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    def _snapshot(self) -> dict[str, Any]:
        try:
            current = self.snapshot()
        except Exception:
            return {}
        return dict(current) if isinstance(current, dict) else {}

    def _add_active_project(self, project: dict[str, Any]) -> None:
        name = str(project.get("name") or "Site local")
        port = project.get("port", "")
        path = str(project.get("path") or "")
        healthy = str(project.get("status") or "").lower() == "running"
        submenu = QMenu(f"{name}  ·  :{port}", self.menu)
        self._project_menus.append(submenu)
        self.menu.addMenu(submenu)
        primary = submenu.addAction("Ouvrir" if healthy else "Relancer")
        primary.setEnabled(bool(path) and self.primary_project is not None)
        if self.primary_project is not None:
            primary.triggered.connect(
                lambda checked=False, current_path=path: self.primary_project(current_path)
            )
        detail_action = submenu.addAction("Fiche projet")
        detail_action.setEnabled(bool(path) and self.show_project is not None)
        if self.show_project is not None:
            detail_action.triggered.connect(
                lambda checked=False, current_path=path: self.show_project(current_path)
            )
        shared = bool(project.get("shared"))
        share_action = submenu.addAction(
            "Gérer le partage" if shared else "Partager sur Internet"
        )
        share_action.setEnabled(bool(path) and self.share_project is not None)
        if self.share_project is not None:
            share_action.triggered.connect(
                lambda checked=False, current_path=path: self.share_project(current_path)
            )
        if shared:
            copy_action = submenu.addAction("Copier le lien")
            copy_action.setEnabled(bool(path) and self.copy_share is not None)
            if self.copy_share is not None:
                copy_action.triggered.connect(
                    lambda checked=False, current_path=path: self.copy_share(current_path)
                )
            close_action = submenu.addAction("Fermer l'accès")
            close_action.setEnabled(bool(path) and self.stop_share is not None)
            if self.stop_share is not None:
                close_action.triggered.connect(
                    lambda checked=False, current_path=path: self.stop_share(current_path)
                )
        stop_action = submenu.addAction("Arrêter")
        stop_action.setEnabled(bool(path) and self.stop_project is not None)
        if self.stop_project is not None:
            stop_action.triggered.connect(
                lambda checked=False, current_path=path: self.stop_project(current_path)
            )

    def _add_quick_project(self, project: dict[str, Any]) -> None:
        path = str(project.get("path") or "")
        submenu = QMenu(str(project.get("name") or "Projet local"), self.menu)
        self._project_menus.append(submenu)
        self.menu.addMenu(submenu)
        exists = bool(project.get("exists"))
        primary = submenu.addAction("Lancer" if exists else "Retrouver le dossier")
        if exists:
            primary.setEnabled(self.primary_project is not None)
            if self.primary_project is not None:
                primary.triggered.connect(
                    lambda checked=False, current_path=path: self.primary_project(current_path)
                )
        else:
            primary.setEnabled(self.locate_project is not None)
            if self.locate_project is not None:
                primary.triggered.connect(
                    lambda checked=False, current_path=path: self.locate_project(current_path)
                )
        detail_action = submenu.addAction("Fiche projet")
        detail_action.setEnabled(self.show_project is not None)
        if self.show_project is not None:
            detail_action.triggered.connect(
                lambda checked=False, current_path=path: self.show_project(current_path)
            )
        share_action = submenu.addAction("Lancer puis partager")
        share_action.setEnabled(
            exists and bool(path) and self.share_project is not None
        )
        if self.share_project is not None:
            share_action.triggered.connect(
                lambda checked=False, current_path=path: self.share_project(current_path)
            )

    def refresh_menu(self) -> None:
        for submenu in self._project_menus:
            self.menu.removeAction(submenu.menuAction())
            submenu.setParent(None)
            submenu.deleteLater()
        self.menu.clear()
        self._project_menus.clear()
        snapshot = self._snapshot()
        active_projects = list(snapshot.get("active") or ())
        quick_projects = list(snapshot.get("quick") or ())[:5]
        count = int(snapshot.get("active_count") or len(active_projects))
        status = self.menu.addAction(
            "ServerPilot Local · Aucun site actif"
            if count == 0
            else f"ServerPilot Local · {count} site{'s' if count > 1 else ''} actif{'s' if count > 1 else ''}"
        )
        status.setEnabled(False)
        self.menu.addSeparator()
        show = self.menu.addAction("Afficher ServerPilot Local")
        show.triggered.connect(self.show_window)
        if active_projects:
            self.menu.addSeparator()
            active_header = self.menu.addAction("Sites actifs")
            active_header.setEnabled(False)
            for project in active_projects:
                self._add_active_project(dict(project))
        if quick_projects:
            self.menu.addSeparator()
            quick_header = self.menu.addAction("Lancement rapide")
            quick_header.setEnabled(False)
            for project in quick_projects:
                self._add_quick_project(dict(project))
        self.menu.addSeparator()
        stop = self.menu.addAction("Tout arrêter")
        stop.setEnabled(bool(active_projects))
        stop.triggered.connect(self._stop_all)
        self.menu.addSeparator()
        quit_action = self.menu.addAction("Quitter ServerPilot Local")
        quit_action.triggered.connect(self.request_quit)
        self.tray.setToolTip(
            "ServerPilot Local · Aucun site actif"
            if count == 0
            else f"ServerPilot Local · {count} site{'s' if count > 1 else ''} actif{'s' if count > 1 else ''}"
        )

    def _stop_all(self) -> None:
        self.show_window()
        result = self.stop_all()
        self.refresh_menu()

    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.show_window()

    def notify(self, title: str, message: str) -> None:
        self.tray.showMessage(
            title,
            message,
            QSystemTrayIcon.MessageIcon.Information,
            5000,
        )

    def shutdown(self) -> None:
        self.tray.hide()
        self.menu.close()
