"""控制面板。

漂浮在棋盘一角的小小仪表盘：不喧哗，只看一眼就懂。
深色玻璃、柔和的呼吸灯、三颗宝石般的选择点——
所有的修饰都为了让信息更轻，而不是更重。
"""

from math import sin, pi

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QBrush, QRadialGradient
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget,
)

from .engine import GTP_COLS


# 调色板：一小撮颜色，克制地用。
INK      = QColor(18, 21, 27, 246)   # 墨色玻璃
HAIRLINE = QColor(255, 255, 255, 16) # 发丝般的描边
TEXT     = "#ECEFF2"
MUTED    = "#8992A0"
FAINT    = "#5B6472"
IDLE     = "#798292"
READY    = "#3DDC97"
ACTIVE   = "#5FAEFF"
GEM      = ["#3DDC97", "#FFC24A", "#5FAEFF"]

MONO = "Consolas"
SANS = "Microsoft YaHei"


def ij_to_gtp(i, j, n=19):
    """把 (列, 行) 译成棋谱坐标，如 (15, 3) → Q16。"""
    if not (0 <= i < n and 0 <= j < n):
        return "—"
    return f"{GTP_COLS[i]}{n - j}"


def gem_brush(rect, color):
    """一颗带高光的宝石球：顶部偏亮，底部沉下去。"""
    g = QRadialGradient(
        rect.center().x() - rect.width() * 0.22,
        rect.top() + rect.height() * 0.18,
        rect.width() * 0.95,
    )
    c = QColor(color)
    g.setColorAt(0.0, QColor(255, 255, 255, 235))
    g.setColorAt(0.28, c.lighter(135))
    g.setColorAt(0.75, c)
    g.setColorAt(1.0, c.darker(160))
    return QBrush(g)


class Beacon(QWidget):
    """状态灯：待机时安静，运行时缓缓呼吸。"""

    def __init__(self, size=9, parent=None):
        super().__init__(parent)
        self.color = QColor(IDLE)
        self.phase = 0.0
        self.breathe = False
        self.setFixedSize(size + 8, size + 8)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._pulse)
        self.timer.start(70)

    def set(self, color, breathe=False):
        c = QColor(color)
        if c != self.color or breathe != self.breathe:
            self.color, self.breathe = c, breathe
            self.update()

    def _pulse(self):
        if self.breathe:
            self.phase = (self.phase + 0.09) % (2 * pi)
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        center = QPoint(self.width() // 2, self.height() // 2)
        base = min(self.width(), self.height()) / 2 - 4
        glow = 0.5 + 0.5 * sin(self.phase) if self.breathe else 0.0
        halo = QColor(self.color)
        halo.setAlpha(int(28 + 46 * glow))
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(center, base + 3 + 3 * glow, base + 3 + 3 * glow)
        p.setBrush(self.color)
        p.drawEllipse(center, base, base)
        p.end()


class Stone(QWidget):
    """标题旁的一枚棋子：半黑半白，像棋盘本身。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self.rect().adjusted(1, 1, -1, -1)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(28, 32, 39))
        p.drawEllipse(r)
        p.setBrush(QColor(238, 241, 244))
        p.drawChord(r, 90 * 16, 180 * 16)
        p.end()


class Choice(QWidget):
    """一行推荐：宝石点 + 坐标 + 胜率。"""

    def __init__(self, index, parent=None):
        super().__init__(parent)
        self.index = index
        self.visible = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 1, 0, 1)
        lay.setSpacing(9)
        self.gem = QWidget(self)
        self.gem.setFixedSize(10, 10)
        self.gem.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.gem.paintEvent = self._paint_gem
        self.move = QLabel("")
        self.move.setFont(QFont(MONO, 12, QFont.Bold))
        self.move.setStyleSheet(f"color:{TEXT};")
        self.win = QLabel("")
        self.win.setFont(QFont(MONO, 9))
        self.win.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.win.setStyleSheet(f"color:{MUTED};")
        lay.addWidget(self.gem)
        lay.addWidget(self.move)
        lay.addStretch(1)
        lay.addWidget(self.win)
        self.clear()

    def _paint_gem(self, _):
        p = QPainter(self.gem)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(gem_brush(self.gem.rect(), GEM[self.index]))
        p.drawEllipse(self.gem.rect().adjusted(1, 1, -1, -1))
        p.end()

    def set_data(self, move, winrate):
        self.visible = True
        self.gem.show()
        self.move.setText(move)
        self.win.setText(winrate)
        self.gem.update()

    def clear(self):
        self.visible = False
        self.gem.hide()
        self.move.setText("")
        self.win.setText("")


class ControlPanel(QWidget):
    """漂浮面板本体。"""

    def __init__(self, advisor, cfg):
        super().__init__(None)
        self.advisor = advisor
        self.cfg = cfg
        self._drag = None
        self._running = None

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedWidth(258)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 15, 18, 15)
        root.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.beacon = Beacon(9)
        title = QLabel("野狐 · AI 标注")
        title.setFont(QFont(SANS, 10, QFont.Bold))
        title.setStyleSheet(f"color:{TEXT};")
        small = (
            "QPushButton{color:#69717E;border:none;background:transparent;font-size:15px;}"
            "QPushButton:hover{color:#ECEFF2;}"
        )
        reset = QPushButton("↻")
        reset.setFixedSize(22, 22)
        reset.setCursor(Qt.PointingHandCursor)
        reset.setToolTip("重新寻找棋盘")
        reset.setStyleSheet(small)
        reset.clicked.connect(self.advisor.recalibrate)
        close = QPushButton("×")
        close.setFixedSize(22, 22)
        close.setCursor(Qt.PointingHandCursor)
        close.setStyleSheet(small.replace("font-size:15px", "font-size:17px"))
        close.clicked.connect(self._close)
        head.addWidget(Stone())
        head.addWidget(self.beacon)
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(reset)
        head.addWidget(close)
        root.addLayout(head)

        root.addSpacing(15)

        self.btn = QPushButton("开始分析")
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setFixedHeight(42)
        self.btn.setFont(QFont(SANS, 10, QFont.Bold))
        self.btn.clicked.connect(self._toggle)
        root.addWidget(self.btn)

        root.addSpacing(12)

        self.status = QLabel("准备好了，点「开始分析」")
        self.status.setStyleSheet(f"color:{MUTED};font-size:11px;")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(30)
        self.status.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        root.addWidget(self.status)

        root.addSpacing(8)

        cap = QLabel("推荐")
        cap.setFont(QFont(SANS, 9))
        cap.setStyleSheet(f"color:{FAINT};")
        root.addWidget(cap)
        root.addSpacing(4)
        self.rows = [Choice(k) for k in range(3)]
        for row in self.rows:
            row.setFixedHeight(22)
            root.addWidget(row)

        root.addSpacing(9)

        self.foot = QLabel("引擎加载中…")
        self.foot.setStyleSheet(f"color:{FAINT};font-size:9px;")
        root.addWidget(self.foot)

        self._button_style(False)
        self.tick = QTimer(self)
        self.tick.setInterval(320)
        self.tick.timeout.connect(self.refresh)
        self.tick.start()
        self.adjustSize()

    # ---- 外观 ----
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self.rect().adjusted(1, 1, -1, -1)
        p.setBrush(QBrush(INK))
        p.setPen(QPen(HAIRLINE, 1))
        p.drawRoundedRect(r, 15, 15)
        p.end()

    def _button_style(self, running):
        if running:
            css = (
                "QPushButton{color:#FFE9E6;border:1px solid #C25A52;border-radius:10px;"
                "background:#B8524B;}"
                "QPushButton:hover{background:#C66159;}"
                "QPushButton:pressed{background:#9E443E;}"
            )
        else:
            css = (
                "QPushButton{color:#04271C;border:1px solid #2FD18D;border-radius:10px;"
                "background:#39D697;}"
                "QPushButton:hover{background:#52E3A8;}"
                "QPushButton:pressed{background:#2CBE80;}"
            )
        self.btn.setStyleSheet(css)

    # ---- 交互 ----
    def _toggle(self):
        if self.advisor.running:
            self.advisor.stop_analysis("已停止")
        else:
            self.advisor.start_analysis()
        self.refresh()

    def _close(self):
        self.advisor.shutdown()
        self.close()
        app = QApplication.instance()
        if app:
            app.quit()

    def _open_log(self):
        import os
        try:
            os.startfile(self.advisor._log_path)
        except Exception:
            pass

    def contextMenuEvent(self, ev):
        menu = QMenu(self)
        menu.addAction("重新寻找棋盘", self.advisor.recalibrate)
        menu.addAction("打开日志", self._open_log)
        menu.addSeparator()
        menu.addAction("退出", self._close)
        menu.exec(ev.globalPos())

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._drag = ev.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, ev):
        if self._drag is not None and ev.buttons() & Qt.LeftButton:
            self.move(ev.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, _):
        self._drag = None

    # ---- 刷新 ----
    def refresh(self):
        s = self.advisor.snapshot()
        running = s["running"]
        if running != self._running:
            self._running = running
            self.btn.setText("停止分析" if running else "开始分析")
            self._button_style(running)

        if not s["ready"]:
            self.beacon.set(IDLE)
        elif running:
            self.beacon.set(ACTIVE, breathe=True)
        else:
            self.beacon.set(READY)
        self.status.setText(s["status"])

        n = int(self.cfg["board_size"])
        for row, cand in zip(self.rows, s["cands"]):
            i, j, _color, label = cand
            row.set_data(ij_to_gtp(i, j, n), f"{label}%")
        for row in self.rows[len(s["cands"]):]:
            row.clear()

        bits = []
        if s["ready"]:
            bits.append("引擎就绪")
        elif s["engine_error"]:
            err = s["engine_error"].splitlines()[0][:46]
            bits.append(err + ("…" if len(s["engine_error"]) > 46 else ""))
        elif s["engine_alive"]:
            bits.append("引擎加载中")
        else:
            bits.append("引擎未运行")
        if s["stones"]:
            bits.append(f"盘上 {s['stones']} 子")
        if s["visits"]:
            bits.append(f"{s['visits']} visits")
        self.foot.setText(" · ".join(bits))
        self.adjustSize()
