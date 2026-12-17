"""控制面板。

一块深色玻璃，安静地停在棋盘旁边。
灯说状态，宝石说选点，细线说强弱——看一眼就够，不必读。
"""

from math import pi, sin

from PySide6.QtCore import QPoint, QRect, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient,
    QPainter, QPen, QBrush, QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget,
)

from .engine import GTP_COLS
from . import __version__


# 一小撮颜色，克制地用。
INK      = QColor(17, 20, 26, 247)
EDGE     = QColor(255, 255, 255, 18)
HAIRLINE = QColor(255, 255, 255, 11)
TEXT     = "#ECEFF2"
MUTED    = "#8992A0"
FAINT    = "#59616E"
IDLE     = "#798292"
READY    = "#3DDC97"
ACTIVE   = "#5FAEFF"
GEM      = ["#3DDC97", "#FFC24A", "#5FAEFF"]

MONO = "Consolas"
SANS = "Microsoft YaHei"

WIDTH = 272


def ij_to_gtp(i, j, n=19):
    """把 (列, 行) 译成棋谱坐标，如 (15, 3) → Q16。"""
    if not (0 <= i < n and 0 <= j < n):
        return "—"
    return f"{GTP_COLS[i]}{n - j}"


def elide(text, width, font):
    return QFontMetrics(font).elidedText(text, Qt.ElideRight, max(1, width))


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

    def __init__(self, size=8, parent=None):
        super().__init__(parent)
        self.color = QColor(IDLE)
        self.phase = 0.0
        self.breathe = False
        self.setFixedSize(size + 8, size + 8)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._pulse)

    def set(self, color, breathe=False):
        c = QColor(color)
        if c != self.color or breathe != self.breathe:
            self.color, self.breathe = c, breathe
            # 只有真的在呼吸时才让时钟转，待机时一盏灯不该耗着 CPU。
            if breathe:
                self.timer.start(70)
            else:
                self.timer.stop()
                self.phase = 0.0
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
        self.setFixedSize(17, 17)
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
    """一行推荐：序号、宝石、坐标、胜率，和一根说强弱的细线。"""

    def __init__(self, index, parent=None):
        super().__init__(parent)
        self.index = index
        self.move_text = ""
        self.win_text = ""
        self.strength = 0.0
        self.setFixedHeight(29)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def set_data(self, move, winrate, strength):
        self.move_text, self.win_text = move, winrate
        self.strength = max(0.0, min(1.0, strength))
        self.update()

    def clear(self):
        self.move_text = self.win_text = ""
        self.strength = 0.0
        self.update()

    def paintEvent(self, _):
        if not self.move_text:
            # 空态别留三行黑洞：第一行轻轻说一句，其余留白。
            if self.index == 0:
                p = QPainter(self)
                p.setFont(QFont(SANS, 8))
                p.setPen(QColor(FAINT))
                p.drawText(QRectF(0, 0, self.width(), self.height() - 7),
                           Qt.AlignLeft | Qt.AlignVCenter, "等待落子…")
                p.end()
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        row = h - 7

        p.setFont(QFont(MONO, 8))
        p.setPen(QColor(FAINT))
        p.drawText(QRectF(0, 0, 18, row), Qt.AlignLeft | Qt.AlignVCenter, f"0{self.index + 1}")

        gem = QRect(22, (row - 10) // 2, 10, 10)
        p.setPen(Qt.NoPen)
        p.setBrush(gem_brush(gem, GEM[self.index]))
        p.drawEllipse(gem.adjusted(1, 1, -1, -1))

        p.setFont(QFont(MONO, 12, QFont.Bold))
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(41, 0, 80, row), Qt.AlignLeft | Qt.AlignVCenter, self.move_text)

        p.setFont(QFont(MONO, 9))
        p.setPen(QColor(MUTED))
        p.drawText(QRectF(w - 60, 0, 60, row), Qt.AlignRight | Qt.AlignVCenter, self.win_text)

        # 细条从坐标那一列起，别压在序号和宝石下面
        p.setPen(Qt.NoPen)
        track_x, track_w = 41, w - 41
        p.setBrush(QColor(255, 255, 255, 13))
        p.drawRoundedRect(QRectF(track_x, h - 5, track_w, 2), 1, 1)
        if self.strength > 0:
            c = QColor(GEM[self.index])
            c.setAlpha(205)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(track_x, h - 5, track_w * self.strength, 2), 1, 1)
        p.end()


class Rule(QWidget):
    """一根发丝般的分隔线。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(1)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setPen(Qt.NoPen)
        p.setBrush(HAIRLINE)
        p.drawRect(self.rect())
        p.end()


class ControlPanel(QWidget):
    """面板本体。状态由 advisor 的信号推过来，自己不再开时钟。"""

    def __init__(self, advisor, cfg):
        super().__init__(None)
        self.advisor = advisor
        self.cfg = cfg
        self._drag = None
        self._running = None
        self._disabled = None
        self._settings = QSettings("Stelle888", "fox-ai-marker")
        self.setFocusPolicy(Qt.StrongFocus)

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedWidth(WIDTH)
        self.setFixedHeight(296)

        root = QVBoxLayout(self)
        root.setContentsMargins(17, 14, 17, 13)
        root.setSpacing(0)

        # 标题
        head = QHBoxLayout()
        head.setSpacing(7)
        self.beacon = Beacon(8)
        title = QLabel("野狐 · AI 标注")
        title.setFont(QFont(SANS, 10, QFont.Bold))
        title.setStyleSheet(f"color:{TEXT};")
        ver = QLabel(__version__)
        ver.setFont(QFont(MONO, 8))
        ver.setStyleSheet(f"color:{FAINT};")
        small = (
            "QPushButton{color:#69717E;border:none;background:transparent;font-size:15px;}"
            "QPushButton:hover{color:#ECEFF2;}"
        )
        reset = QPushButton("↻")
        reset.setFixedSize(20, 20)
        reset.setCursor(Qt.PointingHandCursor)
        reset.setToolTip("重新寻找棋盘 (R)")
        reset.setStyleSheet(small)
        reset.clicked.connect(self.advisor.recalibrate)
        close = QPushButton("×")
        close.setFixedSize(20, 20)
        close.setCursor(Qt.PointingHandCursor)
        close.setStyleSheet(small.replace("font-size:15px", "font-size:17px"))
        close.clicked.connect(self._close)
        head.addWidget(Stone())
        head.addWidget(title)
        head.addWidget(ver)
        head.addStretch(1)
        head.addWidget(self.beacon)
        head.addWidget(reset)
        head.addWidget(close)
        root.addLayout(head)

        root.addSpacing(11)
        root.addWidget(Rule())
        root.addSpacing(11)

        # 状态条
        self.status = QLabel("准备好了，点「开始分析」")
        self.status.setFont(QFont(SANS, 9))
        self.status.setStyleSheet(f"color:{MUTED};")
        self.status.setFixedHeight(16)
        root.addWidget(self.status)
        root.addSpacing(10)

        self.btn = QPushButton("开始分析")
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setFixedHeight(39)
        self.btn.setFont(QFont(SANS, 10, QFont.Bold))
        self.btn.clicked.connect(self._toggle)
        root.addWidget(self.btn)

        root.addSpacing(14)
        cap = QHBoxLayout()
        cap.setSpacing(8)
        label = QLabel("推荐")
        label.setFont(QFont(SANS, 8))
        label.setStyleSheet(f"color:{FAINT};")
        self.turn = QLabel("")
        self.turn.setFont(QFont(SANS, 8))
        self.turn.setStyleSheet(f"color:{MUTED};")
        cap.addWidget(label)
        cap.addWidget(Rule(), 1)
        cap.addWidget(self.turn)
        root.addLayout(cap)
        root.addSpacing(5)
        self.rows = [Choice(k) for k in range(3)]
        for row in self.rows:
            root.addWidget(row)

        root.addStretch(1)
        root.addSpacing(6)
        root.addWidget(Rule())
        root.addSpacing(7)
        self.foot = QLabel("引擎加载中…")
        self.foot.setFont(QFont(MONO, 8))
        self.foot.setStyleSheet(f"color:{FAINT};")
        self.foot.setFixedHeight(13)
        root.addWidget(self.foot)

        self._button_style(False, False)
        self.advisor.stateChanged.connect(self.refresh)
        self.refresh()
        self._restore_pos()

    # ---- 外观 ----
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self.rect().adjusted(1, 1, -1, -1)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(INK))
        p.drawRoundedRect(r, 16, 16)
        # 上缘一层几乎看不见的环境光，给玻璃一点厚度
        glow = QLinearGradient(r.left(), r.top(), r.left(), r.top() + 96)
        glow.setColorAt(0.0, QColor(255, 255, 255, 11))
        glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(glow)
        p.drawRoundedRect(r, 16, 16)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(EDGE, 1))
        p.drawRoundedRect(r, 16, 16)
        # 顶边一线高光，让玻璃有个来处
        g = QLinearGradient(r.left(), r.top(), r.right(), r.top())
        g.setColorAt(0.0, QColor(255, 255, 255, 0))
        g.setColorAt(0.5, QColor(255, 255, 255, 34))
        g.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(QBrush(g), 1))
        p.drawLine(r.left() + 18, r.top() + 1, r.right() - 18, r.top() + 1)
        # 底边一线收口，让玻璃有个落脚处
        b = QLinearGradient(r.left(), r.bottom(), r.right(), r.bottom())
        b.setColorAt(0.0, QColor(0, 0, 0, 0))
        b.setColorAt(0.5, QColor(0, 0, 0, 70))
        b.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(QPen(QBrush(b), 1))
        p.drawLine(r.left() + 18, r.bottom() - 1, r.right() - 18, r.bottom() - 1)
        p.end()

    def _button_style(self, running, disabled=False):
        if disabled:
            css = (
                "QPushButton{color:#7A828F;border:1px solid #363C46;border-radius:9px;"
                "background:#232830;}"
            )
        elif running:
            css = (
                "QPushButton{color:#FFE9E6;border:1px solid #C25A52;border-radius:9px;"
                "background:#B8524B;}"
                "QPushButton:hover{background:#C66159;}"
                "QPushButton:pressed{background:#9E443E;}"
            )
        else:
            css = (
                "QPushButton{color:#04271C;border:1px solid #2FD18D;border-radius:9px;"
                "background:#39D697;}"
                "QPushButton:hover{background:#52E3A8;}"
                "QPushButton:pressed{background:#2CBE80;}"
            )
        self.btn.setStyleSheet(css)

    # ---- 交互 ----
    def _restore_pos(self):
        saved = self._settings.value("panel/pos")
        scr = QGuiApplication.primaryScreen().availableGeometry()
        if isinstance(saved, QPoint):
            x = max(scr.left(), min(saved.x(), scr.right() - self.width()))
            y = max(scr.top(), min(saved.y(), scr.bottom() - self.height()))
            self.move(x, y)
        else:
            self.move(scr.right() - self.width() - 24, scr.top() + 24)

    def _toggle(self):
        if self.advisor.running:
            self.advisor.stop_analysis("已停止")
        else:
            self.advisor.start_analysis()
        self.refresh()

    def _close(self):
        self._settings.setValue("panel/pos", self.pos())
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

    def keyPressEvent(self, ev):
        k = ev.key()
        if k in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._toggle()
        elif k == Qt.Key_R:
            self.advisor.recalibrate()
        elif k == Qt.Key_Escape:
            self._close()
        else:
            super().keyPressEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._drag = ev.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, ev):
        if self._drag is not None and ev.buttons() & Qt.LeftButton:
            self.move(ev.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, _):
        if self._drag is not None:
            self._settings.setValue("panel/pos", self.pos())
        self._drag = None

    # ---- 刷新 ----
    def refresh(self, s=None):
        s = s or self.advisor.snapshot()
        running, ready = s["running"], s["ready"]

        usable = ready or running
        self.btn.setEnabled(usable)
        text = ("停止分析" if running else "开始分析") if usable else "引擎加载中…"
        if text != self.btn.text():
            self.btn.setText(text)
        if running != self._running or self._disabled != (not usable):
            self._running, self._disabled = running, not usable
            self._button_style(running, not usable)

        if not ready:
            self.beacon.set(IDLE)
        elif running:
            self.beacon.set(ACTIVE, breathe=True)
        else:
            self.beacon.set(READY)
        self.status.setText(elide(s["status"], WIDTH - 34, self.status.font()))

        who = "黑方" if s["player"] == "B" else "白方"
        if self.turn.text() != who:
            self.turn.setText(who)

        cands = s["cands"]
        rates = [float(c[3]) for c in cands if _is_number(c[3])]
        lo, hi = (min(rates), max(rates)) if rates else (0.0, 0.0)
        span = hi - lo
        n = int(self.cfg["board_size"])
        for row, cand in zip(self.rows, cands):
            i, j, _color, label = cand
            v = float(label) if _is_number(label) else lo
            # 只有一个候选（或三点几乎一样强）时，一选就该是满格。
            strength = 1.0 if span < 0.05 else 0.3 + 0.7 * (v - lo) / span
            row.set_data(ij_to_gtp(i, j, n), f"{label}%", strength)
        for row in self.rows[len(cands):]:
            row.clear()

        bits = []
        if ready:
            bits.append("引擎就绪")
        elif s["engine_error"]:
            bits.append(s["engine_error"].splitlines()[0])
        elif s["engine_alive"]:
            bits.append("引擎加载中")
        else:
            bits.append("引擎未运行")
        if s["stones"]:
            bits.append(f"{s['stones']} 子")
        bits.append("空格 开始 · R 重找")
        self.foot.setText(elide(" · ".join(bits), WIDTH - 34, self.foot.font()))


def _is_number(v):
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False
