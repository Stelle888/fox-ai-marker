"""配置：默认值 + config.json 读写 + 路径自愈。

设计原则：开箱即用、搬不走坏。
  * 引擎/权重/config 优先用项目目录里自带的（katago/、weights/、*.cfg），
    用相对项目根的路径保存，项目文件夹整体搬家也不会失效。
  * 加载时逐个校验路径：过期的绝对路径 / 失效文件自动回退到自动探测结果。
    （旧版本把绝对路径写死在 config.json 里，文件夹一移动引擎就启动不了。）
"""

import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)

# 没有自带引擎时的历史回落位置（仅当项目内确实没有时使用）
LEGACY_EMXI_ROOT = r"D:\OneDrive\桌面\From github\艾姆西"


def _abs(rel):
    return os.path.join(_ROOT, rel.replace("/", os.sep))


def _pick_exe():
    candidates = [
        _abs("katago/katago.exe"),
        os.path.join(LEGACY_EMXI_ROOT, "katago-v1.16.4-opencl-windows-x64", "katago.exe"),
    ]
    for p in candidates:
        if p and os.path.exists(p):
            return p
    return _abs("katago/katago.exe")


def _pick_model():
    """挑权重：优先项目自带的（b18 快，适合实时标注），再回落艾姆西。"""
    wdir = _abs("weights")
    bins = []
    if os.path.isdir(wdir):
        bins = sorted(
            os.path.join(wdir, f) for f in os.listdir(wdir)
            if f.lower().endswith(".bin.gz")
        )
    prefer = ("b18", "b20", "b28", "tf3")
    for tag in prefer:
        for b in bins:
            if tag in os.path.basename(b).lower():
                return b
    if bins:
        return bins[0]
    for rel in (
        os.path.join(LEGACY_EMXI_ROOT, "WEIGHTS", "kata1-b20c256x2-s5303129600-d1228401921.bin.gz"),
        os.path.join(LEGACY_EMXI_ROOT, "WEIGHTS", "kata1-b28c512nbt-s12763923712-d5805955894.bin.gz"),
    ):
        if os.path.exists(rel):
            return rel
    return os.path.join(wdir, "model.bin.gz")


def _pick_cfg(name):
    p = _abs(name)
    if os.path.exists(p):
        return p
    return p


DEFAULTS = {
    # ---------- 引擎 ----------
    "katago_exe": _pick_exe(),
    "katago_model": _pick_model(),
    "katago_config": _pick_cfg("analysis.cfg"),
    "max_visits": 200,             # 每手搜索深度；200 在 MX250 上约 4 秒，够稳够准
    "report_every": 0.3,           # 中间结果回报间隔（秒），写进请求才有中间结果
    "request_timeout": 25,         # 请求卡死超过这么久就重问一次
    "komi": 7.5,
    "rules": "chinese",

    # ---------- 野狐窗口 ----------
    "window_title_keywords": ["野狐", "foxwq", "FoxGo", "围棋", "Fox"],
    "window_process": "foxwq.exe",
    "capture_interval_ms": 80,
    "auto_calibrate": True,

    # ---------- 棋盘识别（适配各种 19 路棋盘/皮肤/缩放）----------
    "board_size": 19,
    "color_tolerance": 60,
    "manual_board": None,          # [x, y, w, h] 相对窗口客户区左上角，物理像素

    # ---------- 标注与收敛 ----------
    "show_candidates": 3,
    "winrate_gap_1stone": 100.0,   # 默认三个点都标
    "winrate_gap_2stone": 100.0,
    "min_display_visits": 20,      # 至少这么深才显示，避免用浅层垃圾结果刷屏
    "settle_streak": 3,            # 同一组点连续 N 次一致才更新（防抖）
    "dot_radius_ratio": 0.38,
    "colors": ["#25E29A", "#FFC24A", "#5FAEFF"],
    "show_winrate_text": True,
    "show_status": False,
    "dot_alpha": 215,
    "overlay_hide_when_other": True,

    # ---------- 其它 ----------
    "debug": False,                # 异常时把完整堆栈写进 fox-ai.log
}

# 这些键指向文件，加载后必须校验存在性，否则回退到自动探测值
_PATH_KEYS = {
    "katago_exe": _pick_exe,
    "katago_model": _pick_model,
    "katago_config": lambda: _pick_cfg("analysis.cfg"),
}


class Config:
    def __init__(self, path=None):
        self.path = path or _abs("config.json")
        self.data = dict(DEFAULTS)
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    user = json.load(f)
                for k, v in user.items():
                    if k in DEFAULTS and isinstance(v, dict) and isinstance(DEFAULTS[k], dict):
                        self.data[k].update(v)
                    else:
                        self.data[k] = v
            except Exception as e:
                print(f"[config] 读取 {self.path} 失败，用默认值：{e}")
        self._heal_paths()
        return self.data

    def _heal_paths(self):
        """失效的自动回退，有效的统一成绝对路径。

        绝对路径让引擎的启动与校验都不再依赖当前工作目录；
        写回 config.json 时才转成相对，文件夹整体搬家照样能跑。
        """
        for key, fallback in _PATH_KEYS.items():
            val = self.data.get(key)
            if not val or not os.path.exists(str(val)):
                val = fallback()
            if val and os.path.exists(str(val)):
                self.data[key] = os.path.abspath(str(val))

    def save(self):
        # 把绝对路径转成相对项目根的路径保存，搬家不失效
        out = dict(self.data)
        for key in _PATH_KEYS:
            val = out.get(key)
            if val:
                try:
                    rel = os.path.relpath(val, _ROOT)
                    if not rel.startswith(".."):
                        out[key] = rel.replace(os.sep, "/")
                except Exception:
                    pass
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
            f.write("\n")

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v

    def get(self, k, default=None):
        return self.data.get(k, default)


def resource_path(*parts):
    base = _HERE
    return os.path.join(base, *parts)


if __name__ == "__main__":
    c = Config()
    print(json.dumps(c.data, ensure_ascii=False, indent=2))
