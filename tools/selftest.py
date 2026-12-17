"""一键自检：验证配置、坐标、棋盘识别、引擎单轮分析是否正常。

用法： python tools\\selftest.py [--engine] [--full]
  --engine  额外启动 KataGo 跑一个真实局面（慢，约 15 秒）
  --full    额外验证主循环、前台切换、异常保护与标注层（需要 PySide6）
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PASS, FAIL = 0, 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f"  {detail}" if detail else ""))


def main():
    print("== 1. 配置与路径 ==")
    from foxwq_ai.config import Config
    c = Config()
    check("引擎路径有效", os.path.exists(c["katago_exe"]), c["katago_exe"])
    check("权重路径有效", os.path.exists(c["katago_model"]), c["katago_model"])
    check("引擎配置有效", os.path.exists(c["katago_config"]), c["katago_config"])
    check("棋盘路数=19", int(c["board_size"]) == 19)

    print("== 2. 坐标往返（19x19）==")
    from foxwq_ai.engine import xy_to_gtp, gtp_to_xy, GTP_COLS
    check("GTP 列数=19", len(GTP_COLS) == 19)
    bad = 0
    for i in range(19):
        for j in range(19):
            if gtp_to_xy(xy_to_gtp(i, j, 19), 19) != (i, j):
                bad += 1
    check("361 点坐标往返一致", bad == 0, f"{bad} 处错误")

    print("== 3. 棋盘识别（合成图）==")
    try:
        import numpy as np
        import cv2
        from foxwq_ai.boardreader import read_board
        img = np.full((900, 900, 3), (150, 190, 215), dtype=np.uint8)
        x0, y0, step = 60, 60, 42
        for k in range(19):
            cv2.line(img, (x0 + k * step, y0), (x0 + k * step, y0 + 18 * step), (70, 110, 140), 1)
            cv2.line(img, (x0, y0 + k * step), (x0 + 18 * step, y0 + k * step), (70, 110, 140), 1)
        for i, j, black in [(3, 3, 1), (15, 3, 1), (9, 9, 0), (3, 15, 0)]:
            cv2.circle(img, (x0 + i * step, y0 + j * step), int(step * 0.32),
                       (25, 25, 25) if black else (245, 245, 245), -1)
        r = read_board(img, n=19)
        check("识别到棋盘", r is not None)
        if r:
            check("网格步距准确", abs(r.grid[2] - 42) < 1.5 and abs(r.grid[3] - 42) < 1.5,
                  f"step=({r.grid[2]:.1f},{r.grid[3]:.1f})")
            ok = all(int(r.stones[j, i]) == exp for i, j, exp in
                     [(3, 3, 1), (15, 3, 1), (9, 9, 2), (3, 15, 2)])
            check("黑白子判读正确", ok)
            # 快路径给的是"局部图 + 平移后的网格"；矩形必须原样回来，
            # 否则 _rect_hint 会每帧外扩一圈，抓图区滚到整个窗口。
            gx, gy, sx, sy = r.grid
            pad = 12
            hint = (int(gx) - 30, int(gy) - 30, int(sx * 18) + 60, int(sy * 18) + 60)
            cx, cy = hint[0] - pad, hint[1] - pad
            sub = img[cy:cy + hint[3] + 2 * pad, cx:cx + hint[2] + 2 * pad]
            local = (hint[0] - cx, hint[1] - cy, hint[2], hint[3])
            grid = (gx - cx, gy - cy, sx, sy)
            fast = read_board(sub, n=19, hint_rect=local, grid=grid)
            check("快路径矩形不扩张", fast is not None and fast.rect == local)
            check("快路径网格不漂移",
                  fast is not None and all(abs(a - b) < 0.01 for a, b in zip(fast.grid, grid)))
    except Exception as e:
        check("棋盘识别模块", False, str(e))

    if "--engine" in sys.argv:
        print("== 4. 引擎单轮分析（真实，约 15 秒）==")
        import time
        import numpy as np
        from foxwq_ai.engine import KataGoEngine
        c.data["max_visits"] = 60
        c.data["report_every"] = 0.2
        eng = KataGoEngine(c)
        check("引擎启动", eng.start(), eng.last_error)
        t0 = time.time()
        while not eng.ready and time.time() - t0 < 35:
            time.sleep(0.2)
        check("引擎就绪", eng.ready, f"{time.time()-t0:.1f}s")
        if eng.ready:
            stones = np.zeros((19, 19), dtype=np.int8)
            stones[3, 3] = 1
            rid = eng.analyze(stones, "W", visits=60)
            check("发出请求", rid is not None)
            final = None
            t1 = time.time()
            while time.time() - t1 < 25:
                res = eng.latest(rid)
                if res and res.candidates and res.final:
                    final = res
                    break
                time.sleep(0.1)
            check("拿到最终结果", final is not None, f"{time.time()-t1:.1f}s")
            if final:
                ordered = all(final.candidates[i].order <= final.candidates[i + 1].order
                              for i in range(len(final.candidates) - 1))
                check("候选按 order 排序", ordered)
                check("胜率合理(0~1)", 0 <= final.candidates[0].winrate <= 1)
                print(f"       一选 {final.candidates[0].move}  "
                      f"胜率 {final.candidates[0].winrate*100:.1f}%  "
                      f"{final.root_visits}v")
        eng.stop()

    if "--full" in sys.argv:
        print("== 5. 主循环健壮性 ==")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtCore import Qt
            qt_app = QApplication.instance() or QApplication([])
            import numpy as np
            from foxwq_ai.app import FoxAdvisor
            from foxwq_ai import winfox
            from foxwq_ai.boardreader import BoardReading
            from foxwq_ai.engine import AnalysisResult, Candidate

            check("路径统一为绝对路径",
                  all(os.path.isabs(c[k]) for k in ("katago_exe", "katago_model", "katago_config")))
            check("无效窗口不算同进程", winfox.same_process(0x999999, 0x888888) is False)

            adv = FoxAdvisor(c)
            adv.hwnd, adv.running, adv.phys_rect = 0x1234, True, (0, 0, 900, 900)
            adv.overlay.place((0, 0, 900, 900))
            adv.set_panel_hwnd(0x999)

            s0 = np.zeros((19, 19), dtype=np.int8)
            adv._read_frame = lambda: BoardReading(
                stones=s0, grid=(60., 60., 42., 42.), rect=(40, 40, 820, 820),
                quality=.9, bg_color=None)
            adv._revive_engine = lambda now: None
            winfox.window_alive = lambda h: True
            winfox.is_minimized = lambda h: False
            winfox.get_rect = lambda h: (0, 0, 900, 900)

            class FakeEngine:
                ready = alive = True
                last_error = ""
                def __init__(self): self.n = 0; self.cur = None
                def analyze(self, *a, **k): self.n += 1; self.cur = f"q{self.n}"; return self.cur
                def cancel(self, rid): pass
                def cancel_all(self): pass
                def stop(self): pass
                def age(self, rid): return 0.0
                def stderr_tail(self, k=3): return ""
                def latest(self, rid):
                    if rid != self.cur: return None
                    cd = [Candidate("D16", (3, 3), .61, 1, 120, 0, []),
                          Candidate("Q16", (15, 3), .60, 1, 100, 1, []),
                          Candidate("D4", (3, 15), .59, 1, 80, 2, [])]
                    return AnalysisResult(rid, cd, .6, 200, True, 1)
            adv.engine = FakeEngine()

            fg = [0x1234]
            winfox.foreground_hwnd = lambda: fg[0]
            for _ in range(6): adv.tick()
            check("一手一问", adv.engine.n == 1 and len(adv._cands) == 3)
            fg[0] = 0x7777
            for _ in range(3): adv.tick()
            check("切后台自动隐藏", not adv.overlay.isVisible() and adv.engine.n == 1)
            fg[0] = 0x1234
            for _ in range(3): adv.tick()
            check("切回来自动恢复且不重算", adv.overlay.isVisible() and adv.engine.n == 1)

            adv._step = lambda now: (_ for _ in ()).throw(RuntimeError("模拟异常"))
            try:
                adv.tick(); adv.tick()
                check("帧异常不中断主循环", adv._broken == 2)
            except Exception as e:
                check("帧异常不中断主循环", False, str(e))
            del adv._step

            from foxwq_ai.panel import ControlPanel
            panel = ControlPanel(adv, c)
            check("单一状态源（无回调/无面板定时器）",
                  not hasattr(adv, "on_update") and not hasattr(panel, "tick"))
            h0 = panel.height()
            adv.status = "一句很长很长很长很长很长很长很长的状态文字"
            adv._emit_state(); qt_app.processEvents()
            check("长状态不改变面板高度", panel.height() == h0)

            adv._cands = [(3, 3, "#25E29A", "62.3")]
            adv._emit_state(); qt_app.processEvents()
            check("单候选强度条满格", abs(panel.rows[0].strength - 1.0) < 1e-6)
            check("行棋方徽记", panel.turn.text() in ("黑方", "白方"))
            adv._cands = []
            adv._emit_state(); qt_app.processEvents()
            check("空态推荐行清空", panel.rows[0].move_text == "")
            adv.running = False
            adv._emit_state(); qt_app.processEvents()
            check("待机呼吸灯不空转", not panel.beacon.timer.isActive())
            adv.running = True
            adv._emit_state(); qt_app.processEvents()
            check("运行时呼吸灯才转", panel.beacon.timer.isActive())

            from PySide6.QtCore import QEvent
            from PySide6.QtGui import QKeyEvent
            called = []
            adv.recalibrate = lambda: called.append(1)
            panel.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_R, Qt.NoModifier))
            check("R 键重新校准", len(called) == 1)
            panel.close()
            adv.shutdown()
        except Exception as e:
            check("主循环健壮性模块", False, str(e))

    print()
    print(f"结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
