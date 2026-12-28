# -*- coding: utf-8 -*-
"""竞技场双人 · 自动投降 —— 功德模式（多轮循环 v2）。

打包 exe 的入口脚本：无参数运行 → 弹出 tkinter 窗口。
命令行：python auto_surrender.py [局数=30]

两种模式（界面上的切换按钮）：
  功德模式（merit）：选卡点 A 后立刻开始 空格/B 循环。
  上分模式（score）：按下 开始匹配 后先等 N 秒（40~90 秒，界面可调）让对局正常打一阵，再开始 空格/B 循环。

每一局的流程：
  1. 大厅：反复点 Y（竞技）直到进入选卡界面
  2. 选卡：点 A（开始匹配），等选卡界面消失
  3. （上分模式）从按下 开始匹配 起先等待 N 秒（40~90，界面可调）
  4. 阶段一：每隔 ~0.11s 交替点 空格 / B，直到识别到结算画面
  5. 阶段二：只点结算确认，直到回到大厅 / 选卡界面 → 本局完成，进入下一轮
     （结算后不再按 空格/B，避免把结算画面点没、退出起始界面）

异常/卡住恢复（沿用旧版逻辑）：
  · 结算确认按钮两个候选：先点 (708,741)（金锅页），2.2 秒没回大厅再点 (708,705)（钻锅页）；
  · 选卡界面卡住（如“原匹配已无法继续加载”）→ 依次试三种弹窗的“确定”，
    若仍是选卡界面则点右上角返回箭头 (1330,35) 回大厅，从大厅重新走一遍；
  · 未知画面久了 → 依次点 (700,555) 超时弹窗 / (708,590) 原匹配 / (715,590) 帧数过低 的“确定”，
    发现是选卡界面就点返回箭头回大厅。
  以上坐标都是 1408x792 参考系，点击时按实际分辨率等比换算。

模板按 1408x792 缩略后的画面匹配（模板图就是这个分辨率下截的）。
"""
import sys
import time
import threading
from pathlib import Path

import cv2
import numpy as np

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from pvzauto import device  # noqa: E402

TPL_DIR = BASE / "pvzauto" / "templates"
APP_NAME = "双人对投——你投不过我你信不信"
REF_W, REF_H = 1408, 792
TH = 0.80
ROUND_LIMIT = 95.0
ASPECT_WARNING = {"dims": None}   # 模拟器不是 16:9 时记录 (w, h)，供 GUI 弹窗提示

MODES = {
    "merit": ("功德模式", 0.0),   # 选卡后立即 空格/B
    "score": ("上分模式", 40.0),  # 上分模式默认等待 40 秒（界面可在 40~90 之间调）
}
WAIT_MIN, WAIT_MAX = 40.0, 90.0   # 上分模式等待时间范围（秒）

# 模拟器内按键坐标（相对 1920x1080 屏幕的比例）
RELS = {
    "Y": (0.755570117955439, 0.5244755244755245),   # 竞技
    "A": (0.898427260812582, 0.9324009324009324),   # 开始匹配
    "B": (880 / 1408.0, 590 / 792.0),              # 投降确认弹窗「认输」中心
    "C": (0.5026212319790302, 0.8974358974358975),
    "space": (0.969375, 0.052222222222222225),      # 暂停 / 返回 / 投降
    # 以下是旧版（1408x792 参考系）的异常处理坐标，按实际分辨率等比换算
    "confirm_a": (708 / 1408.0, 705 / 792.0),      # 结算确认（实测金锅/钴锅页按钮中心都在 706~707）
    "confirm_b": (708 / 1408.0, 741 / 792.0),      # 结算确认兜底（金锅页旧值）
    "popup_a": (700 / 1408.0, 555 / 792.0),        # 弹窗确定候选1（超时弹窗）
    "popup_b": (708 / 1408.0, 590 / 792.0),        # 弹窗确定候选2（原匹配已无法继续加载）
    "popup_c": (715 / 1408.0, 590 / 792.0),        # 弹窗确定候选3（帧数过低）
    "popup_ok": (704 / 1408.0, 566 / 792.0),       # 各种系统弹窗「确定」中心（实测）
    "cancel_report": (549 / 1408.0, 556 / 792.0),  # 误点举报确认框「取消」
    "cancel_exit": (803 / 1408.0, 457 / 792.0),    # 系统「确认退出吗」弹窗「取消」
    "back": (1330 / 1408.0, 35 / 792.0),           # 选卡界面右上角返回箭头 → 大厅
}

NAMES = (
    "surrender_arena.png",        # 大厅
    "surrender_startmatch.png",   # 选卡（开始匹配）
    "surrender_result.png",       # 结算（失败画面）
    "surrender_ok.png",           # 结算（胜利/晋升画面底部的绿色“确认”）
    "surrender_victory.png",      # 结算（胜利画面的大“胜利”字样）
    "dialog_ok.png",              # 各种弹窗“确定”
    "timeout_ok.png",
    "report_confirm.png",         # 误点举报确认框（点取消）
    "exit_confirm.png",           # 系统「确认退出吗」弹窗（点取消）
    "popup_timeout.png",          # 超时：等待开战失败
    "popup_match.png",            # 原匹配已无法继续加载
    "popup_fps.png",              # 游戏帧数过低
    "popup_conn.png",             # 连接失败
    "popup_report_ok.png",        # 举报成功
)
_tpl_cache = {}


def tpl(name):
    t = _tpl_cache.get(name)
    if t is None:
        p = TPL_DIR / name
        t = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if t is None:
            raise RuntimeError("模板缺失: %s" % p)
        _tpl_cache[name] = t
    return t


def _match(im, name):
    """在缩略图上匹配模板，返回 (最高分, (中心x, 中心y) 或 None)。"""
    t = tpl(name)
    if t.shape[0] > im.shape[0] or t.shape[1] > im.shape[1]:
        return 0.0, None
    r = cv2.matchTemplate(im, t, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    c = (loc[0] + t.shape[1] // 2, loc[1] + t.shape[0] // 2)
    return float(mx), c


def grab():
    """截图 → (原图, 1408x792 缩略图, 各模板分数, (原图宽, 高), 弹窗点击坐标)。"""
    raw = device.grab()
    h, w = raw.shape[:2]
    im = cv2.resize(raw, (REF_W, REF_H), interpolation=cv2.INTER_AREA)
    sc = {}
    hit = {}
    for nm in NAMES:
        v, c = _match(im, nm)
        sc[nm] = v
        if nm in ("dialog_ok.png", "timeout_ok.png") and v >= TH and c is not None:
            # 缩略图坐标换算回原图坐标
            x = int(c[0] * w / REF_W)
            y = int(c[1] * h / REF_H)
            hit[nm] = (x, y)
    return raw, sc, (w, h), hit


def tap_rel(dims, name):
    w, h = dims
    rx, ry = RELS[name]
    device.tap(int(round(rx * w)), int(round(ry * h)))


def _confirm_name(t_enter):
    """结算确认按钮双候选：先 A（实测金锅/钴锅页中心 708,705），2.2 秒没回大厅再 B（金锅页旧值 708,741），之后交替。"""
    return "confirm_a" if int((time.time() - t_enter) / 2.2) % 2 == 0 else "confirm_b"


# 异常弹窗模板 → (要点的按钮, 日志)
ANOMALIES = {
    "report_confirm.png": ("cancel_report", "误点举报确认框 → 点取消"),
    "exit_confirm.png": ("cancel_exit", "系统「确认退出吗」弹窗 → 点取消"),
    "popup_timeout.png": ("popup_ok", "超时弹窗（等待开战失败）→ 点确定"),
    "popup_match.png": ("popup_ok", "「原匹配已无法继续加载」→ 点确定"),
    "popup_fps.png": ("popup_ok", "「帧数过低」→ 点确定"),
    "popup_conn.png": ("popup_ok", "「连接失败」→ 点确定"),
    "popup_report_ok.png": ("popup_ok", "「举报成功」→ 点确定"),
}
# 这些弹窗点完确定后要确保先回大厅（原匹配/帧数过低会回到选卡界面，需要点返回箭头）
NEED_HALL = ("popup_match.png", "popup_fps.png", "popup_timeout.png", "popup_conn.png")


def _detect_anomaly(sc):
    """从模板分数里找当前画面是哪种异常弹窗，没有则返回 None。"""
    for nm in ANOMALIES:
        if sc.get(nm, 0.0) >= TH:
            return nm
    return None


def _handle_anomaly(nm, dims, stop_ev, log, round_no):
    """点掉已识别的异常弹窗（确认退出/举报确认框点取消，其余弹窗点确定）。"""
    key, msg = ANOMALIES[nm]
    try:
        tap_rel(dims, key)
    except Exception:
        pass
    log("第%d局：%s" % (round_no, msg))
    stop_ev.wait(0.5)


def _remediate_unknown(stop_ev, log, round_no, dims):
    """异常/卡住画面兜底：识别并关掉弹窗；若是选卡界面点右上角返回箭头 (1330,35) 回大厅；
    认不出来的就依次盲点三种弹窗「确定」候选。返回 True 表示已回到大厅（或选卡已处理）。
    """
    blind = 0
    for _ in range(8):
        if stop_ev.is_set():
            return False
        try:
            raw, sc, dims, _hit = grab()
        except Exception:
            stop_ev.wait(0.4)
            continue
        an = _detect_anomaly(sc)
        if an:
            _handle_anomaly(an, dims, stop_ev, log, round_no)
            continue
        if sc["surrender_startmatch.png"] >= TH:
            # 选卡界面（原匹配/帧数过低关掉弹窗后会回到这里）→ 必须真的回大厅重走
            try:
                tap_rel(dims, "back")
            except Exception:
                pass
            stop_ev.wait(1.1)
            continue
        if sc["surrender_arena.png"] >= TH:
            return True
        if blind < 3:
            try:
                tap_rel(dims, ("popup_ok", "popup_a", "popup_b", "popup_c")[blind])
            except Exception:
                pass
            blind += 1
            stop_ev.wait(0.7)
            continue
        stop_ev.wait(0.5)
    return False


def _run_round(stop_ev, log, round_no, delay=0.0):
    """打一局（从任意大厅/选卡状态开始）。

    返回: 'done'（走完 结算→只点C→回到大厅/选卡）, 'back'（没见到结算就回大厅了）,
          'timeout', 'stopped'。
    """
    t0 = time.time()
    dims = (1920, 1080)
    fail_n = 0

    # ---- 阶段 0：大厅 → 反复点 Y 直到选卡 ----
    arena_n = 0              # 连续识别到大厅但点 Y 没反应（可能被弹窗挡住）
    t_unknown = None         # 未知画面开始的时间
    t_res_enter = None       # 残留结算画面的进入时间（结算确认双候选计时）
    while not stop_ev.is_set():
        if time.time() - t0 > ROUND_LIMIT:
            return "timeout"
        try:
            raw, sc, dims, _hit = grab()
        except Exception as e:
            fail_n += 1
            if fail_n <= 3:
                log("截图失败：%s" % (e,))
            stop_ev.wait(0.6)
            continue
        if sc["surrender_startmatch.png"] >= TH:
            break
        an = _detect_anomaly(sc)
        if an:
            _handle_anomaly(an, dims, stop_ev, log, round_no)
            t_unknown = None
            t_res_enter = None
            continue
        if sc["surrender_arena.png"] >= TH:
            arena_n += 1
            t_unknown = None
            t_res_enter = None
            if arena_n > 14:
                # 大厅点 Y 很多次都没进选卡（可能“帧数过低”等弹窗挡住）→ 盲点弹窗确定
                log("第%d局：大厅点 Y 没反应，尝试关闭弹窗" % round_no)
                for key in ("popup_ok", "popup_a", "popup_b", "popup_c"):
                    if stop_ev.is_set():
                        return "stopped"
                    try:
                        tap_rel(dims, key)
                    except Exception:
                        pass
                    stop_ev.wait(0.6)
                    try:
                        _raw2, sc2, _d2, _h2 = grab()
                    except Exception:
                        break
                    if (_detect_anomaly(sc2)
                            or sc2["surrender_arena.png"] < TH):
                        break
                arena_n = 0
                continue
            tap_rel(dims, "Y")      # 竞技
            stop_ev.wait(0.18)
            continue
        arena_n = 0
        if sc["surrender_result.png"] >= TH or sc["surrender_ok.png"] >= TH or sc["surrender_victory.png"] >= TH:
            # 上一局结算画面还留着（失败/胜利/晋升）：确认回大厅
            # 结算确认有两个候选（金锅页/钻锅页）：先 A，2.2 秒没回大厅再 B
            if t_res_enter is None:
                t_res_enter = time.time()
            tap_rel(dims, _confirm_name(t_res_enter))
            stop_ev.wait(0.25)
            t_unknown = None
            continue
        t_res_enter = None
        if _hit:
            # 各种弹窗“确定”（能匹配到 dialog_ok/timeout_ok 模板的）：点它的匹配位置
            nm = next(iter(_hit))
            x, y = _hit[nm]
            try:
                device.tap(x, y)
            except Exception:
                pass
            log("第%d局：发现弹窗（%s），点了确定" % (round_no, nm))
            stop_ev.wait(0.25)
            t_unknown = None
            continue
        # 未知画面：卡住一会儿就按顺序试三种弹窗的“确定”
        if t_unknown is None:
            t_unknown = time.time()
        elif time.time() - t_unknown > 2.5:
            log("第%d局：画面未识别，尝试弹窗确定/返回大厅" % round_no)
            _remediate_unknown(stop_ev, log, round_no, dims)
            t_unknown = None
            continue
        stop_ev.wait(0.15)
    else:
        return "stopped"
    if stop_ev.is_set():
        return "stopped"
    log("第%d局：选卡界面，点 A（开始匹配）" % round_no)

    # ---- 阶段 0b：点 A，等选卡界面消失 ----
    t_a = time.time()          # 上分模式等待时间从“按下匹配”这一刻算起
    tap_rel(dims, "A")
    stop_ev.wait(0.45)
    left = False
    deadline = time.time() + 6.0
    while time.time() < deadline and not stop_ev.is_set():
        try:
            raw, sc, dims, _hit = grab()
        except Exception:
            stop_ev.wait(0.3)
            continue
        if sc["surrender_startmatch.png"] < TH:
            left = True
            break
        an = _detect_anomaly(sc)
        if an:
            _handle_anomaly(an, dims, stop_ev, log, round_no)
            _remediate_unknown(stop_ev, log, round_no, dims)
            return "stopped" if stop_ev.is_set() else "back"
        stop_ev.wait(0.3)
    if stop_ev.is_set():
        return "stopped"
    if not left:
        log("第%d局：点 A 后选卡界面没消失（可能卡住），尝试弹窗确认/返回大厅" % round_no)
        _remediate_unknown(stop_ev, log, round_no, dims)
        return "stopped" if stop_ev.is_set() else "back"
    if delay > 0:
        log("第%d局：进入匹配，上分模式等待 %.0f 秒（从按下匹配算起）后开始 空格/B 循环" % (round_no, delay))
    else:
        log("第%d局：进入匹配，开始 空格/B 循环" % round_no)

    # ---- 阶段一/二：按键线程 + 画面监控 ----
    key_stop = threading.Event()
    st = {"phase": 0 if delay > 0 else 1, "pre": 0, "c": 0, "t_phase": t_a,
          "t_p2": 0.0, "hold": False, "t_unk": time.time()}
    kdims = {"wh": dims}

    def spam():
        seq = ("space", "B")
        i = 0
        while not key_stop.is_set():
            try:
                if not st["hold"]:
                    if st["phase"] == 1:
                        tap_rel(kdims["wh"], seq[i % 2])
                        i += 1
                        st["pre"] += 1
                    elif st["phase"] == 2:
                        # 结算确认双候选：先点金锅页位置，2.2s 没回大厅再点钻锅页位置
                        tap_rel(kdims["wh"], _confirm_name(st["t_p2"]))
                        st["c"] += 1
                    # phase 0：上分模式等待中，先不按键
            except Exception:
                pass
            key_stop.wait(0.11)

    th = threading.Thread(target=spam, daemon=True)
    th.start()

    ended = None
    t1 = time.time()
    last_popup = 0.0
    while not stop_ev.is_set():
        if time.time() - t1 > max(ROUND_LIMIT, delay + 70.0):
            ended = "timeout"
            break
        try:
            raw, sc, dims, hit = grab()
        except Exception:
            stop_ev.wait(0.25)
            continue
        kdims["wh"] = dims
        now = time.time()
        if st["phase"] == 0 and now - st["t_phase"] >= delay:
            st["phase"] = 1
            log("第%d局：等待结束（按下匹配起 %.0f 秒），开始 空格/B 循环" % (
                round_no, now - st["t_phase"]))
        if st["phase"] in (0, 1):
            # 结算画面：失败（surrender_result）/ 胜利·晋升（底部绿色 确认 = surrender_ok）
            # / 胜利画面的大“胜利”字样（surrender_victory）
            # 都识别 → 切到只点结算确认，不再按 空格/B
            if (sc["surrender_result.png"] >= TH or sc["surrender_ok.png"] >= TH
                    or sc["surrender_victory.png"] >= TH):
                st["phase"] = 2
                st["t_p2"] = now
                st["t_unk"] = now
                log("第%d局：检测到结算 → 改为只点结算确认" % round_no)
            elif sc["surrender_arena.png"] >= TH:
                ended = "back"
                break
            elif sc["surrender_startmatch.png"] >= TH:
                ended = "back"
                break
            elif _detect_anomaly(sc):
                an = _detect_anomaly(sc)
                key, msg = ANOMALIES[an]
                st["hold"] = True
                try:
                    tap_rel(dims, key)
                except Exception:
                    pass
                log("第%d局：%s" % (round_no, msg))
                stop_ev.wait(0.5)
                st["hold"] = False
                if an in NEED_HALL:
                    # 关掉弹窗后确保回大厅重走（原匹配/帧数过低要在选卡界面点返回箭头）
                    _remediate_unknown(stop_ev, log, round_no, dims)
                st["t_unk"] = time.time()
            elif hit and now - last_popup > 1.5:
                # 超时 / 连接失败等弹窗：点“确定”
                nm = next(iter(hit))
                x, y = hit[nm]
                last_popup = now
                try:
                    device.tap(x, y)
                except Exception:
                    pass
                log("第%d局：发现弹窗（%s），点了确定" % (round_no, nm))
                st["t_unk"] = now
        else:
            if sc["surrender_arena.png"] >= TH or sc["surrender_startmatch.png"] >= TH:
                ended = "done"
                break
            an = _detect_anomaly(sc)
            if an:
                key, msg = ANOMALIES[an]
                st["hold"] = True
                try:
                    tap_rel(dims, key)
                except Exception:
                    pass
                log("第%d局：%s" % (round_no, msg))
                stop_ev.wait(0.5)
                st["hold"] = False
                if an in NEED_HALL:
                    _remediate_unknown(stop_ev, log, round_no, dims)
                st["t_p2"] = time.time()
                continue
            if now - st["t_p2"] > 12.0:
                # 结算画面一直点不回去（比如确认按钮被别的东西挡住/位置又变了）→ 试弹窗确定
                st["t_p2"] = now
                st["hold"] = True
                log("第%d局：结算确认点不动，尝试弹窗确认" % round_no)
                _remediate_unknown(stop_ev, log, round_no, dims)
                st["hold"] = False
        # 卡住兜底：长时间没识别到任何已知画面 → 试三种弹窗的确定，必要时回大厅
        known = (sc["surrender_arena.png"] >= TH or sc["surrender_startmatch.png"] >= TH
                 or sc["surrender_result.png"] >= TH or sc["surrender_ok.png"] >= TH
                 or sc["surrender_victory.png"] >= TH or bool(hit)
                 or bool(_detect_anomaly(sc)))
        if known:
            st["t_unk"] = now
        else:
            limit_unk = 8.0 if st["phase"] == 2 else max(40.0, delay + 40.0)
            if now - st["t_unk"] > limit_unk:
                st["t_unk"] = now
                st["hold"] = True
                log("第%d局：画面长时间无法识别，尝试弹窗确认/返回大厅" % round_no)
                _remediate_unknown(stop_ev, log, round_no, dims)
                st["hold"] = False
        stop_ev.wait(0.08)

    key_stop.set()
    th.join(timeout=3.0)
    if stop_ev.is_set():
        return "stopped"
    log("第%d局：结束(%s) 空格/B=%d 次, C=%d 次, 用时 %.1fs" % (
        round_no, ended, st["pre"], st["c"], time.time() - t0))
    return ended


def run(target=30, stop_ev=None, log=None, mode="merit", wait=None):
    """循环打局，直到完成 target 局（0 = 无限）或被 stop_ev 停止。返回已完成局数。

    mode: "merit" 功德模式（选卡后立刻 空格/B）；
          "score" 上分模式（按下匹配后等 wait 秒再 空格/B）
    wait: 上分模式等待秒数（40~90，超出范围自动夹到边界；默认 40）
    """
    if target is None:
        target = 30
    mode_name, delay = MODES.get(mode, MODES["merit"])
    if mode == "score":
        try:
            w = float(wait) if wait is not None else delay
        except Exception:
            w = delay
        delay = max(WAIT_MIN, min(WAIT_MAX, w))
    try:
        target = int(target)
    except Exception:
        target = 30
    if target <= 0:
        target = 10 ** 9
    if stop_ev is None:
        stop_ev = threading.Event()
    if log is None:
        def log(s):
            pass
    td = "∞" if target >= 10 ** 9 else str(target)
    log("模式：%s%s" % (mode_name, ("，等待 %.0f 秒（从按下匹配算起）" % delay) if delay > 0 else ""))
    # 开跑前检测模拟器分辨率是否为 16:9；不是就提示修改并停止
    ASPECT_WARNING["dims"] = None
    try:
        _raw0 = device.grab()
        _h0, _w0 = _raw0.shape[:2]
        if _w0 and _h0 and abs(_w0 / float(_h0) - 16.0 / 9.0) > 0.02:
            ASPECT_WARNING["dims"] = (_w0, _h0)
            log("检测到模拟器分辨率为 %d×%d，不是 16:9！请把模拟器分辨率改成 16:9（如 1280×720）后再开始。" % (_w0, _h0))
            return 0
    except Exception:
        pass
    n = 0
    round_no = 0
    while n < target and not stop_ev.is_set():
        round_no += 1
        try:
            res = _run_round(stop_ev, log, round_no, delay)
        except Exception as e:
            log("第%d局异常：%r" % (round_no, e))
            stop_ev.wait(1.0)
            continue
        if res == "stopped":
            break
        if res == "done":
            n += 1
            log("已投降 %d/%s 局" % (n, td))
        else:
            stop_ev.wait(0.5)
    if not stop_ev.is_set() and n >= target:
        log("完成目标：%d/%s 局" % (n, td))
    return n


def gui():
    import queue
    import tkinter as tk
    from tkinter import messagebox
    import adb_discovery

    # 让任务栏把本程序当成独立应用（否则任务栏按钮会显示 pythonw 的 python 图标）
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PvZ2AutoSurrender.Tk")
    except Exception:
        pass

    root = tk.Tk()
    root.title(APP_NAME + " · 功德模式")
    root.geometry("480x650")
    root.resizable(False, False)

    # 窗口图标 + 背景（图片来自 assets 目录；缺失时静默跳过）
    try:
        _ico = BASE / "assets" / "auto_icon.ico"
        if not _ico.exists():
            raise FileNotFoundError(str(_ico))
        root.iconbitmap(default=str(_ico))
    except Exception:
        try:
            _icon = tk.PhotoImage(file=str(BASE / "assets" / "auto_icon.png"))
            root.iconphoto(True, _icon)
            root._icon_ref = _icon
        except Exception:
            pass
    try:
        _bg = tk.PhotoImage(file=str(BASE / "assets" / "gui_bg.png"))
        _bg_label = tk.Label(root, image=_bg, bd=0, highlightthickness=0)
        _bg_label.place(x=0, y=0, width=480, height=200)
        root._bg_ref = _bg
    except Exception:
        pass

    # 主页面提示语
    tk.Label(root, text="提示：先积攒功德然后上分更快", fg="#c0392b", bg="#fff7e6",
             font=("Microsoft YaHei", 10, "bold"), padx=6, pady=2).place(x=10, y=206, width=460, height=26)
    tk.Label(root, text="注意：模拟器分辨率需设为 16:9（如 1280×720），其他比例会识别失败", fg="#1f5fd0",
             bg="#eef6ff", font=("Microsoft YaHei", 9), padx=6, pady=1).place(x=10, y=232, width=460, height=22)

    q = queue.Queue()
    st = {"running": False, "stop": threading.Event(), "target": 30}
    mode_var = tk.StringVar(value="功德模式")
    wait_var = tk.StringVar(value="40")
    status_var = tk.StringVar(value="未开始（功德模式）")

    def mode_is_score():
        return mode_var.get() == "上分模式"

    def on_mode(*_a):
        m = mode_var.get()
        root.title(APP_NAME + " · " + m)
        wait_spin.configure(state="normal" if (mode_is_score() and not st["running"]) else "disabled")
        if not st["running"]:
            status_var.set("未开始（%s）" % m)

    mframe = tk.Frame(root)
    mframe.place(x=10, y=258, width=460, height=30)
    tk.Label(mframe, text="模式：").pack(side="left")
    rb_merit = tk.Radiobutton(mframe, text="功德模式", variable=mode_var, value="功德模式", command=on_mode)
    rb_merit.pack(side="left", padx=(4, 12))
    rb_score = tk.Radiobutton(mframe, text="上分模式", variable=mode_var, value="上分模式", command=on_mode)
    rb_score.pack(side="left")

    wframe = tk.Frame(root)
    wframe.place(x=10, y=290, width=460, height=30)
    tk.Label(wframe, text="上分模式等待时间：").pack(side="left")
    wait_spin = tk.Spinbox(wframe, from_=int(WAIT_MIN), to=int(WAIT_MAX), increment=5,
                           width=5, textvariable=wait_var, state="disabled")
    wait_spin.pack(side="left", padx=(2, 4))
    tk.Label(wframe, text="秒（%d~%d）" % (WAIT_MIN, WAIT_MAX)).pack(side="left")
    tk.Label(root, text="等待时间从按下“开始匹配”后算起；模拟器/对局加载慢的建议把时间调大（最多 %d 秒）。" % WAIT_MAX,
             fg="#555", wraplength=440, justify="left").place(x=10, y=320, width=460, height=44)

    row = tk.Frame(root)
    row.place(x=10, y=366, width=460, height=50)
    tk.Label(row, text="目标局数（0 = 无限，直到按停止）").pack(anchor="w")
    tv = tk.Entry(row, width=10)
    tv.insert(0, "30")
    tv.pack(side="left", pady=4)

    btns = tk.Frame(root)
    btns.place(x=10, y=418, width=460, height=30)
    tk.Label(root, textvariable=status_var, anchor="w", fg="#2255aa").place(x=10, y=450, width=460, height=20)

    logbox = tk.Text(root, height=10, state="disabled", font=("Consolas", 9))
    logbox.place(x=10, y=472, width=460, height=160)

    def ui_log(msg):
        # 任何线程都可以调用：只放进队列，由主线程 poll 写入界面
        q.put(("log", time.strftime("%H:%M:%S ") + str(msg)))

    def append_log(line):
        logbox.configure(state="normal")
        logbox.insert("end", line + "\n")
        logbox.see("end")
        logbox.configure(state="disabled")

    def set_running(on):
        st["running"] = on
        start_btn.configure(state="disabled" if on else "normal")
        stop_btn.configure(state="normal" if on else "disabled")
        rb_merit.configure(state="disabled" if on else "normal")
        rb_score.configure(state="disabled" if on else "normal")
        wait_spin.configure(state="normal" if (not on and mode_is_score()) else "disabled")

    def ask_connection(conns):
        """多个连接时弹窗让用户选；返回选中的连接 dict 或 None。"""
        top = tk.Toplevel(root)
        top.title("选择 ADB 连接")
        top.transient(root)
        top.grab_set()
        tk.Label(top, text="检测到多个 ADB 连接，请选择：").pack(anchor="w", padx=10, pady=(8, 2))
        lb = tk.Listbox(top, height=min(8, len(conns)), width=70)
        for i, c in enumerate(conns):
            lb.insert("end", "%d. %s" % (i + 1, adb_discovery.format_connection(c)))
        lb.selection_set(0)
        lb.pack(fill="both", expand=True, padx=10, pady=4)
        res = {"idx": None}

        def ok(_evt=None):
            sel = lb.curselection()
            res["idx"] = sel[0] if sel else 0
            top.destroy()

        def cancel():
            res["idx"] = None
            top.destroy()

        lb.bind("<Double-Button-1>", ok)
        f = tk.Frame(top)
        f.pack(pady=(0, 8))
        tk.Button(f, text="确定", command=ok).pack(side="left", padx=4)
        tk.Button(f, text="取消", command=cancel).pack(side="left", padx=4)
        root.wait_window(top)
        return None if res["idx"] is None else conns[res["idx"]]

    def worker_run(target, mode, wait):
        try:
            n = run(target, st["stop"], ui_log, mode, wait)
        except Exception as e:
            ui_log("运行出错：%r" % (e,))
            n = 0
        q.put(("run_done", n, st["stop"].is_set()))

    def worker_discover(target, mode, wait):
        try:
            ui_log("检测 adb.exe ...")
            adb_exe = adb_discovery.find_adb_exe(out_fn=ui_log)
            ui_log("检测 ADB 连接 ...")
            conns = adb_discovery.discover_connections(adb_exe, out_fn=ui_log)
            q.put(("discovered", adb_exe, conns, target, mode, wait))
        except Exception as e:
            ui_log("检测 ADB 出错：%r" % (e,))
            q.put(("fatal", "检测 ADB 出错：%r" % (e,)))

    def start():
        if st["running"]:
            return
        try:
            k = int(tv.get().strip() or "30")
        except Exception:
            k = 30
        mode_name = mode_var.get()
        mode = "score" if mode_name == "上分模式" else "merit"
        wait_s = int(WAIT_MIN)
        if mode == "score":
            try:
                wait_s = int(round(float(wait_var.get().strip())))
            except Exception:
                wait_s = int(WAIT_MIN)
            wait_s = max(int(WAIT_MIN), min(int(WAIT_MAX), wait_s))
            wait_var.set(str(wait_s))
        st["stop"].clear()
        st["target"] = k
        set_running(True)
        status_var.set("正在检测 ADB…")
        extra = ("，等待 %d 秒（从按下匹配算起）" % wait_s) if mode == "score" else ""
        ui_log("开始：目标 %s 局，模式：%s%s" % ("∞" if k <= 0 else k, mode_name, extra))
        threading.Thread(target=worker_discover, args=(k, mode, wait_s), daemon=True).start()

    def stop_now():
        if st["running"]:
            st["stop"].set()
            status_var.set("正在停止…")
            ui_log("已请求停止")

    def poll():
        try:
            while True:
                item = q.get_nowait()
                kind = item[0]
                if kind == "log":
                    append_log(item[1])
                    status_var.set(item[1][11:] if len(item[1]) > 11 else item[1])
                elif kind == "discovered":
                    _k, adb_exe, conns, target = item[0], item[1], item[2], item[3]
                    mode = item[4] if len(item) > 4 else "merit"
                    wait = item[5] if len(item) > 5 else None
                    if not conns:
                        ui_log("未检测到可用的 ADB 连接：请确认模拟器已启动、游戏已打开。")
                        set_running(False)
                        status_var.set("未检测到 ADB 连接")
                        continue
                    conn = conns[0] if len(conns) == 1 else ask_connection(conns)
                    if conn is None:
                        ui_log("未选择连接，已取消。")
                        set_running(False)
                        status_var.set("已取消")
                        continue
                    try:
                        adb_discovery.activate(adb_exe, conn)
                    except Exception as e:
                        ui_log("写回 ADB 配置失败：%r" % (e,))
                    ui_log("使用连接：%s" % conn.get("serial"))
                    status_var.set("运行中…")
                    threading.Thread(target=worker_run, args=(target, mode, wait), daemon=True).start()
                elif kind == "fatal":
                    ui_log(item[1])
                    set_running(False)
                    status_var.set("出错")
                elif kind == "run_done":
                    n, was_stopped = item[1], item[2]
                    ui_log(("已停止，本次完成 %d 局" if was_stopped else "本轮结束，共完成 %d 局") % n)
                    dims = ASPECT_WARNING.get("dims")
                    bad = bool(n == 0 and not was_stopped and dims)
                    status_var.set("分辨率不是 16:9" if bad else ("已停止" if was_stopped else "完成"))
                    set_running(False)
                    if bad:
                        w0, h0 = dims
                        messagebox.showwarning(
                            "分辨率不是 16:9",
                            "检测到模拟器分辨率为 %d×%d，不是 16:9！\n\n请把模拟器分辨率改成 16:9（如 1280×720）后再开始。" % (w0, h0))
        except queue.Empty:
            pass
        root.after(100, poll)

    start_btn = tk.Button(btns, text="▶ 开始自动投降", command=start)
    start_btn.pack(side="left", padx=(0, 6))
    stop_btn = tk.Button(btns, text="■ 停止", command=stop_now, state="disabled")
    stop_btn.pack(side="left")

    root.after(100, poll)
    root.mainloop()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        import adb_discovery
        adb_discovery.setup(interactive=False, out_fn=print)
        _mode = "score" if len(sys.argv) > 2 and sys.argv[2] in ("score", "上分", "上分模式") else "merit"
        _wait = int(sys.argv[3]) if len(sys.argv) > 3 else None
        _n = run(int(sys.argv[1]), log=lambda s: print(time.strftime("%H:%M:%S"), s, flush=True),
                 mode=_mode, wait=_wait)
        print(_n)
    else:
        gui()
