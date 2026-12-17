"""Common Qt application, operator window and retained plot primitives."""

import sys
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QListView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .version import VERSION_STRING

ASSETS = Path(__file__).parent / "assets"
STYLE = """
QMainWindow,QDialog,QWidget#workspace {background:#f4f7fb;color:#243954;}
QLabel {color:#243954;}
QGroupBox {background:white;border:1px solid #d7e2ef;border-radius:8px;margin-top:12px;padding:12px;}
QGroupBox::title {subcontrol-origin:margin;left:12px;padding:0 4px;color:#344e6d;}
QPushButton,QComboBox,QSpinBox,QDoubleSpinBox,QLineEdit {border:1px solid #cbd9e8;border-radius:6px;padding:5px 10px;background:white;color:#243954;}
QPushButton:hover,QComboBox:hover {background:#eaf1f8;}
QPushButton:disabled {color:#75869a;background:#eff2f6;}
QAbstractItemView,QPlainTextEdit {background:white;color:#243954;border:1px solid #d7e2ef;border-radius:6px;selection-background-color:#dcecff;selection-color:#143f6d;}
QScrollArea {border:0;background:transparent;}
"""


def application():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    if not app.property("bciTheme"):
        app.setStyle("Fusion")
        family = "Noto Sans CJK SC"
        index = QFontDatabase.addApplicationFont(str(ASSETS / "NotoSansCJKsc-Regular.otf"))
        if index < 0 or family not in QFontDatabase.applicationFontFamilies(index):
            raise RuntimeError(f"Cannot register packaged font: {family}")
        font = app.font()
        font.setFamilies([family])
        app.setFont(font)
        arrow = (ASSETS / 'dropdown-chevron.svg').as_posix()
        app.setStyleSheet(STYLE + f'''
            QComboBox {{padding-right:24px;}}
            QComboBox::drop-down {{subcontrol-origin:border;subcontrol-position:center right;width:23px;border:0;}}
            QComboBox::down-arrow {{image:url("{arrow}");width:12px;height:8px;}}
        ''')
        app.setProperty("bciTheme", True)
    return app


def key_name(event):
    keys = {
        Qt.Key.Key_Left: "Left",
        Qt.Key.Key_Right: "Right",
        Qt.Key.Key_Up: "Up",
        Qt.Key.Key_Down: "Down",
        Qt.Key.Key_Escape: "Escape",
        Qt.Key.Key_Space: "space",
    }
    return keys.get(event.key(), event.text().lower())


class RoundedComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        view = QListView()
        self.setView(view)
        popup = view.window()
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        popup.setFrameShape(QFrame.Shape.NoFrame)
        popup.setStyleSheet('QFrame {background:transparent;border:0;}')
        view.setStyleSheet('''
            QListView {background:white;color:#243954;border:1px solid #cbd9e8;border-radius:6px;padding:4px;outline:0;}
            QListView::item {padding:4px 8px;border-radius:4px;}
            QListView::item:selected {background:#d5efeb;color:#104b53;}
        ''')
        view.viewport().setAutoFillBackground(False)


class PassiveScrollArea(QScrollArea):
    """Scroll area that yields keyboard events to the parent Window when active."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def keyPressEvent(self, event):
        win = self.window()
        if getattr(win, "on_press", None) is not None:
            event.ignore()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        win = self.window()
        if getattr(win, "on_release", None) is not None:
            event.ignore()
            return
        super().keyReleaseEvent(event)


class Window(QMainWindow):
    def __init__(self, title):
        super().__init__()
        self.on_press = self.on_release = self.on_close = self.on_blur = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setWindowTitle(f"{title} · v{VERSION_STRING}")
        self.setWindowIcon(QIcon(str(ASSETS / "active-intelligence-mark@2x.png")))
        workspace = QWidget()
        workspace.setObjectName("workspace")
        self.setCentralWidget(workspace)
        layout = QVBoxLayout(workspace)
        layout.setContentsMargins(16, 12, 16, 12)
        self.header = QHBoxLayout()
        layout.addLayout(self.header)
        self.logo = logo = QLabel()
        pix = QPixmap(str(ASSETS / "active-intelligence-lockup.png"))
        ratio = self.devicePixelRatioF()
        pix = pix.scaledToHeight(round(36 * ratio), Qt.TransformationMode.SmoothTransformation)
        pix.setDevicePixelRatio(ratio)
        logo.setPixmap(pix)
        self.header.addWidget(logo)
        self.heading = QLabel(title)
        self.heading.setStyleSheet("font-size:18pt;font-weight:600;")
        self.header.addWidget(self.heading)
        self.version_label = QLabel(f"v{VERSION_STRING}")
        self.header.addWidget(self.version_label)
        self.header.addStretch()
        scroll = PassiveScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        content = QWidget()
        content.setObjectName("workspace")
        scroll.setWidget(content)
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(0, 4, 0, 4)
        self.status = QLabel()
        layout.addWidget(self.status)
        QApplication.instance().applicationStateChanged.connect(self._activation)

    def _activation(self, state):
        if state != Qt.ApplicationState.ApplicationActive and self.on_blur:
            self.on_blur()

    def keyPressEvent(self, event):
        if self.on_press:
            if not event.isAutoRepeat():
                self.on_press(
                    SimpleNamespace(
                        keysym=key_name(event), keycode=event.nativeScanCode() or event.key()
                    )
                )
            event.accept()
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self.on_release:
            if not event.isAutoRepeat():
                self.on_release(
                    SimpleNamespace(
                        keysym=key_name(event), keycode=event.nativeScanCode() or event.key()
                    )
                )
            event.accept()
        else:
            super().keyReleaseEvent(event)

    def closeEvent(self, event):
        if self.on_close:
            event.ignore()
            self.on_close()
        else:
            event.accept()


def group(layout, title):
    box = QGroupBox(title)
    layout.addWidget(box)
    return QVBoxLayout(box)


class Plot(QWidget):
    """Keep controller coordinates independent of the display device pixel ratio."""

    def __init__(self, width, height, background="#f7f8fa"):
        super().__init__()
        self.setFixedSize(width, height)
        self.background = background
        self.items = []
        self.pointer = {}

    def _add(self, kind, points, options):
        item = [kind, points, options]
        self.items.append(item)
        self.update()
        return len(self.items) - 1

    def create_rectangle(self, *points, **kw):
        return self._add("rect", points, kw)

    def create_oval(self, *points, **kw):
        return self._add("oval", points, kw)

    def create_text(self, *points, **kw):
        return self._add("text", points, kw)

    def create_line(self, *points, **kw):
        return self._add("line", points, kw)

    def delete(self, tag):
        if tag == "all":
            self.items.clear()
            self.update()

    def winfo_width(self):
        return self.width()

    def winfo_height(self):
        return self.height()

    def coords(self, item, *points):
        self.items[item][1] = points
        self.update()

    def itemconfigure(self, item, **options):
        self.items[item][2].update(options)
        self.update()

    def configure(self, *, state, background):
        self.background = background
        self.setEnabled(state != "disabled")
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(self.background))
        for kind, pts, o in self.items:
            if o.get("state") == "hidden":
                continue
            color = o.get("fill", "#243954" if kind in ("line", "text") else "")
            edge = o.get("outline", "#243954") if kind in ("rect", "oval", "roundrect") else color
            pen = QPen(QColor(edge or "transparent"), o.get("width", 1))
            if o.get("dash"):
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(QColor(color or "transparent"))
            if kind == "text":
                f = self.font()
                spec = o.get("font")
                if spec:
                    f.setPixelSize(abs(spec[1])) if spec[1] < 0 else f.setPointSize(spec[1])
                    f.setBold("bold" in spec)
                p.setFont(f)
                txt = o.get("text", "")
                fm = p.fontMetrics()
                anchor = o.get("anchor", "center")
                x, y = pts
                lines = txt.split('\n')
                widths = [fm.horizontalAdvance(line) for line in lines]
                width, height = max(widths), len(lines) * fm.height()
                left = x if anchor in ('w', 'nw', 'sw') else x - width if anchor in ('e', 'ne', 'se') else x - width / 2
                top = y if anchor in ('n', 'nw', 'ne') else y - height if anchor in ('s', 'sw', 'se') else y - height / 2
                justify = o.get('justify', 'left')
                for i, (line, advance) in enumerate(zip(lines, widths)):
                    remaining = width - advance
                    dx = remaining / 2 if justify == 'center' else remaining if justify == 'right' else 0
                    p.drawText(
                        QPointF(left + dx, top + fm.ascent() + i * fm.height()),
                        line,
                    )
            elif kind == "line":
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in zip(pts[::2], pts[1::2])]))
            else:
                rect = QRectF(QPointF(*pts[:2]), QPointF(*pts[2:])).normalized()
                if kind == 'roundrect':
                    p.drawRoundedRect(rect,o['radius'],o['radius'])
                else:
                    (p.drawRect if kind == "rect" else p.drawEllipse)(rect)
        p.end()

    def _mouse(self, kind, e, button):
        cb = self.pointer.get((kind, button))
        pos = e.position()
        if cb:
            cb(SimpleNamespace(x=pos.x(), y=pos.y()))

    def mousePressEvent(self, e):
        self._mouse("press", e, e.button())

    def mouseReleaseEvent(self, e):
        self._mouse("release", e, e.button())

    def mouseMoveEvent(self, e):
        self._mouse("move", e, e.buttons())
