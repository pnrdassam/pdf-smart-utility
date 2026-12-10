"""Modern professional blue/white/neutral QSS theme for PDF Smart Utility.

Explicitly styles QRadioButton, QCheckBox, QGroupBox, QSpinBox, QPushButton disabled states,
and transparent backgrounds inside white cards so Windows Qt rendering is crisp and consistent.
"""

APP_STYLESHEET = """
QMainWindow {
    background-color: #F1F5F9;
    color: #0F172A;
    font-family: "-apple-system", "SF Pro Text", "Helvetica Neue", "Segoe UI", "Calibri", sans-serif;
    font-size: 13px;
}

QWidget {
    color: #0F172A;
    font-family: "-apple-system", "SF Pro Text", "Helvetica Neue", "Segoe UI", "Calibri", sans-serif;
    font-size: 13px;
}

QStackedWidget > QWidget {
    background-color: #F1F5F9;
}

QLabel, QCheckBox, QRadioButton {
    background-color: transparent;
}

/* Crisp custom RadioButton & CheckBox indicators */
QRadioButton, QCheckBox {
    spacing: 8px;
    padding: 3px 2px;
    color: #1E293B;
}

QRadioButton::indicator {
    width: 14px;
    height: 14px;
    border-radius: 9px;
    border: 2px solid #94A3B8;
    background-color: #FFFFFF;
}

QRadioButton::indicator:hover {
    border-color: #2563EB;
}

QRadioButton::indicator:checked {
    width: 8px;
    height: 8px;
    border: 5px solid #2563EB;
    border-radius: 9px;
    background-color: #FFFFFF;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 2px solid #94A3B8;
    background-color: #FFFFFF;
}

QCheckBox::indicator:hover {
    border-color: #2563EB;
}

QCheckBox::indicator:checked {
    border: 2px solid #2563EB;
    background-color: #2563EB;
}

/* Sidebar */
#Sidebar {
    background-color: #0B1F4D;
    border-right: 1px solid #1E3A8A;
}

#SidebarTitle {
    color: #FFFFFF;
    font-size: 17px;
    font-weight: 700;
    background: transparent;
}

#SidebarSubtitle {
    color: #93C5FD;
    font-size: 11px;
    background: transparent;
}

#DeveloperFooterCard {
    background-color: #112A63;
    border: 1px solid #1E3A8A;
    border-radius: 8px;
    padding: 10px;
}

QPushButton[navButton="true"] {
    background-color: transparent;
    color: #CBD5E1;
    text-align: left;
    padding: 10px 14px;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 7px;
    font-size: 13px;
    font-weight: 500;
}

QPushButton[navButton="true"]:hover {
    background-color: #16306D;
    color: #FFFFFF;
}

QPushButton[navButton="true"][active="true"] {
    background-color: #2563EB;
    color: #FFFFFF;
    border-left: 3px solid #93C5FD;
    font-weight: 700;
}

/* Cards & GroupBoxes */
QFrame[card="true"] {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
}

QGroupBox {
    font-weight: 700;
    font-size: 13px;
    color: #1E3A8A;
    border: 1px solid #DCE3EE;
    border-radius: 10px;
    margin-top: 12px;
    padding: 14px 14px 12px 14px;
    background-color: #FFFFFF;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    top: 2px;
    padding: 0 6px;
    background-color: #FFFFFF;
    border-radius: 4px;
}

QLabel[sectionTitle="true"] {
    font-size: 21px;
    font-weight: 700;
    color: #0F172A;
    background: transparent;
}

QLabel[sectionSubtitle="true"] {
    font-size: 13px;
    color: #64748B;
    background: transparent;
}

QLabel[cardLabel="true"] {
    font-size: 12px;
    font-weight: 600;
    color: #64748B;
    background: transparent;
}

QLabel[cardValue="true"] {
    font-size: 24px;
    font-weight: 700;
    color: #1E3A8A;
    background: transparent;
}

/* Drop Zone */
#DropZone {
    background-color: #EFF6FF;
    border: 2px dashed #3B82F6;
    border-radius: 10px;
}

#DropZone:hover {
    background-color: #DBEAFE;
    border-color: #1D4ED8;
}

/* Preview Card */
#PreviewFrame {
    background-color: #FFFFFF;
    border: 1px solid #DCE3EE;
    border-radius: 10px;
}

#PreviewToolbar {
    background-color: #F8FAFC;
    border-bottom: 1px solid #E2E8F0;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
}

#PreviewCanvasScroll {
    background-color: #E2E8F0;
    border: none;
    border-bottom-left-radius: 10px;
    border-bottom-right-radius: 10px;
}

/* Buttons */
QPushButton {
    background-color: #FFFFFF;
    color: #1E293B;
    border: 1px solid #CBD5E1;
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #F1F5F9;
    border-color: #94A3B8;
}

QPushButton:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
    border: 1px solid #E2E8F0;
}

QPushButton[compact="true"] {
    padding: 3px 6px;
    min-height: 24px;
    font-size: 12px;
    font-weight: 700;
}

QPushButton[primary="true"] {
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}

QPushButton[primary="true"]:hover {
    background-color: #1D4ED8;
}

QPushButton[primary="true"]:disabled {
    background-color: #93C5FD;
    color: #EFF6FF;
    border: none;
}

QPushButton[success="true"] {
    background-color: #16A34A;
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}

QPushButton[success="true"]:hover {
    background-color: #15803D;
}

QPushButton[success="true"]:disabled {
    background-color: #86EFAC;
    color: #F0FDF4;
    border: none;
}

QPushButton[danger="true"] {
    background-color: #DC2626;
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}

QPushButton[danger="true"]:hover {
    background-color: #B91C1C;
}

QPushButton[danger="true"]:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
    border: 1px solid #E2E8F0;
}

/* Inputs */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 5px 10px;
    min-height: 22px;
    color: #0F172A;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1.5px solid #2563EB;
}

QSpinBox::up-button, QSpinBox::down-button {
    width: 20px;
    border-left: 1px solid #E2E8F0;
    background-color: #F8FAFC;
}

QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background-color: #DBEAFE;
}

/* Tables & Lists */
QTableWidget, QListWidget {
    background-color: #FFFFFF;
    border: 1px solid #DCE3EE;
    border-radius: 8px;
    gridline-color: #E2E8F0;
    selection-background-color: #DBEAFE;
    selection-color: #0F172A;
    alternate-background-color: #F8FAFC;
}

QHeaderView::section {
    background-color: #1E3A8A;
    color: #FFFFFF;
    padding: 7px 10px;
    border: none;
    border-right: 1px solid #3B82F6;
    font-weight: 600;
}

/* Progress Bar */
QProgressBar {
    background-color: #E2E8F0;
    border: none;
    border-radius: 7px;
    height: 16px;
    text-align: center;
    color: #0F172A;
    font-size: 11px;
    font-weight: 700;
}

QProgressBar::chunk {
    background-color: #2563EB;
    border-radius: 7px;
}

/* Tabs */
QTabWidget::pane {
    border: 1px solid #DCE3EE;
    border-radius: 8px;
    background-color: #FFFFFF;
}

QTabBar::tab {
    background-color: #E2E8F0;
    color: #334155;
    padding: 8px 16px;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    margin-right: 4px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #2563EB;
    color: #FFFFFF;
}

QSplitter::handle {
    background-color: #E2E8F0;
    width: 4px;
}

QSplitter::handle:hover {
    background-color: #93C5FD;
}

QStatusBar {
    background-color: #FFFFFF;
    border-top: 1px solid #E2E8F0;
    color: #475569;
    font-size: 12px;
}
"""
