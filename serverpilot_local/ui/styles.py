"""Visual tokens for the ServerPilot Local desktop interface."""

COLORS = {
    "background": "#151618",
    "sidebar": "#202124",
    "surface": "#1D1F22",
    "surface_raised": "#27292D",
    "hover": "#2A2C30",
    "border": "#34363B",
    "text": "#F5F5F7",
    "muted": "#B1B3B8",
    "subtle": "#7F828A",
    "accent": "#0A84FF",
    "accent_strong": "#0879E8",
    "success": "#45C98B",
    "warning": "#E7B04A",
    "danger": "#EF6F73",
}


APP_STYLESHEET = """
* {
    font-family: "SF Pro Text", "Helvetica Neue", sans-serif;
    font-size: 13px;
    color: #F5F5F7;
}
QMainWindow, QWidget#AppRoot, QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget {
    background: #151618;
}
QDialog {
    background: #17181A;
}
QWidget#ContentPage {
    background: #17181A;
}
QDialog#ProjectImportDialog {
    background: #17181A;
    color: #F5F5F7;
}
QWidget#Sidebar {
    background: #202124;
    border-right: 1px solid #36383D;
}
QLabel#Brand {
    font-size: 15px;
    font-weight: 600;
}
QLabel#BrandLocal, QLabel#Eyebrow {
    color: #85888F;
    font-size: 10px;
    font-weight: 600;
}
QLabel#BrandMark {
    background: transparent;
}
QLabel#PageTitle {
    font-size: 22px;
    font-weight: 600;
}
QLabel#PageSubtitle, QLabel#Muted, QLabel#CardMeta, QLabel#Hint {
    color: #B1B3B8;
}
QLabel#SectionTitle {
    font-size: 14px;
    font-weight: 600;
}
QLabel#ListSection {
    color: #92959C;
    font-size: 11px;
    font-weight: 600;
    padding: 9px 2px 3px 2px;
}
QLabel#MetricValue {
    font-size: 15px;
    font-weight: 650;
}
QFrame#Card, QFrame#ProjectRow, QFrame#SummaryBar,
QFrame#RecoveryCard, QFrame#HealthSummary {
    background: #1D1F22;
    border: 1px solid #34363B;
    border-radius: 4px;
}
QFrame#SettingsSection {
    background: #222326;
    border: 1px solid #3A3C42;
    border-radius: 10px;
}
QLabel#SettingsSectionIcon {
    background: #2C4F73;
    border: 1px solid #3B648C;
    border-radius: 7px;
}
QLabel#SettingsSectionTitle {
    font-size: 15px;
    font-weight: 600;
}
QLabel#SettingsRowTitle {
    color: #F5F5F7;
    font-weight: 550;
}
QWidget#SettingsRow {
    background: transparent;
}
QFrame#SettingsSeparator {
    background: #383A3F;
    border: 0;
}
QLabel#SettingsPath {
    color: #AEB1B7;
    background: #191A1C;
    border: 1px solid #34363B;
    border-radius: 6px;
    padding: 8px 10px;
}
QFrame#SettingsFooter {
    background: #1D1F22;
    border: 1px solid #34363B;
    border-radius: 9px;
}
QCheckBox#SettingsSwitch {
    spacing: 0;
    padding: 4px;
}
QCheckBox#SettingsSwitch::indicator {
    width: 30px;
    height: 17px;
    border: 1px solid #5A5D63;
    border-radius: 9px;
    background: #45474C;
}
QCheckBox#SettingsSwitch::indicator:checked {
    border-color: #2C8CF0;
    background: #0A84FF;
}
QLabel#ShareWarning {
    color: #F1C978;
    background: #30291D;
    border: 1px solid #57472B;
    border-radius: 6px;
    padding: 7px 9px;
}
QFrame#ProjectRow {
    background: #1D1F22;
    border-color: #303238;
    border-radius: 3px;
}
QFrame#ProjectCard {
    background: #1D1F22;
    border: 1px solid #2C2E34;
    border-radius: 10px;
}
QFrame#ProjectCard:hover, QFrame#ProjectCard:focus {
    border-color: #4A4D55;
    background: #212327;
}
QWidget#CardBody {
    background: transparent;
}
QLabel#CardTitle {
    font-size: 13px;
    font-weight: 600;
    background: transparent;
}
QLabel#CardMeta, QLabel#CardStatus {
    font-size: 11px;
    color: #9A9DA4;
    background: transparent;
}
QLabel#CardStatus {
    font-weight: 600;
}
QLabel#TechBadge {
    color: white;
    font-size: 11px;
    font-weight: 700;
    border-radius: 6px;
}
QLabel#CardLiveBadge {
    background: rgba(20, 22, 26, 0.82);
    color: #6FE0A6;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 9px;
}
QToolButton#CardFavorite {
    background: rgba(20, 22, 26, 0.72);
    border: none;
    border-radius: 13px;
}
QToolButton#CardFavorite:hover {
    background: rgba(20, 22, 26, 0.92);
}
QFrame#ProjectCard QPushButton[compact="true"] {
    padding: 4px 12px;
    min-height: 0;
}
QTextEdit#LiveLog {
    background: #111214;
    border: 1px solid #2A2C31;
    border-radius: 8px;
    padding: 6px 8px;
    font-family: "SF Mono", Menlo, monospace;
    font-size: 11px;
    color: #B9BEC7;
}
QPushButton#SpaceLink {
    text-align: left;
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 6px 10px 6px 34px;
    color: #C9CBD0;
    font-size: 12px;
}
QPushButton#SpaceLink:hover {
    background: #2A2C30;
}
QPushButton#SpaceLink:checked {
    background: #2F3136;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#WorkspaceChip {
    background: #23324D;
    color: #CFE0FF;
    border: 1px solid #34507F;
    border-radius: 13px;
    padding: 4px 12px;
    font-weight: 600;
}
QFrame#LiveHero {
    border: 1px solid rgba(69, 201, 139, 0.38);
    border-radius: 14px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(69, 201, 139, 0.14), stop:0.6 #1C1E21, stop:1 #1A1B1F);
}
QLabel#HeroState {
    color: #7FE3B0;
    font-weight: 600;
    font-size: 12px;
    background: transparent;
}
QLabel#HeroTitle {
    font-size: 21px;
    font-weight: 700;
    background: transparent;
}
QLabel#HeroUrl {
    font-family: "SF Mono", Menlo, monospace;
    font-size: 12px;
    color: #9CC2FF;
    background: rgba(0, 0, 0, 0.25);
    border-radius: 6px;
    padding: 5px 9px;
}
QFrame#InlinePanel {
    background: #1B1C1F;
    border: 1px solid #303238;
    border-radius: 4px;
}
QFrame#StaleBanner {
    background: rgba(231, 176, 74, 0.10);
    border: 1px solid rgba(231, 176, 74, 0.35);
    border-radius: 9px;
}
QLabel#StaleBannerText {
    color: #F4D4A1;
}
QFrame#RecoveryCard[severity="warning"] {
    border-left: 3px solid #D3A75C;
}
QFrame#RecoveryCard[severity="error"] {
    border-left: 3px solid #E06C75;
}
QFrame#RecoveryCard[severity="info"] {
    border-left: 3px solid #6C9EEB;
}
QLabel#HealthStatus {
    color: #B1B3B8;
    background: transparent;
    border: 0;
    padding: 2px 4px;
    font-size: 10px;
    font-weight: 600;
}
QLabel#HealthStatus[severity="warning"] {
    color: #E6C178;
    background: #332B1D;
    border-color: #57482C;
}
QLabel#HealthStatus[severity="error"] {
    color: #F08A91;
    background: #351F24;
    border-color: #613038;
}
QLabel#HealthStatus[severity="info"] {
    color: #A9C7F4;
    background: #202A38;
    border-color: #384D68;
}
QFrame#HistoryRow {
    background: #1B1C1F;
    border: 1px solid #303238;
    border-radius: 3px;
}
QFrame#ProjectRow:hover {
    background: #24262A;
    border-color: #45484F;
}
QPushButton {
    min-height: 30px;
    padding: 0 12px;
    border-radius: 4px;
    border: 1px solid #42444A;
    background: #2B2D31;
    font-weight: 500;
}
QPushButton:hover {
    background: #34363B;
    border-color: #55585F;
}
QPushButton:pressed {
    background: #24262A;
}
QPushButton:disabled, QToolButton:disabled {
    color: #686B72;
    background: #202124;
    border-color: #303238;
}
QPushButton:focus, QToolButton:focus {
    border: 1px solid #0A84FF;
}
QPushButton#PrimaryButton {
    background: #0A84FF;
    border-color: #0A84FF;
    color: white;
}
QPushButton#PrimaryButton:hover {
    background: #2997FF;
}
QPushButton#OpenButton {
    background: #28312D;
    border-color: #3D5549;
    color: #8ED8B3;
}
QPushButton#FilterButton {
    background: transparent;
    color: #A8AAB0;
}
QPushButton#FilterButton:checked {
    background: #303238;
    border-color: #4A4D53;
    color: #F5F5F7;
}
QToolButton#FavoriteButton, QToolButton#MoreButton {
    min-width: 30px;
    min-height: 30px;
    border: 0;
    border-radius: 5px;
    background: transparent;
    color: #999CA3;
}
QToolButton#MoreButton::menu-indicator {
    image: none;
    width: 0;
}
QToolButton#FavoriteButton:hover, QToolButton#MoreButton:hover {
    background: #2A2C30;
    color: #F5F5F7;
}
QToolButton#FavoriteButton {
    color: #9A9DA4;
    font-size: 16px;
}
QLabel#ProjectType {
    color: #989BA2;
}
QFrame#ProjectDropZone {
    background: transparent;
    border: 1px dashed #414349;
    border-radius: 4px;
}
QFrame#ProjectDropZone:hover {
    background: #1D1F22;
    border-color: #5A5D64;
}
QFrame#ProjectDropZone[active="true"] {
    background: #172437;
    border: 1px solid #58A6FF;
}
QScrollArea#ImportDetailScroll {
    background: transparent;
    border: 0;
}
QLabel#DropMark {
    color: #C1C3C8;
    background: #292B2F;
    border: 1px solid #44474D;
    border-radius: 4px;
    font-size: 20px;
    font-weight: 600;
}
QTreeWidget#ImportTree {
    background: #0D1117;
    alternate-background-color: #0D1117;
    border: 1px solid #30363D;
    border-radius: 6px;
    outline: 0;
    padding: 3px;
}
QTreeWidget#ImportTree::item {
    min-height: 34px;
    border-radius: 4px;
}
QTreeWidget#ImportTree::item:selected {
    background: #1C2A3D;
    color: #F0F3F6;
}
QTreeWidget#ImportTree QHeaderView::section {
    background: #161B22;
    color: #8F99A7;
    border: 0;
    border-bottom: 1px solid #30363D;
    padding: 7px 8px;
    font-weight: 600;
}
QLabel#ImportCommand {
    color: #C9D1D9;
    background: #090C10;
    border: 1px solid #30363D;
    border-radius: 6px;
    padding: 8px;
    font-family: "SF Mono", Menlo, monospace;
    font-size: 11px;
}
QSplitter::handle {
    background: transparent;
    width: 10px;
}
QLabel#ProjectStatus {
    font-weight: 600;
    color: #A9ACB3;
    background: transparent;
    border: 0;
    border-radius: 0;
    padding: 3px 4px;
}
QLabel#ProjectStatus[state="active"], QLabel#ProjectStatus[state="ready"] {
    color: #72D6A4;
    background: transparent;
    border: 0;
}
QLabel#ProjectStatus[state="warning"], QLabel#ProjectStatus[state="build_required"],
QLabel#ProjectStatus[state="dependencies_missing"] {
    color: #E4BA67;
    background: transparent;
    border: 0;
}
QLabel#ProjectStatus[state="error"], QLabel#ProjectStatus[state="missing"] {
    color: #EF8589;
    background: transparent;
    border: 0;
}
QLabel#SuccessBadge {
    color: #7FE0B2;
    background: #17362C;
    border: 1px solid #326A55;
    border-radius: 8px;
    padding: 4px 9px;
    font-weight: 600;
}
QLabel#ChangeBadge {
    color: #E6C178;
    background: #332B1D;
    border: 1px solid #57482C;
    border-radius: 10px;
    padding: 3px 8px;
    font-size: 11px;
}
QLabel#AddressLabel {
    color: #C4DDFF;
    font-family: "SF Mono", Menlo, monospace;
    font-size: 14px;
    padding: 10px;
    background: #0D141D;
    border: 1px solid #354861;
    border-radius: 5px;
}
QLabel#DurationPreview {
    color: #9EABBC;
    font-size: 12px;
}
QLabel#DurationPreview[invalid="true"] {
    color: #F06464;
}
QFrame#ShareDashboard {
    background: #202226;
    border: 1px solid #3A3C42;
    border-radius: 8px;
}
QLabel#ShareCountdown {
    color: #F5F5F7;
    font-size: 17px;
    font-weight: 600;
}
QFrame#ShareMetricCard {
    background: #191A1D;
    border: 1px solid #34363B;
    border-radius: 6px;
}
QLabel#ShareMetricValue {
    color: #F5F5F7;
    font-size: 20px;
    font-weight: 650;
}
QFrame#ShareSessionRow {
    background: #202124;
    border: 1px solid #34363B;
    border-radius: 5px;
}
QLabel#ShareSessionState {
    color: #9A9DA4;
    font-size: 11px;
    font-weight: 600;
}
QLabel#ShareSessionState[active="true"] {
    color: #69D49F;
}
QLabel#ShareEmptyState {
    color: #92959C;
    background: #191A1D;
    border: 1px dashed #3A3C42;
    border-radius: 5px;
    padding: 12px;
}
QPushButton#CompactButton {
    min-height: 26px;
    padding: 0 9px;
}
QMenu {
    background: #27292D;
    border: 1px solid #44464C;
    padding: 5px;
}
QMenu::item {
    padding: 7px 20px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #3A3C42;
}
QPushButton#DangerButton {
    color: #FF7B72;
}
QPushButton#DangerButton:hover {
    background: #3C1E23;
    border-color: #6E2C34;
}
QPushButton#NavButton {
    min-height: 34px;
    padding: 0 10px;
    text-align: left;
    color: #B1B3B8;
    border: 0;
    border-radius: 5px;
    background: transparent;
    font-weight: 520;
}
QPushButton#NavButton:hover {
    color: #F5F5F7;
    background: #292B2F;
}
QPushButton#NavButton:checked {
    color: #FFFFFF;
    background: #303238;
}
QPushButton#LinkButton {
    color: #6DB2FF;
    background: transparent;
    border: 0;
    padding: 0 4px;
    text-align: left;
}
QPushButton#LinkButton:hover {
    color: #79C0FF;
    text-decoration: underline;
}
QLineEdit, QSpinBox, QComboBox {
    min-height: 32px;
    padding: 0 8px;
    border-radius: 5px;
    border: 1px solid #3B3D42;
    background: #111214;
    selection-background-color: #0A84FF;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
    border-color: #0A84FF;
}
QComboBox::drop-down {
    border: 0;
    width: 28px;
}
QComboBox QAbstractItemView {
    background: #27292D;
    border: 1px solid #44464C;
    selection-background-color: #3A3C42;
    outline: 0;
}
QCheckBox {
    spacing: 9px;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
}
QScrollBar:vertical {
    width: 10px;
    background: transparent;
}
QScrollBar::handle:vertical {
    min-height: 30px;
    background: #44474D;
    border-radius: 5px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QTextEdit {
    background: #111214;
    border: 1px solid #383A3F;
    border-radius: 5px;
    font-family: "SF Mono", Menlo, monospace;
    font-size: 12px;
    color: #C9D1D9;
    selection-background-color: #264F78;
}
QToolTip {
    background: #2C2E32;
    color: #F5F5F7;
    border: 1px solid #4A4D53;
    padding: 5px;
}
QMessageBox {
    background: #1D1F22;
}
"""
