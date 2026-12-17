"""棋盘上的标注层。

一层透明、置顶、鼠标穿透的窗，轻轻贴在野狐棋盘上。
它从不拦截你的手——你照常落子，它只安静地把 AI 的想法
画成几颗会呼吸的星点。
"""

import ctypes
import ctypes.wintypes as wt

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

user32 = ctypes.windll.user32
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TRANSPARENT = 0x00000020


class BoardOverlay(QWidget):
    def __init__(self, cfg):
        super().__init__(None)
        self.cfg = cfg
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
            | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.phys_rect = None       # 野狐窗口的物理矩形 (l, t, r, b)
        self.grid = None            # (x0, y0, sx, sy)，整窗截图坐标系
        self.candidates = []        # [(i, j, color, label)]
        self.status_text = ""
        self.show_status = bool(cfg["show_winrate_text"])

        # 用 win32 摆位，绕开 Qt 的 DPI 换算；定时再钉一遍置顶。
        self.follow = QTimer(self)
        self.follow.setInterval(500)
        self.follow.timeout.connect(self._keep_top)
        self.follow.start()

    # ---- 几何 ----
    def _dpr(self):
        from PySide6.QtGui import QGuiApplication
        win = self.windowHandle()
        if win is not None and win.screen() is not None:
            d = win.screen().devicePixelRatio()
            if d:
                return float(d)
        scr = QGuiApplication.primaryScreen()
        return float(scr.devicePixelRatio()) if scr else 1.0

    def place(self, phys_rect):
        if not phys_rect:
            self.hide()
            return
        self.phys_rect = tuple(int(v) for v in phys_rect)
        l, t, r, b = self.phys_rect
        w, h = r - l, b - t
        if w <= 0 or h <= 0:
            return
        if not self.isVisible():
            self.show()
        dpr = self._dpr()
        target = tuple(int(round(v / dpr)) for v in (l, t, w, h))
        if self.geometry().getRect() != target:
            self.setGeometry(*target)
            self.update()
        self._fit_physical(l, t, w, h)
        self.raise_()
        hwnd = int(self.winId())
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        want = ex | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT
        if ex != want:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, want)

    def _fit_physical(self, _l, _t, w, _h):
        """多屏缩放不一致时，Qt 用的 dpr 未必等于我们猜的那个。
        读一次原生窗口的真实矩形，按实测比例把几何钉准（一次就收敛）。
        """
        r = wt.RECT()
        if not user32.GetWindowRect(int(self.winId()), ctypes.byref(r)):
            return
        got = r.right - r.left
        if got <= 0 or abs(got - w) <= 2:
            return
        k = got / float(w)
        if not 0.5 < k < 2.0:
            return
        g = self.geometry().getRect()
        self.setGeometry(g[0], g[1], int(round(g[2] / k)), int(round(g[3] / k)))
        self.update()

    def _keep_top(self):
        if self.isVisible() and self.phys_rect:
            self.place(self.phys_rect)

    def _scale(self):
        if not self.phys_rect:
            return 1.0
        return self.width() / float(max(1, self.phys_rect[2] - self.phys_rect[0]))

    def _footprint(self, cands, grid):
        """星点（含光晕）覆盖的矩形，只重绘这一小块。"""
        if not grid or not cands:
            return None
        x0, y0, sx, sy = grid
        s = self._scale()
        r = min(sx, sy) * float(self.cfg["dot_radius_ratio"]) * s * 1.8 + 5
        area = None
        for i, j, _, _ in cands:
            box = QRect(
                int((x0 + i * sx) * s - r), int((y0 + j * sy) * s - r),
                int(r * 2) + 1, int(r * 2) + 1,
            )
            area = box if area is None else area.united(box)
        return area

    def set_state(self, grid, candidates, status_text=""):
        # 从后台切回来时把标注层请回来（内容没变也要露面）。
        if not self.isVisible() and self.phys_rect:
            self.place(self.phys_rect)
        cands = list(candidates or [])
        if self.grid == grid and self.candidates == cands and self.status_text == status_text:
            return
        old = self._footprint(self.candidates, self.grid)
        new = self._footprint(cands, grid)
        same_grid = self.grid == grid
        self.grid, self.candidates, self.status_text = grid, cands, status_text
        if not same_grid or old is None or new is None:
            self.update()
        else:
            self.update(old.united(new))

    def clear_points(self):
        self.candidates = []
        self.update()

    # ---- 绘制 ----
    def paintEvent(self, _):
        if not self.grid or not self.phys_rect:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        s = self._scale()
        x0, y0, sx, sy = self.grid
        alpha = int(self.cfg["dot_alpha"])

        for k, (i, j, color, label) in enumerate(self.candidates):
            self._draw_star(
                p, (x0 + i * sx) * s, (y0 + j * sy) * s,
                min(sx, sy) * float(self.cfg["dot_radius_ratio"]) * s,
                QColor(color), alpha, k == 0, label,
            )
        if self.status_text:
            self._draw_status(p, s)
        p.end()

    def _draw_star(self, p, cx, cy, rad, base, alpha, primary, label):
        center = QPointF(cx, cy)

        # 柔光：让星点从任何底色上浮起来，却不像贴纸。
        halo = QColor(base)
        halo.setAlpha(30 if primary else 22)
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(center, rad * 1.6, rad * 1.6)

        # 星体：中心亮、边缘沉，像一颗小珠子。
        grad = QRadialGradient(cx - rad * 0.3, cy - rad * 0.35, rad * 1.3)
        c0 = QColor(base); c0.setAlpha(min(255, alpha + 30))
        c1 = QColor(base); c1.setAlpha(max(70, int(alpha * 0.9)))
        c2 = QColor(base); c2.setAlpha(max(45, int(alpha * 0.55)))
        grad.setColorAt(0.0, c0)
        grad.setColorAt(0.6, c1)
        grad.setColorAt(1.0, c2)
        p.setBrush(grad)
        p.setPen(QPen(QColor(255, 255, 255, 235), max(1.2, 1.5 * self._scale())))
        p.drawEllipse(center, rad, rad)

        # 一选多一圈细环，层级一眼分明。
        if primary:
            ring = QColor(base)
            ring.setAlpha(150)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(ring, max(1.0, 1.2 * self._scale())))
            p.drawEllipse(center, rad * 1.26, rad * 1.26)

        # 胜率数字：白字黑边，压得住任何底色。
        if label and self.show_status:
            f = QFont("Consolas", 1)
            f.setBold(True)
            f.setPixelSize(max(9, int(rad * 0.56)))
            p.setFont(f)
            box = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 170)))
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                p.drawText(box.translated(dx, dy), Qt.AlignCenter, label)
            p.setPen(QPen(QColor(255, 255, 255, 248)))
            p.drawText(box, Qt.AlignCenter, label)

    def _draw_status(self, p, s):
        f = QFont("Microsoft YaHei", max(7, int(12 * s)))
        p.setFont(f)
        p.setBrush(Qt.NoBrush)
        box = QRectF(9 * s, 5 * s, self.width() - 18 * s, 20 * s)
        p.setPen(QPen(QColor(0, 0, 0, 120)))
        p.drawText(box.translated(1, 1), Qt.AlignLeft | Qt.AlignVCenter, self.status_text)
        p.setPen(QPen(QColor(255, 255, 255, 205)))
        p.drawText(box, Qt.AlignLeft | Qt.AlignVCenter, self.status_text)
