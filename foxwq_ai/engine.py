"""KataGo analysis 引擎封装 —— 单轮请求/响应模式。

设计原则（对应需求「不要每次都重新算，改成类似单轮对话」）：
  * 一个局面 = 一次 analyze 请求 = 一个结果。局面不变绝不重复发请求。
  * 每个请求用唯一 id 关联结果；引擎异步返回，可能带若干中间结果，
    但以 isDuringSearch=false 的最终结果为权威。
  * 新局面到来时，先 terminate 掉旧请求（别让它在后台继续烧 GPU），
    再发新请求。这就是「单轮对话」：问一句、等答完、再问下一句。
  * 结果按 KataGo 给的 order 排序（比按 visits 排更准：order 是引擎
    在搜索树里认定的真实优劣次序，visits 只是访问热度，早期会骗人）。

协议参考：https://github.com/lightvector/KataGo/blob/master/docs/Analysis_Engine.md
  发 {"id":..., "initialStones":[...], "moves":[], "analyzeTurns":[0],
      "maxVisits":..., "reportDuringSearchEvery":..., ...}
  收 {"id":..., "isDuringSearch":bool, "moveInfos":[{"move","order","winrate",...}]}
"""

import json
import os
import subprocess
import threading
import time

GTP_COLS = "ABCDEFGHJKLMNOPQRST"


def board_size_from_cfg(cfg):
    return int(cfg["board_size"])


# --------------------------------------------------------------------------
# 坐标：KataGo 用 GTP 坐标（A-T 跳过 I，行号从下往上）
# --------------------------------------------------------------------------
def gtp_to_xy(move, n):
    """'Q16' -> (i=15, j=3)（左上角为 0,0）。pass 返回 None。"""
    if not move or str(move).lower() == "pass":
        return None
    move = str(move).strip().upper()
    try:
        col = GTP_COLS.index(move[0])
        row = int(move[1:])
    except (ValueError, IndexError):
        return None
    if not (1 <= row <= n) or not (0 <= col < n):
        return None
    return (col, n - row)


def xy_to_gtp(i, j, n):
    if not (0 <= i < n and 0 <= j < n):
        return "pass"
    return f"{GTP_COLS[i]}{n - j}"


# --------------------------------------------------------------------------
class Candidate:
    __slots__ = ("move", "i", "j", "winrate", "score_lead", "visits", "order", "pv", "lcb")

    def __init__(self, move, ij, winrate, score_lead, visits, order, pv, lcb=None):
        self.move = move
        self.i, self.j = ij if ij else (-1, -1)
        self.winrate = winrate
        self.score_lead = score_lead
        self.visits = visits
        self.order = order
        self.pv = pv or []
        self.lcb = lcb

    def __repr__(self):
        return f"<{self.move} wr={self.winrate:.3f} v={self.visits} ord={self.order}>"


# 一个分析请求的结果快照
class AnalysisResult:
    __slots__ = ("rid", "candidates", "root_winrate", "root_visits", "final", "gen", "time")

    def __init__(self, rid, candidates, root_winrate, root_visits, final, gen):
        self.rid = rid
        self.candidates = candidates
        self.root_winrate = root_winrate
        self.root_visits = root_visits
        self.final = final
        self.gen = gen
        self.time = time.time()


class KataGoEngine:
    """后台一个 katago analysis 进程；主线程只读最新结果。"""

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda *a: None)
        self.proc = None
        self.alive = False
        self.ready = False
        self.last_error = ""
        self.lock = threading.RLock()
        self.results = {}          # id -> AnalysisResult（只留最近几个）
        self._sent = {}            # id -> 发出时刻，用来发现卡死的请求
        self._cancelled = set()
        self._seq = 0
        self._gen = 0              # 每收到一条有效结果就 +1，app 用它判断是否要重画
        self._stderr_tail = []
        self._threads = []

    # ---------------- 生命周期 ----------------
    def start(self):
        exe = self.cfg["katago_exe"]
        model = self.cfg["katago_model"]
        conf = self.cfg["katago_config"]
        for p, name in ((exe, "katago.exe"), (model, "权重"), (conf, "analysis.cfg")):
            if not p or not os.path.exists(p):
                self.last_error = f"找不到{name}: {p}"
                self.log("[engine]", self.last_error)
                return False
        cmd = [exe, "analysis", "-model", model, "-config", conf]
        self.log("[engine] 启动:", " ".join(cmd))
        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as e:
            self.last_error = f"引擎启动失败: {e}"
            return False
        self.alive = True
        self.ready = False
        for target in (self._read_stdout, self._read_stderr):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        return True

    def stop(self):
        self.alive = False
        self.ready = False
        with self.lock:
            self.results.clear()
            self._sent.clear()
            self._cancelled.clear()
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None

    # ---------------- IO ----------------
    def _send(self, obj):
        if not self.alive or self.proc is None or self.proc.stdin is None:
            return False
        try:
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except Exception as e:
            self.last_error = f"写入失败: {e}"
            self.alive = False
            return False

    def _read_stdout(self):
        proc = self.proc
        if proc is None:
            return
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            if line[0] != "{":
                # 横幅里的就绪标志才算数；报错行不能把界面骗成"引擎就绪"。
                low = line.lower()
                if any(k in low for k in ("ready", "begin", "loaded", "started")) \
                        and not any(k in low for k in ("error", "failed", "uncaught")):
                    self.ready = True
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if "id" in obj and "moveInfos" in obj:
                self._handle_result(obj)
            elif "id" in obj and "error" in obj:
                rid = obj.get("id")
                if rid in self._cancelled:
                    continue
                self.last_error = str(obj.get("error"))[:300]
                self.log("[引擎错误]", self.last_error)
            elif "id" in obj:
                # 非分析结果（如 terminate 回执），忽略
                pass
        self.alive = False
        self.ready = False

    def _read_stderr(self):
        proc = self.proc
        if proc is None:
            return
        for line in proc.stderr:
            line = line.rstrip()
            if not line:
                continue
            self._stderr_tail.append(line)
            if len(self._stderr_tail) > 60:
                self._stderr_tail.pop(0)
            low = line.lower()
            if ("ready to begin" in low or "beginning main protocol" in low
                    or "loaded config" in low or "gtp ready" in low):
                self.ready = True
            if "error" in low or "failed" in low or "uncaught" in low:
                self.last_error = line[:300]
                self.log("[引擎 stderr]", line)

    def _handle_result(self, obj):
        rid = obj.get("id")
        if rid in self._cancelled:
            return
        n = int(self.cfg["board_size"])
        infos = obj.get("moveInfos") or []
        cands = []
        seen = set()
        for m in infos:
            move = m.get("move", "")
            if m.get("isSymmetryOf"):
                continue        # 对称重复的同一手，跳过
            ij = gtp_to_xy(move, n)
            if ij is None or ij in seen:
                continue        # pass / 重复点不标
            seen.add(ij)
            try:
                order = int(m.get("order", 9999))
            except Exception:
                order = 9999
            cands.append(Candidate(
                move=move,
                ij=ij,
                winrate=float(m.get("winrate", 0.0)),
                score_lead=float(m.get("scoreLead", m.get("scoreMean", 0.0))),
                visits=int(m.get("visits", 0)),
                order=order,
                pv=m.get("pv") or [],
                lcb=m.get("lcb"),
            ))
        # order 是引擎认定的真实优劣次序；没有 order 时退回 visits
        cands.sort(key=lambda c: (c.order if c.order < 9999 else 10 ** 6 + (100000 - c.visits)))
        root = obj.get("rootInfo") or {}
        final = not bool(obj.get("isDuringSearch", False))
        with self.lock:
            self._gen += 1
            self.results[rid] = AnalysisResult(
                rid=rid,
                candidates=cands[:12],
                root_winrate=root.get("winrate"),
                root_visits=int(root.get("visits", 0)) or max((c.visits for c in cands), default=0),
                final=final,
                gen=self._gen,
            )
            if len(self.results) > 12:
                for k in sorted(self.results)[:-12]:
                    self.results.pop(k, None)

    # ---------------- 请求 ----------------
    def next_id(self):
        self._seq += 1
        return f"q{self._seq}"

    def analyze(self, stones, player, visits=None, rid=None):
        """发起一次「单轮」分析。stones: n×n（0 空/1 黑/2 白），player: 'B'/'W'。"""
        if not self.alive or self.proc is None:
            return None
        n = int(self.cfg["board_size"])
        initial = []
        if stones is not None:
            for j in range(n):
                for i in range(n):
                    v = stones[j, i]
                    if v == 1:
                        initial.append(["B", xy_to_gtp(i, j, n)])
                    elif v == 2:
                        initial.append(["W", xy_to_gtp(i, j, n)])
        rid = rid or self.next_id()
        with self.lock:
            self.results.pop(rid, None)
        query = {
            "id": rid,
            "initialStones": initial,
            "initialPlayer": "B" if str(player).upper() != "W" else "W",
            "moves": [],
            "rules": self.cfg["rules"],
            "komi": float(self.cfg["komi"]),
            "boardXSize": n,
            "boardYSize": n,
            "analyzeTurns": [0],
            "maxVisits": int(visits or self.cfg["max_visits"]),
            "includeOwnership": False,
            "includeMovesOwnership": False,
            "analysisPVLen": 1,
        }
        # 中间结果回报间隔：>0 才能让点「先出现、再收敛」。写进请求里，
        # 写进 analysis.cfg 会被当未知配置项忽略（KataGo 官方明确说明）。
        report = float(self.cfg.get("report_every", 0.3) or 0)
        if report > 0:
            query["reportDuringSearchEvery"] = report
        if not self._send(query):
            return None
        with self.lock:
            self._sent[rid] = time.time()
            self._trim()
        return rid

    def _trim(self):
        """只留最近几十条记录，长跑不涨内存。"""
        if len(self._sent) > 32:
            for k in sorted(self._sent, key=self._sent.get)[:-16]:
                self._sent.pop(k, None)
                self._cancelled.discard(k)
        if len(self._cancelled) > 64:
            self._cancelled.clear()

    def age(self, rid):
        """请求发出去多久了（秒）；没记录返回 0。"""
        with self.lock:
            t = self._sent.get(rid)
        return time.time() - t if t else 0.0

    def cancel(self, rid):
        """让引擎停下某个请求（新局面到来时先取消旧的，省 GPU）。"""
        if not rid:
            return
        with self.lock:
            self._cancelled.add(rid)
            self.results.pop(rid, None)
            self._sent.pop(rid, None)
        self._send({"id": rid, "action": "terminate"})

    def cancel_all(self):
        """取消所有在飞的请求。"""
        with self.lock:
            rids = list(self.results.keys())
        for rid in rids:
            self.cancel(rid)

    def latest(self, rid):
        """取某请求的最新快照；不存在返回 None。"""
        with self.lock:
            r = self.results.get(rid)
            if r is None:
                return None
            return AnalysisResult(
                rid=r.rid,
                candidates=list(r.candidates),
                root_winrate=r.root_winrate,
                root_visits=r.root_visits,
                final=r.final,
                gen=r.gen,
            )

    def clear(self):
        with self.lock:
            self.results.clear()
            self._gen += 1

    def stderr_tail(self, k=12):
        return "\n".join(self._stderr_tail[-k:])
