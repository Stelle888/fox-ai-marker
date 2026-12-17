"""一帧一帧地看棋盘，一手一问地求答案。

程序有三条线，各管各的：
    看 —— 截图、认棋盘、读出黑白子；
    问 —— 一手棋只发一个请求，局面不动就绝不重问；
    画 —— 等答案稳了，才把星点落到棋盘上。

窗口的事在主线程，引擎的事在它自己的线程。互不打扰。
"""

import os
import time

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

from . import winfox
from .boardreader import read_board, shift_reading
from .engine import KataGoEngine
from .overlay import BoardOverlay


def choose_candidates(cands, limit, gap1, gap2):
    """候选已按优劣排好。差距大的，就只留最好的那个。"""
    if not cands:
        return []
    chosen = [cands[0]]
    if limit >= 2 and len(cands) >= 2 and (cands[0].winrate - cands[1].winrate) * 100 < gap1:
        chosen.append(cands[1])
    if limit >= 3 and len(chosen) == 2 and len(cands) >= 3 and (cands[1].winrate - cands[2].winrate) * 100 < gap2:
        chosen.append(cands[2])
    return chosen


class FoxAdvisor(QObject):
    """窗口的事在这里，引擎的事在它自己的线程。状态变了就发一个信号。"""

    stateChanged = Signal(object)

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.overlay = BoardOverlay(cfg)
        self.engine = KataGoEngine(cfg, log=self._log)

        self.hwnd = None
        self.phys_rect = None
        self.running = False
        self._panel_hwnd = 0
        self._rect_hint = None
        self._grid = None

        self.stones = None
        self._shape = None          # 只看"哪里落了子"，颜色会抖
        self._colors = None
        self._last_color = 0
        self._pending = None        # 悬停预览：等 200ms 再认
        self._pending_t = 0.0
        self._reject = None         # 大厅误识别：连续 8 帧才认
        self._reject_n = 0

        self._rid = None            # 当前这一手的请求 id
        self._analyzed = None       # 已经问过哪个局面
        self._broken = 0            # 连续出错的帧数
        self._final = False
        self._shown = None          # 已经画过的 (局面, 点位)
        self._settle = None         # 连续几次给出同一组点
        self._settle_n = 0
        self._cands = []

        self.status = "启动中"
        self.engine_msg = ""
        self._stopping = False
        self._last_restart = 0.0
        self._board_lost = None
        self._fps_at = time.time()
        self._frames = 0
        self._fps = 0.0
        self._hits = 0
        self._misses = 0
        self._last_state = None

        self._log_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fox-ai.log"
        )
        self.timer = QTimer(self)
        self.timer.setInterval(int(cfg["capture_interval_ms"]))
        self.timer.timeout.connect(self.tick)

    # ---- 日志 ----
    def _log(self, *parts):
        msg = " ".join(str(x) for x in parts)
        self.engine_msg = msg[:200]
        print("[engine]", msg, flush=True)

    def _trace(self, msg):
        try:
            stamp = time.strftime("%H:%M:%S")
            with open(self._log_path, "a", encoding="utf-8") as f:
                for line in str(msg).rstrip().splitlines() or [""]:
                    f.write(f"{stamp} {line}\n")
        except Exception:
            pass

    # ---- 生命周期 ----
    def start(self):
        ok = self.engine.start()
        self.status = ("准备好了，点「开始分析」" if ok
                       else "引擎启动失败：" + self.engine.last_error)
        self.timer.start()

    def shutdown(self):
        self._stopping = True
        self.running = False
        self.timer.stop()
        self.overlay.hide()
        self.engine.cancel_all()
        self.engine.stop()  # 窗口已经收起，后台再慢慢收引擎

    def set_panel_hwnd(self, hwnd):
        self._panel_hwnd = int(hwnd or 0)

    def start_analysis(self):
        if not self.engine.ready:
            self.status = "引擎还在加载，等几秒再开始"
            return False
        hwnd = winfox.find_window(self.cfg)
        if not hwnd:
            self.status = "没找到野狐窗口，先打开野狐并进到对局页"
            return False
        if winfox.is_minimized(hwnd):
            self.status = "野狐窗口是最小化的"
            return False
        self.hwnd = hwnd
        self._forget_board()
        self.running = True
        self.status = "已开始，等棋盘出现…"
        self._log("锁定野狐窗口")
        return True

    def stop_analysis(self, reason=""):
        self.running = False
        self.engine.cancel_all()
        self.overlay.clear_points()
        self.overlay.hide()
        self._forget_board()
        self.status = reason or "已停止"
        self.hwnd = None

    def _forget_board(self):
        self._rect_hint = self._grid = self.phys_rect = None
        self.stones = self._shape = self._colors = None
        self._pending = self._reject = None
        self._pending_t = 0.0
        self._reject_n = 0
        self._rid = self._analyzed = None
        self._final = False
        self._shown = self._settle = None
        self._settle_n = 0
        self._cands = []
        self._board_lost = None
        self._broken = 0

    def recalibrate(self):
        self._forget_board()
        self.overlay.clear_points()
        self.status = "重新寻找棋盘…"

    def _revive_engine(self, now):
        """引擎若意外退出，隔十秒拉起一次。"""
        if self._stopping or self.engine.alive or now - self._last_restart < 10:
            return
        self._last_restart = now
        self._log("引擎不在了，重新启动…")
        self.engine.stop()          # 收干净旧进程的线程与句柄，别留残骸
        self.engine = KataGoEngine(self.cfg, log=self._log)
        if self.engine.start():
            self._forget_board()
            self.status = "引擎已重启，等棋盘…"
        else:
            self.status = "引擎重启失败：" + self.engine.last_error

    def _focus_lost(self):
        """野狐是不是被别的程序盖住了。点自己的面板不算切走。"""
        if not self.cfg.get("overlay_hide_when_other", True):
            return False
        fg = winfox.foreground_hwnd()
        if not fg or fg == self.hwnd or winfox.same_process(fg, self.hwnd):
            return False
        if self._panel_hwnd and (
            fg == self._panel_hwnd or winfox.same_process(fg, self._panel_hwnd)
        ):
            return False
        return True

    # ---- 每帧 ----
    def tick(self):
        self._frames += 1
        now = time.time()
        try:
            self._step(now)
            self._broken = 0
        except Exception as e:
            # 截图、识别、绘制里任何一处抛错，都不能让定时器把程序带走。
            self._broken += 1
            self._trace(f"帧异常: {type(e).__name__}: {e}")
            if self.cfg.get("debug"):
                import traceback
                self._trace(traceback.format_exc())
            self.status = f"跳过一帧（{type(e).__name__}），详见 fox-ai.log"
            if self._broken >= 30:
                self.stop_analysis("连续出错，已停止（看 fox-ai.log）")
        self._emit_state()

    def _step(self, now):
        self._revive_engine(now)
        if now - self._fps_at >= 1.0:
            self._fps = self._frames / (now - self._fps_at)
            self._frames, self._fps_at = 0, now

        if not self.running:
            return
        if not winfox.window_alive(self.hwnd):
            self.stop_analysis("野狐窗口不见了")
            return
        if winfox.is_minimized(self.hwnd):
            self.status = "野狐已最小化"
            self.overlay.hide()
            return
        if self._focus_lost():
            self.status = "野狐不在前台"
            self.overlay.hide()
            return

        reading = self._read_frame()
        if reading is None or reading.quality < 0.30:
            self.status = "没看到棋盘（可能不在对局页）"
            self._board_lost = now if self._board_lost is None else self._board_lost
            if self._board_lost and now - self._board_lost > 1.5 and self._cands:
                self.overlay.clear_points()
                self._cands, self._shown = [], None
            return

        self._board_lost = None
        self._broken = 0
        self._rect_hint, self._grid = reading.rect, reading.grid
        self._ingest(reading.stones)
        self._drive(now)
        self._render()

    def _read_frame(self):
        """截图认盘。认过一次就只抓棋盘那一小块，快一个数量级。"""
        rect = winfox.get_rect(self.hwnd)
        if not rect:
            return None
        if rect != self.phys_rect:
            self.phys_rect = rect
            self._grid = self._rect_hint = None
            self.overlay.place(rect)

        reuse = self._grid if self.cfg.get("auto_calibrate", True) else None
        if reuse and self._rect_hint:
            gx, gy, sx, sy = reuse
            bx, by, bw, bh = self._rect_hint
            pad = 12
            x0, y0 = max(0, bx - pad), max(0, by - pad)
            x1 = min(rect[2] - rect[0], bx + bw + pad)
            y1 = min(rect[3] - rect[1], by + bh + pad)
            if x1 - x0 >= 120 and y1 - y0 >= 120:
                sub = winfox.capture_region(self.hwnd, x0, y0, x1 - x0, y1 - y0)
                if sub is not None and not winfox._looks_blank(sub):
                    # 矩形要用"棋盘本身"平移到局部坐标，不能用局部图全幅：
                    # 否则每命中一次，_rect_hint 就外扩一圈 padding，几帧后
                    # 抓图区滚到整个窗口，底色估计也被棋盘外的东西带偏。
                    r = read_board(
                        sub, n=int(self.cfg["board_size"]),
                        hint_rect=(bx - x0, by - y0, bw, bh),
                        grid=(gx - x0, gy - y0, sx, sy),
                    )
                    if r is not None:
                        self._hits += 1
                        return shift_reading(r, x0, y0)
                self._misses += 1

        img, _ = winfox.capture_window(self.hwnd)
        if img is None:
            return None
        return read_board(
            img, n=int(self.cfg["board_size"]),
            tol=int(self.cfg["color_tolerance"]),
            manual_rect=self.cfg["manual_board"],
            hint_rect=self._rect_hint, grid=reuse,
        )

    def _ingest(self, stones):
        """认下一手。返回 True 表示棋盘真的变了。

        只看落点、不看颜色——落子动画和"最后一手"的标记会让颜色乱抖。
        """
        shape = stones > 0
        if self.stones is not None and np.array_equal(shape, self._shape):
            if not np.array_equal(stones, self._colors):
                self._colors = stones.copy()
            self._pending, self._pending_t = None, 0.0
            return False

        now_count = int(shape.sum())
        prev_count = -1 if self.stones is None else int(self._shape.sum())

        # 鼠标悬停会画一枚半透明的预览子：真落子留得住，预览撑不过 200ms。
        if self.stones is not None and now_count > prev_count:
            now = time.time()
            if self._pending is not None and np.array_equal(shape, self._pending):
                if now - self._pending_t < 0.20:
                    return False
            else:
                self._pending, self._pending_t = shape.copy(), now
                return False
        self._pending = None

        # 大厅、列表偶尔被误认成棋盘：突然多出十几个子，先不信。
        if self.stones is not None and abs(now_count - prev_count) >= 9:
            if self._reject is not None and np.array_equal(shape, self._reject):
                self._reject_n += 1
            else:
                self._reject, self._reject_n = shape.copy(), 1
            if self._reject_n < 8:
                return False
        self._reject, self._reject_n = None, 0

        self.stones = stones.copy()
        self._shape, self._colors = shape, stones.copy()
        black, white = int((stones == 1).sum()), int((stones == 2).sum())
        self._trace(f"局面: 黑{black} 白{white}（{prev_count} -> {now_count} 子）")
        return True

    def _player(self):
        if self.stones is None:
            return "B"
        black, white = int((self.stones == 1).sum()), int((self.stones == 2).sum())
        if black == white:
            return "B"
        return "W" if black >= white else "B"

    def _signature(self):
        return self.stones.tobytes() if self.stones is not None else None

    def _drive(self, now):
        """一手一问：落子了才发请求，答案稳了才落笔。"""
        if not self.engine.ready:
            return
        sig = self._signature()
        if sig is None:
            return

        if self._analyzed != sig:
            if self._rid:
                self.engine.cancel(self._rid)
            self._analyzed, self._rid = sig, None
            self._final = False
            self._shown = self._settle = None
            self._settle_n = 0
            self.overlay.clear_points()
            self._cands = []
            who = self._player()
            self._rid = self.engine.analyze(
                self.stones, who, visits=int(self.cfg["max_visits"])
            )
            self.status = f"分析中…（{'黑' if who == 'B' else '白'}方）"
            self._trace(f"发请求 {self._rid}（{who}方）")
            return

        if not self._rid:
            return
        # 请求卡死（引擎假死、GPU 掉线）时别一直停在"分析中"，重问一次。
        if not self._final and self.engine.age(self._rid) > float(self.cfg.get("request_timeout", 25)):
            self._trace(f"请求 {self._rid} 超时，重发")
            self.engine.cancel(self._rid)
            self._rid = self._analyzed = None
            return
        res = self.engine.latest(self._rid)
        if not res or not res.candidates:
            return

        self._final = self._final or res.final
        if res.root_visits < int(self.cfg.get("min_display_visits", 20)) and not res.final:
            return  # 太浅的答案不值得看

        cands = [c for c in res.candidates if c.i >= 0 and c.visits >= 1]
        chosen = choose_candidates(
            cands, int(self.cfg["show_candidates"]),
            float(self.cfg["winrate_gap_1stone"]), float(self.cfg["winrate_gap_2stone"]),
        )
        if not chosen:
            return
        key = tuple((c.i, c.j) for c in chosen)

        # 同一组点连续出现几次（或已经算完）才画，星点因此只会轻轻挪动。
        if res.final:
            stable = True
        else:
            if key == self._settle:
                self._settle_n += 1
            else:
                self._settle, self._settle_n = key, 1
            stable = self._settle_n >= int(self.cfg.get("settle_streak", 3))
        if not stable:
            return

        if (sig, key) == self._shown:
            return
        colors = self.cfg["colors"]
        self._cands = [
            (c.i, c.j, colors[min(k, len(colors) - 1)], f"{c.winrate * 100:.1f}")
            for k, c in enumerate(chosen)
        ]
        self._shown = (sig, key)
        self.status = (f"{'黑' if self._player() == 'B' else '白'}方  "
                       f"{'已稳定' if res.final else '分析中'}  {res.root_visits}v")
        self._trace(f"显示: {[c.move for c in chosen]} @ {res.root_visits}v")

    def _render(self):
        if self._grid is None or self.phys_rect is None:
            return
        status = self._status_line() if (self.cfg["show_status"] and self._cands) else ""
        self.overlay.set_state(self._grid, self._cands, status)

    def _status_line(self):
        res = self.engine.latest(self._rid) if self._rid else None
        return f"{res.root_visits}v" if res and res.candidates else ""

    def _emit_state(self):
        """只把状态算一次，交给面板。变了才刷新，别让界面跟着帧空转。"""
        s = self.snapshot()
        key = (s["status"], s["running"], s["ready"], s["engine_alive"],
               s["engine_error"], tuple(s["cands"]), s["stones"],
               s["visits"], s["final"])
        if key != self._last_state:
            self._last_state = key
            self.stateChanged.emit(s)

    def snapshot(self):
        res = self.engine.latest(self._rid) if self._rid else None
        return {
            "status": self.status,
            "engine_msg": self.engine_msg,
            "engine_error": self.engine.last_error,
            "engine_tail": self.engine.stderr_tail(3),
            "engine_ready": self.engine.ready,
            "engine_alive": self.engine.alive,
            "hwnd": self.hwnd,
            "grid": self._grid,
            "cands": self._cands,
            "fps": self._fps,
            "stones": int(self.stones.sum()) if self.stones is not None else 0,
            "player": self._player(),
            "running": self.running,
            "ready": bool(self.engine.ready and self.engine.alive),
            "visits": res.candidates[0].visits if res and res.candidates else 0,
            "final": self._final,
            "fast_hits": self._hits,
            "fast_miss": self._misses,
        }
