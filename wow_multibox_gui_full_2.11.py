# wow_multibox_gui_full.py
# 依赖：pip install pywin32 mss numpy
# 说明（按你最新要求）：
# - ✅ 4K 用微软雅黑16号；2.5K/1080p 等比例缩小（字体+按钮尺寸整体缩放）
# - ✅ btn_caps / btn_f12 及所有 button 大小随分辨率缩放
# - ✅ 移除“设为主窗(置顶)”按钮及相关代码，仅保留“上移/下移”
# - ✅ 新增第三个 Tab：“客制化”
# - ✅ 客制化功能一：方向键映射两套配置（默认配置1：左右->S/F；配置2：左右->A/D；上下保持原键），且可保存/读取
# - ✅ 客制化功能二：治疗爆发键（默认 K），当治疗 pick(3) 有结果时，在 process_heal 中最前输出一次爆发键（可保存/读取）
# - ✅ 新增规则：按下B的功能在 Shift+B 时不实施（不广播、不触发Down宏）
# - ✅ 所有窗体位置/大小基准改为 WorkArea(屏幕-任务栏)：以“可用屏幕高度(扣掉任务栏)”计算 2/3 与 1/3
# - ✅ 新增：屏幕顶部额外留 2px；GUI 下缘紧贴任务栏上缘
# - ✅【本次修复】当“未加载WA profile”时，如果该行角色=“输出”且 Caps输出=ON：
#       仍然会发送该行“滚键盘”(a_var，如 IULK) + “填充键”(b_var，如 1 或 9)。
#       （等价于：输出模式无WA时退化为“滚键盘+填充键”）

import ctypes
import json
import os
import sys
import threading
import time
import random
import tkinter as tk
from tkinter import ttk
import tkinter.font as tkfont

import win32gui
import win32con

import numpy as np
import mss


# ===========================
# DPI Aware（保留：防止 150% 缩放导致尺寸错误）
# ===========================
def enable_dpi_awareness():
    user32_ = ctypes.windll.user32
    try:
        user32_.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        return
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        user32_.SetProcessDPIAware()
    except Exception:
        pass


enable_dpi_awareness()


# ===========================
# 配置文件路径（✅已更新）
# ===========================
def _is_writable_dir(d: str) -> bool:
    try:
        os.makedirs(d, exist_ok=True)
        test = os.path.join(d, ".__wtest__")
        with open(test, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(test)
        return True
    except Exception:
        return False


def get_app_dir() -> str:
    # PyInstaller: sys.frozen=True，sys.executable 是 exe 路径
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_config_path(filename: str = "wow_multibox_config.json") -> str:
    # 1) 优先：脚本/EXE 同目录（你最常用）
    primary_dir = get_app_dir()
    if _is_writable_dir(primary_dir):
        return os.path.join(primary_dir, filename)

    # 2) 回退：LocalAppData（更稳，不会因权限写失败）
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
    fallback_dir = os.path.join(local, "NetEaseYouAi")
    os.makedirs(fallback_dir, exist_ok=True)
    return os.path.join(fallback_dir, filename)


# ===========================
# Win32 / 屏幕工具
# ===========================
user32 = ctypes.windll.user32


def get_screen_size():
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


# ✅ Work Area：自动扣掉任务栏/停靠栏后的可用区域
SPI_GETWORKAREA = 0x0030


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def get_work_area():
    rect = RECT()
    ok = user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    if not ok:
        sw, sh = get_screen_size()
        return 0, 0, sw, sh
    return rect.left, rect.top, rect.right, rect.bottom


def get_usable_screen_metrics():
    """
    返回：
      sw, sh                : 物理屏幕分辨率
      wl, wt, usable_w, usable_h : 工作区左上角 + 可用宽高（已扣掉任务栏/停靠栏）
      taskbar_thickness_x   : 近似任务栏厚度（sh - usable_h）
    """
    sw, sh = get_screen_size()
    wl, wt, wr, wb = get_work_area()
    usable_w = max(1, wr - wl)
    usable_h = max(1, wb - wt)
    taskbar_thickness_x = max(0, sh - usable_h)  # 任务栏在底部时≈厚度
    return sw, sh, wl, wt, usable_w, usable_h, taskbar_thickness_x


def rect_wh(l, t, r, b):
    return r - l, b - t


def get_outer_rect(hwnd):
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    w, h = rect_wh(l, t, r, b)
    return l, t, r, b, w, h


def get_client_size(hwnd):
    cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
    return (cr - cl), (cb - ct)


def get_client_rect_screen(hwnd):
    cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
    cw = cr - cl
    ch = cb - ct
    x0, y0 = win32gui.ClientToScreen(hwnd, (0, 0))
    x1, y1 = win32gui.ClientToScreen(hwnd, (cw, ch))
    return x0, y0, x1, y1, cw, ch


def get_border_insets(hwnd):
    ol, ot, or_, ob, _, _ = get_outer_rect(hwnd)
    cl, ct, cr, cb, _, _ = get_client_rect_screen(hwnd)
    left = cl - ol
    top = ct - ot
    right = or_ - cr
    bottom = ob - cb
    return left, top, right, bottom


def enum_windows_by_title(title_keyword: str, contains: bool):
    hwnds = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        if win32gui.GetParent(hwnd) != 0:
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if contains:
            if title_keyword not in title:
                return
        else:
            if title != title_keyword:
                return
        hwnds.append(hwnd)

    win32gui.EnumWindows(cb, None)

    def sort_key(h):
        l, t, r, b = win32gui.GetWindowRect(h)
        return (t, l)

    hwnds.sort(key=sort_key)
    return hwnds


def set_window_pos_size(hwnd, x, y, w, h, activate=False):
    flags = win32con.SWP_NOZORDER
    if not activate:
        flags |= win32con.SWP_NOACTIVATE
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    win32gui.SetWindowPos(hwnd, None, int(x), int(y), int(w), int(h), flags)


# ===========================
# 客户区校准（统一取大）
# ===========================
def calibrate_client_size_ceil(hwnd, x, y, outer_w, outer_h, target_cw, target_ch, max_rounds=10):
    seen = set()
    best_any = None
    best_ceil = None

    def upd_best(ow, oh, cw, ch):
        nonlocal best_any, best_ceil
        err = abs(cw - target_cw) + abs(ch - target_ch)
        cand_any = (err, -cw, -ch, ow, oh, cw, ch)
        if best_any is None or cand_any < best_any:
            best_any = cand_any
        if cw >= target_cw and ch >= target_ch:
            cand_ceil = (err, cw, ch, ow, oh, cw, ch)
            if best_ceil is None or cand_ceil < best_ceil:
                best_ceil = cand_ceil

    set_window_pos_size(hwnd, x, y, outer_w, outer_h, activate=False)

    for _ in range(max_rounds):
        cw, ch = get_client_size(hwnd)
        upd_best(outer_w, outer_h, cw, ch)
        if cw == target_cw and ch == target_ch:
            return outer_w, outer_h, cw, ch

        key = (cw, ch)
        if key in seen:
            break
        seen.add(key)

        outer_w += (target_cw - cw)
        outer_h += (target_ch - ch)
        set_window_pos_size(hwnd, x, y, outer_w, outer_h, activate=False)

    if best_ceil is not None:
        _, _, _, ow, oh, cw, ch = best_ceil
        set_window_pos_size(hwnd, x, y, ow, oh, activate=False)
        return ow, oh, cw, ch

    _, _, _, ow, oh, cw, ch = best_any
    set_window_pos_size(hwnd, x, y, ow, oh, activate=False)
    return ow, oh, cw, ch


# ===========================
# Tk 输出重定向（线程安全）
# ===========================
class TkTextWriter:
    def __init__(self, text_widget: tk.Text, root: tk.Tk):
        self.text = text_widget
        self.root = root

    def write(self, s: str):
        if not s:
            return

        def _append():
            self.text.insert("end", s)
            self.text.see("end")

        self.root.after(0, _append)

    def flush(self):
        pass


def get_tk_toplevel_hwnd(root: tk.Tk) -> int:
    hwnd = root.winfo_id()
    parent = win32gui.GetParent(hwnd)
    return parent if parent else hwnd


# ===========================
# PostMessageW 发送键（类似 AHK ControlSend）
# ===========================
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_CAPITAL = 0x14

VK_HOME = 0x24
VK_END = 0x23

VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28

VK_TAB = 0x09
VK_SPACE = 0x20
VK_OEM_3 = 0xC0
VK_OEM_COMMA = 0xBC

VK_F4 = 0x73
VK_F5 = 0x74
VK_F6 = 0x75
VK_F7 = 0x76
VK_F9 = 0x78
VK_F10 = 0x79
VK_F11 = 0x7A
VK_F12 = 0x7B

VK_0 = 0x30
VK_1 = 0x31

EXTENDED_KEYS = {
    VK_LEFT,
    VK_RIGHT,
    VK_UP,
    VK_DOWN,
    VK_HOME,
    VK_END,
    0x21,
    0x22,  # PGUP/PGDN
    0x2D,
    0x2E,  # INS/DEL
    0xA3,
    0xA5,  # RCTRL/RMENU
}


def map_vk_token(token: str):
    t = (token or "").strip()
    if not t:
        return None
    u = t.upper()

    if u in ("`", "OEM_3"):
        return VK_OEM_3
    if u in ("HOME",):
        return VK_HOME
    if u in ("END",):
        return VK_END
    if u in ("UP",):
        return VK_UP
    if u in ("DOWN",):
        return VK_DOWN
    if u in ("LEFT",):
        return VK_LEFT
    if u in ("RIGHT",):
        return VK_RIGHT
    if u in ("TAB",):
        return VK_TAB
    if u in ("SPACE", "SPC"):
        return VK_SPACE
    if u in (",", "COMMA", "OEM_COMMA"):
        return VK_OEM_COMMA
    if u in ("CAPS", "CAPSLOCK"):
        return VK_CAPITAL
    if u in ("INS", "INSERT"):
        return 0x2D
    if u in ("PGDN", "PAGEDOWN"):
        return 0x22

    # F1~F24
    if u.startswith("F"):
        try:
            n = int(u[1:])
            if 1 <= n <= 24:
                return 0x70 + (n - 1)
        except Exception:
            pass

    # 单字符：字母/数字
    if len(u) == 1:
        ch = u
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)

    return None


def make_key_lparam(vk: int, is_keyup: bool):
    sc = user32.MapVirtualKeyW(vk, 0) & 0xFF
    repeat = 1
    extended = 1 if vk in EXTENDED_KEYS else 0
    prev = 1 if is_keyup else 0
    trans = 1 if is_keyup else 0
    lparam = (repeat & 0xFFFF) | (sc << 16) | (extended << 24) | (prev << 30) | (trans << 31)
    return lparam


def post_key(hwnd: int, vk: int, is_down: bool):
    msg = WM_KEYDOWN if is_down else WM_KEYUP
    lp = make_key_lparam(vk, is_keyup=not is_down)
    user32.PostMessageW(hwnd, msg, vk, lp)


def post_tap(hwnd: int, vk: int, gap=0.001):
    post_key(hwnd, vk, True)
    time.sleep(gap)
    post_key(hwnd, vk, False)


def post_combo_tap(hwnd: int, mods, vk: int, gap=0.001):
    for m in mods:
        post_key(hwnd, m, True)
        time.sleep(gap)
    post_tap(hwnd, vk, gap=gap)
    for m in reversed(mods):
        time.sleep(gap)
        post_key(hwnd, m, False)


# ===========================
# WA 识别初始化（mss + numpy）：用于得到 x_centers / y_centers_desc
# ===========================
TOL = 10
COARSE_TOL = 10
MIN_BLOCK = 10
MIN_SEG_LEN = 8
KEY_QUANT = 2
SQUARE_TOL_RATIO = 0.25

# 目标 RGB -> BGR（mss 是 BGRA）
COLOR_MAP = {
    1: ("BLUE", (255, 0, 0)),  # RGB(0,0,255)
    2: ("GREEN", (0, 255, 122)),  # RGB(122,255,0)
    3: ("RED", (0, 0, 255)),  # RGB(255,0,0)
}


def capture_fullscreen_mss():
    with mss.mss() as sct:
        mon = sct.monitors[1]
        shot = sct.grab(mon)
        img = np.asarray(shot, dtype=np.uint8)  # BGRA
        return img, mon["left"], mon["top"], mon["width"], mon["height"]


def cluster_1d(values, tol=6):
    if not values:
        return []
    vals = sorted(values)
    centers = []
    cur = [vals[0]]
    for v in vals[1:]:
        if abs(v - cur[-1]) <= tol:
            cur.append(v)
        else:
            centers.append(int(round(sum(cur) / len(cur))))
            cur = [v]
    centers.append(int(round(sum(cur) / len(cur))))
    return centers


def nearest_index(centers, v):
    best_i = 0
    best_d = None
    for i, c in enumerate(centers):
        d = abs(v - c)
        if best_d is None or d < best_d:
            best_d = d
            best_i = i
    return best_i, best_d


def coarse_mask_3ch_u8(B, G, R, tb, tg, tr, coarse_tol=COARSE_TOL):
    def ch_range(C, t):
        if t == 0:
            return C <= coarse_tol
        if t == 255:
            return C >= 255 - coarse_tol
        lo = max(0, t - coarse_tol)
        hi = min(255, t + coarse_tol)
        return (C >= lo) & (C <= hi)

    return ch_range(B, tb) & ch_range(G, tg) & ch_range(R, tr)


def refine_abs_on_candidates_u8(B, G, R, cand, tb, tg, tr, tol=TOL):
    if not cand.any():
        return cand
    flat = cand.ravel()
    idx = np.flatnonzero(flat)
    if idx.size == 0:
        return cand
    b = B.ravel()[idx].astype(np.int16)
    g = G.ravel()[idx].astype(np.int16)
    r = R.ravel()[idx].astype(np.int16)
    ok = (np.abs(b - tb) <= tol) & (np.abs(g - tg) <= tol) & (np.abs(r - tr) <= tol)
    out = np.zeros_like(flat, dtype=bool)
    out[idx] = ok
    return out.reshape(cand.shape)


def mask_color_2stage_u8(B, G, R, target_bgr):
    tb, tg, tr = target_bgr
    cand = coarse_mask_3ch_u8(B, G, R, tb, tg, tr, coarse_tol=COARSE_TOL)
    return refine_abs_on_candidates_u8(B, G, R, cand, tb, tg, tr, tol=TOL)


def seg_key_quant(x0, x1, quant=KEY_QUANT):
    qx0 = ((x0 + quant // 2) // quant) * quant
    qx1 = ((x1 + quant // 2) // quant) * quant
    return int(qx0), int(qx1)


def find_rects_by_rle_fuzzy(mask: np.ndarray, min_seg_len=MIN_SEG_LEN, min_rect=MIN_SEG_LEN, quant=KEY_QUANT):
    H, W = mask.shape
    active = {}
    updated_this_row = set()
    neighbor_offsets = (-quant, 0, quant)
    rects = []

    for y in range(H):
        updated_this_row.clear()
        row = mask[y].view(np.uint8)
        diff = np.diff(row, prepend=0, append=0)
        starts = np.where(diff == 1)[0]
        ends = np.where(diff == -1)[0]

        segments = []
        for x0, x1 in zip(starts, ends):
            if (x1 - x0) >= min_seg_len:
                segments.append((int(x0), int(x1)))

        for (x0, x1) in segments:
            base_k0, base_k1 = seg_key_quant(x0, x1, quant=quant)
            found_key = None
            for dx0 in neighbor_offsets:
                for dx1 in neighbor_offsets:
                    k = (base_k0 + dx0, base_k1 + dx1)
                    if k in active and k not in updated_this_row:
                        found_key = k
                        break
                if found_key is not None:
                    break

            if found_key is None:
                k = (base_k0, base_k1)
                active[k] = [x0, x1, y, y + 1]
                updated_this_row.add(k)
            else:
                ax0, ax1, ay0, ay1 = active[found_key]
                ax0 = min(ax0, x0)
                ax1 = max(ax1, x1)
                ay1 = y + 1
                nk0, nk1 = seg_key_quant(ax0, ax1, quant=quant)
                new_key = (nk0, nk1)
                if new_key != found_key:
                    del active[found_key]
                    active[new_key] = [ax0, ax1, ay0, ay1]
                    updated_this_row.add(new_key)
                else:
                    active[found_key] = [ax0, ax1, ay0, ay1]
                    updated_this_row.add(found_key)

        to_close = [k for k in list(active.keys()) if k not in updated_this_row]
        for k in to_close:
            x0, x1, y0, y1 = active[k]
            if (x1 - x0) >= min_rect and (y1 - y0) >= min_rect:
                rects.append((x0, y0, x1, y1))
            del active[k]

    for _, (x0, x1, y0, y1) in active.items():
        if (x1 - x0) >= min_seg_len and (y1 - y0) >= min_seg_len:
            rects.append((x0, y0, x1, y1))

    return rects


def build_grid_from_blocks(blocks):
    if not blocks:
        return None, [], [], []
    minx = min(b["x0"] for b in blocks)
    miny = min(b["y0"] for b in blocks)
    maxx = max(b["x1"] for b in blocks) - 1
    maxy = max(b["y1"] for b in blocks) - 1
    feature_rect = (minx, miny, maxx, maxy)

    xs = [b["cx"] for b in blocks]
    ys = [b["cy"] for b in blocks]
    x_centers = cluster_1d(xs, tol=6)
    y_centers = cluster_1d(ys, tol=6)
    y_centers_desc = sorted(y_centers, reverse=True)  # row0=底行

    rows = len(y_centers_desc)
    cols = len(x_centers)
    grid = [[0 for _ in range(cols)] for __ in range(rows)]
    priority = {0: 0, 1: 1, 2: 2, 3: 3}

    for b in blocks:
        col, dx = nearest_index(x_centers, b["cx"])
        row, dy = nearest_index(y_centers_desc, b["cy"])
        if dx <= 10 and dy <= 10:
            cur = grid[row][col]
            if priority[b["v"]] >= priority[cur]:
                grid[row][col] = b["v"]

    return feature_rect, x_centers, y_centers_desc, grid


def detect_blocks_in_window_from_fullscreen(full_bgra: np.ndarray, mon_left: int, mon_top: int, win_client_screen_bbox):
    x0, y0, x1, y1, cw, ch = win_client_screen_bbox
    lx0 = x0 - mon_left
    ly0 = y0 - mon_top
    lx1 = x1 - mon_left
    ly1 = y1 - mon_top

    H, W, _ = full_bgra.shape
    lx0c = max(0, min(W, lx0))
    lx1c = max(0, min(W, lx1))
    ly0c = max(0, min(H, ly0))
    ly1c = max(0, min(H, ly1))
    if lx1c <= lx0c or ly1c <= ly0c:
        return [], None, [], None, None, {"clipped": True}

    roi = full_bgra[ly0c:ly1c, lx0c:lx1c, :]
    B = roi[:, :, 0]
    G = roi[:, :, 1]
    R = roi[:, :, 2]

    blocks = []
    for v, (_, target_bgr) in COLOR_MAP.items():
        mask = mask_color_2stage_u8(B, G, R, target_bgr)
        rects = find_rects_by_rle_fuzzy(mask, min_seg_len=MIN_SEG_LEN, min_rect=MIN_SEG_LEN, quant=KEY_QUANT)
        for (rx0, ry0, rx1, ry1) in rects:
            bw = rx1 - rx0
            bh = ry1 - ry0
            if bw < MIN_BLOCK or bh < MIN_BLOCK:
                continue
            if abs(bw - bh) > int(max(bw, bh) * SQUARE_TOL_RATIO):
                continue
            cx = rx0 + bw // 2
            cy = ry0 + bh // 2
            blocks.append({"v": v, "x0": rx0, "y0": ry0, "x1": rx1, "y1": ry1, "cx": cx, "cy": cy})

    if not blocks:
        return [], None, [], None, None, {"clipped": False, "roi_size": (roi.shape[1], roi.shape[0])}

    feature_rect, x_centers, y_centers_desc, grid = build_grid_from_blocks(blocks)
    return blocks, feature_rect, grid, x_centers, y_centers_desc, {"clipped": False, "roi_size": (roi.shape[1], roi.shape[0])}


def format_grid_for_log(grid):
    if not grid:
        return "（空）"
    rows = len(grid)
    cols = len(grid[0]) if rows else 0
    lines = []
    lines.append(f"网格尺寸：{rows}行 x {cols}列（row0=底行；(1,1)=左下角）")
    lines.append("显示（从顶到下）:")
    for r in range(rows - 1, -1, -1):
        lines.append("  " + " ".join(str(v) for v in grid[r]))
    return "\n".join(lines)


# ===========================
# 快速刷新：3x3 中心区域判断（你要求）
# ===========================
def classify_patch_3x3(roi_bgra: np.ndarray, x: int, y: int, tol=TOL):
    h, w = roi_bgra.shape[:2]
    x0 = max(0, x - 1)
    x1 = min(w, x + 2)
    y0 = max(0, y - 1)
    y1 = min(h, y + 2)
    patch = roi_bgra[y0:y1, x0:x1, :3].astype(np.int16)  # BGR
    if patch.size == 0:
        return 0

    best_v = 0
    best_cnt = 0
    total = patch.shape[0] * patch.shape[1]

    for v, (_, bgr) in COLOR_MAP.items():
        tb, tg, tr = bgr
        diff = np.abs(patch - np.array([tb, tg, tr], dtype=np.int16))
        ok = (diff[:, :, 0] <= tol) & (diff[:, :, 1] <= tol) & (diff[:, :, 2] <= tol)
        cnt = int(ok.sum())
        if cnt > best_cnt:
            best_cnt = cnt
            best_v = v

    if best_cnt >= max(1, int(total * 0.55)):
        return best_v
    return 0


def fast_update_grid_from_fullscreen(full_bgra: np.ndarray, mon_left: int, mon_top: int, client_bbox_screen, x_centers, y_centers_desc):
    x0, y0, x1, y1, cw, ch = client_bbox_screen
    lx0 = x0 - mon_left
    ly0 = y0 - mon_top
    lx1 = x1 - mon_left
    ly1 = y1 - mon_top

    H, W, _ = full_bgra.shape
    lx0c = max(0, min(W, lx0))
    lx1c = max(0, min(W, lx1))
    ly0c = max(0, min(H, ly0))
    ly1c = max(0, min(H, ly1))
    if lx1c <= lx0c or ly1c <= ly0c:
        return None

    roi = full_bgra[ly0c:ly1c, lx0c:lx1c, :]  # BGRA
    rows = len(y_centers_desc)
    cols = len(x_centers)
    grid = [[0 for _ in range(cols)] for __ in range(rows)]

    for r, cy in enumerate(y_centers_desc):
        for c, cx in enumerate(x_centers):
            grid[r][c] = classify_patch_3x3(roi, int(cx), int(cy), tol=TOL)

    return grid


# ===========================
# GetAsyncKeyState 轮询
# ===========================
def _is_key_down(vk: int) -> bool:
    return (user32.GetAsyncKeyState(vk) & 0x8000) != 0


class AsyncKeyPoller:
    def __init__(self, app, interval_sec=0.01):
        self.app = app
        self.interval = interval_sec
        self._stop = threading.Event()
        self._t = None
        self._prev = {}  # vk -> bool

    def start(self):
        if self._t and self._t.is_alive():
            return
        self._stop.clear()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        self.app.log("[POLL] started (GetAsyncKeyState).")

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                pass
            time.sleep(self.interval)

    def tick(self):
        wow_hwnds = self.app.get_wow_hwnds_snapshot()
        fg = win32gui.GetForegroundWindow()
        wow_active = fg in wow_hwnds if wow_hwnds else False

        # F12 始终监听（挂起/恢复）
        watch = {VK_F12}

        # 非挂起才监听其余
        if not self.app.is_suspended():
            watch |= {VK_CAPITAL, VK_F4, VK_0, VK_OEM_3, VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN}
            watch |= self.app.get_global_vk_set_snapshot()

        # 只在“WoW前台”时处理广播与 Caps/F4/`/方向键/0
        for vk in list(watch):
            down = _is_key_down(vk)
            prev = self._prev.get(vk, False)
            if down == prev:
                continue
            self._prev[vk] = down

            if vk == VK_F12:
                if not down:
                    self.app.root.after(0, self.app.toggle_suspend_from_hotkey)
                continue

            if not wow_active:
                continue
            if self.app.is_suspended():
                continue

            if down:
                self.app.on_key_transition(vk, is_down=True)
            else:
                self.app.on_key_transition(vk, is_down=False)


# ===========================
# 主应用
# ===========================
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("网易有爱")

        # ---------- 缩放（字体+按钮） ----------
        self.ui_scale = self._calc_ui_scale()
        self._ui_family = "微软雅黑"
        self._ui_font_size = self._calc_font_size()
        self.apply_global_font(self._ui_family, self._ui_font_size)

        # ttk 样式（背景跟随 Caps）
        self.style = ttk.Style()
        self.default_bg = self.root.cget("bg")
        self._apply_bg_to_ttk(self.default_bg)

        # ---------- 数据 ----------
        self._lock = threading.Lock()
        self.wow_hwnds = []
        self.wa_profiles = {}  # hwnd -> {feature_rect,x_centers,y_centers_desc}
        self.global_vk_set = set()

        # 配置加载暂存（按 index 存）
        self._loaded_wa_profiles_by_index = None

        # ---------- 运行控制 ----------
        self.scan_interval_ms_var = tk.StringVar(value="100")
        self.key_delay_min_var = tk.StringVar(value="5")  # ms
        self.key_delay_max_var = tk.StringVar(value="50")  # ms
        self.caps_toggle_heal_var = tk.BooleanVar(value=False)  # Caps 按下时是否同时关闭治疗
        self.output_on = False
        self.heal_on = False
        self.suspend_on = False
        self.f7_anti_afk_on = False
        self._resume_state = {"output": False, "heal": False, "f7": False}
        self.f7_last_time = {}  # hwnd -> last_tap_time

        # ✅ Shift+B 时屏蔽 B（用于同时屏蔽 keydown/keyup，避免只发了 keyup）
        self._b_suppressed = False

        # ---------- 客制化（新增） ----------
        # 功能一：方向键映射配置：默认=1
        # 配置1：左右->S/F；上下保持原键（对除 active 外）
        # 配置2：左右->A/D；上下保持原键（对除 active 外）
        self.arrow_map_mode_var = tk.IntVar(value=1)

        # 功能二：治疗爆发键（默认K）
        self.heal_burst_key_var = tk.StringVar(value="K")

        self.worker_thread = None
        self.worker_stop = threading.Event()

        # Notebook
        self.nb = ttk.Notebook(root)
        self.nb.pack(fill="both", expand=True)

        self.tab_init = ttk.Frame(self.nb)
        self.nb.add(self.tab_init, text="初始化")

        self.tab_pump = ttk.Frame(self.nb)
        self.nb.add(self.tab_pump, text="使劲抽")

        self.tab_custom = ttk.Frame(self.nb)
        self.nb.add(self.tab_custom, text="客制化")

        # -------------------
        # 初始化 Tab UI
        # -------------------
        frm = ttk.Frame(self.tab_init, padding=int(round(12 * self.ui_scale)))
        frm.pack(fill="both", expand=True)

        row_title = ttk.Frame(frm)
        row_title.pack(fill="x", pady=(0, int(round(8 * self.ui_scale))))

        self.keyword_var = tk.StringVar(value="魔兽世界")
        self.contains_var = tk.BooleanVar(value=True)

        # 默认全局按键（加入 , B 0 SPACE T TAB INS PGDN）
        self.global_keys_var = tk.StringVar(value="Y H B J F9 F10 F11 0 SPACE , T TAB INS PGDN")

        ttk.Label(row_title, text="窗口标题：").pack(side="left")
        self.ent_title = ttk.Entry(row_title, textvariable=self.keyword_var, width=16)
        self.ent_title.pack(side="left", padx=(int(round(6 * self.ui_scale)), int(round(8 * self.ui_scale))))
        ttk.Checkbutton(row_title, text="包含匹配", variable=self.contains_var).pack(
            side="left", padx=(0, int(round(10 * self.ui_scale)))
        )

        ttk.Label(row_title, text="全局按键：").pack(side="left")
        self.ent_global = ttk.Entry(row_title, textvariable=self.global_keys_var, width=30)
        self.ent_global.pack(side="left", padx=(int(round(6 * self.ui_scale)), 0), fill="x", expand=True)

        row_interval = ttk.Frame(frm)
        row_interval.pack(fill="x", pady=(0, int(round(8 * self.ui_scale))))
        ttk.Label(row_interval, text="扫描间隔毫秒").pack(side="left")
        self.ent_interval = ttk.Entry(row_interval, textvariable=self.scan_interval_ms_var, width=16)
        self.ent_interval.pack(side="left", padx=(int(round(6 * self.ui_scale)), 0), fill="x", expand=True)

        row_key_delay = ttk.Frame(frm)
        row_key_delay.pack(fill="x", pady=(0, int(round(8 * self.ui_scale))))
        ttk.Label(row_key_delay, text="按键间随机延迟(ms)").pack(side="left")
        self.ent_delay_min = ttk.Entry(row_key_delay, textvariable=self.key_delay_min_var, width=6)
        self.ent_delay_min.pack(side="left", padx=(int(round(6 * self.ui_scale)), 0))
        ttk.Label(row_key_delay, text="~").pack(side="left", padx=int(round(4 * self.ui_scale)))
        self.ent_delay_max = ttk.Entry(row_key_delay, textvariable=self.key_delay_max_var, width=6)
        self.ent_delay_max.pack(side="left", padx=(0, 0))

        row_caps_option = ttk.Frame(frm)
        row_caps_option.pack(fill="x", pady=(0, int(round(8 * self.ui_scale))))
        ttk.Checkbutton(row_caps_option, text="Caps 按键关闭时同时停止治疗", variable=self.caps_toggle_heal_var).pack(
            side="left"
        )

        row_btn = ttk.Frame(frm)
        row_btn.pack(fill="x", pady=(0, int(round(10 * self.ui_scale))))
        ttk.Button(row_btn, text="刷新窗口列表", command=self.on_refresh_windows).pack(side="left")
        ttk.Button(row_btn, text="一键平铺WoW窗口", command=self.on_layout_clicked).pack(
            side="left", padx=(int(round(10 * self.ui_scale)), 0)
        )
        ttk.Button(row_btn, text="识别WA色块坐标", command=self.on_scan_clicked).pack(
            side="left", padx=(int(round(10 * self.ui_scale)), 0)
        )
        ttk.Button(row_btn, text="保存配置", command=self.on_save_config).pack(
            side="left", padx=(int(round(10 * self.ui_scale)), 0)
        )
        ttk.Button(row_btn, text="读取配置", command=self.on_load_config).pack(
            side="left", padx=(int(round(10 * self.ui_scale)), 0)
        )

        # 窗口排序区
        sort_box = ttk.Labelframe(frm, text="窗口序号调整（影响 1号主窗/2-6+从窗）", padding=int(round(8 * self.ui_scale)))
        sort_box.pack(fill="x", pady=(0, int(round(10 * self.ui_scale))))
        row_sort = ttk.Frame(sort_box)
        row_sort.pack(fill="x")

        self.lb_windows = tk.Listbox(row_sort, height=5, font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))))
        self.lb_windows.pack(side="left", fill="both", expand=True)

        sort_btns = ttk.Frame(row_sort)
        sort_btns.pack(side="left", padx=(int(round(10 * self.ui_scale)), 0), fill="y")
        ttk.Button(sort_btns, text="上移", command=self.on_move_up).pack(fill="x", pady=(0, int(round(6 * self.ui_scale))))
        ttk.Button(sort_btns, text="下移", command=self.on_move_down).pack(fill="x", pady=(0, int(round(6 * self.ui_scale))))
        # ✅ 移除“设为主窗(置顶)”按钮及相关代码

        ttk.Label(frm, text="输出日志：").pack(anchor="w", pady=(int(round(6 * self.ui_scale)), 0))
        text_frame = ttk.Frame(frm)
        text_frame.pack(fill="both", expand=True)

        self.text = tk.Text(text_frame, wrap="word", height=14, font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))))
        self.text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(text_frame, orient="vertical", command=self.text.yview)
        scroll.pack(side="right", fill="y")
        self.text.configure(yscrollcommand=scroll.set)
        self.writer = TkTextWriter(self.text, self.root)

        # -------------------
        # 使劲抽 Tab UI
        # -------------------
        pump = ttk.Frame(self.tab_pump, padding=int(round(12 * self.ui_scale)))
        pump.pack(fill="both", expand=True)

        self.win_rows = []
        for i in range(1, 11):
            line = ttk.Frame(pump)
            line.pack(fill="x", pady=(0, int(round(6 * self.ui_scale))))

            ttk.Label(line, text=f"{i}号窗:").pack(side="left")
            role_var = tk.StringVar(value="输出" if i in (1, 3) else "治疗")
            cb = ttk.Combobox(line, values=["输出", "治疗", "滚键盘"], textvariable=role_var, width=6, state="readonly")
            cb.pack(side="left", padx=(int(round(6 * self.ui_scale)), int(round(10 * self.ui_scale))))

            ttk.Label(line, text="滚键盘:").pack(side="left")
            a_var = tk.StringVar(value="LUKI" if i in (1, 3) else "LUI")
            ent_a = ttk.Entry(line, textvariable=a_var, width=10)
            ent_a.pack(side="left", padx=(int(round(6 * self.ui_scale)), int(round(10 * self.ui_scale))))

            ttk.Label(line, text="填充键:").pack(side="left")
            b_var = tk.StringVar(value="1" if i in (1, 3) else "9")
            ent_b = ttk.Entry(line, textvariable=b_var, width=5)
            ent_b.pack(side="left", padx=(int(round(6 * self.ui_scale)), int(round(10 * self.ui_scale))))

            c_var = tk.StringVar(value="")
            ent_c = ttk.Entry(line, textvariable=c_var)
            ent_c.pack(side="left", padx=(int(round(6 * self.ui_scale)), 0), fill="x", expand=True)

            row_dict = {
                "frame": line,
                "role_var": role_var,
                "a_var": a_var,
                "b_var": b_var,
                "c_var": c_var,
                "cb": cb,
                "ent_a": ent_a,
                "ent_b": ent_b,
                "ent_c": ent_c,
                "index": i - 1,  # 0-based index
            }
            self.win_rows.append(row_dict)

            cb.bind("<<ComboboxSelected>>", lambda evt, idx=i - 1: self.on_role_changed(idx))

        # 底部大按钮（用 place 固定像素）
        self.bottom = tk.Frame(pump, height=self._scale_i(110), bg=self.default_bg)
        self.bottom.pack(side="bottom", fill="x", pady=(int(round(12 * self.ui_scale)), 0))
        self.bottom.pack_propagate(False)

        self.btn_caps = tk.Button(self.bottom, text="Caps\n输出", font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))), bg="#E5F1FB", command=self.toggle_caps_output)
        self.btn_f4 = tk.Button(self.bottom, text="F4\n治疗", font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))), bg="#E5F1FB", command=self.toggle_f4_heal)
        self.btn_f5 = tk.Button(self.bottom, text="F5\n一键分散", font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))), bg="#E5F1FB", command=lambda: self.broadcast_tap_to_all("F5"))
        self.btn_f6 = tk.Button(self.bottom, text="F6\n冠军试炼", font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))), bg="#E5F1FB", command=lambda: self.broadcast_tap_to_all("F6"))
        self.btn_f7 = tk.Button(self.bottom, text="F7\n防暂离", font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))), bg="#E5F1FB", command=self.toggle_f7_anti_afk)
        self.btn_f12 = tk.Button(self.bottom, text="F12\n挂起", font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))), bg="#E5F1FB", command=self.toggle_suspend)

        self._place_bottom_buttons()

        # 初始化：隐藏行
        self.update_visible_rows(0)

        # -------------------
        # 客制化 Tab UI（新增）
        # -------------------
        cus = ttk.Frame(self.tab_custom, padding=int(round(12 * self.ui_scale)))
        cus.pack(fill="both", expand=True)

        box1 = ttk.Labelframe(cus, text="功能一：方向键映射配置（对除 active 外）", padding=int(round(10 * self.ui_scale)))
        box1.pack(fill="x", pady=(0, int(round(10 * self.ui_scale))))

        ttk.Radiobutton(
            box1,
            text="配置1（默认）：左右映射 S / F；上下保持原键",
            variable=self.arrow_map_mode_var,
            value=1,
        ).pack(anchor="w", pady=(0, int(round(6 * self.ui_scale))))

        ttk.Radiobutton(
            box1,
            text="配置2：左右映射 A / D；上下保持原键",
            variable=self.arrow_map_mode_var,
            value=2,
        ).pack(anchor="w")

        box2 = ttk.Labelframe(cus, text='功能二："治疗爆发键"（默认 K）', padding=int(round(10 * self.ui_scale)))
        box2.pack(fill="x", pady=(0, int(round(10 * self.ui_scale))))

        row2 = ttk.Frame(box2)
        row2.pack(fill="x")
        ttk.Label(row2, text="治疗爆发键：").pack(side="left")
        ent_burst = ttk.Entry(row2, textvariable=self.heal_burst_key_var, width=10)
        ent_burst.pack(side="left", padx=(int(round(8 * self.ui_scale)), 0))
        ttk.Label(
            box2,
            text="说明：当治疗 pick(3) 有结果时，会在本轮输出最前额外按一次此键。",
        ).pack(anchor="w", pady=(int(round(8 * self.ui_scale)), 0))

        # 轮询器（无 hook）
        self.poller = AsyncKeyPoller(self)
        self.poller.start()

        # 启动时先读配置一次（你要求）
        self.root.after(200, lambda: self.load_config(auto=True))
        # 自动刷新一次窗口列表
        self.root.after(400, self.on_refresh_windows)
        # GUI 放到“六号窗”位置
        self.root.after(600, self.place_self_as_window6)

    # -------------------
    # UI 缩放（新增）
    # -------------------
    def _calc_ui_scale(self) -> float:
        sw, sh = get_screen_size()
        # 以横向分辨率为主（4K=3840 作为 1.0）
        base = 3840.0
        s = float(sw) / base
        s = max(0.45, min(1.25, s))
        return s

    def _calc_font_size(self) -> int:
        # 4K=16；按比例缩小，做个下限避免太小
        sz = int(round(16 * self.ui_scale))
        return max(10, min(20, sz))

    def _scale_i(self, v: int) -> int:
        return int(round(v * self.ui_scale))

    # -------------------
    # 背景与 ttk 样式
    # -------------------
    def _apply_bg_to_ttk(self, bg: str):
        try:
            self.style.configure("TFrame", background=bg)
            self.style.configure("TLabelframe", background=bg)
            self.style.configure("TLabelframe.Label", background=bg)
            self.style.configure("TLabel", background=bg)
            self.style.configure("TNotebook", background=bg)
            self.style.configure("TNotebook.Tab", padding=(self._scale_i(10), self._scale_i(6)))
        except Exception:
            pass

    def update_app_bg_follow_caps(self):
        bg = self.btn_caps.cget("bg")
        try:
            self.root.configure(bg=bg)
        except Exception:
            pass
        self._apply_bg_to_ttk(bg)
        try:
            self.bottom.configure(bg=bg)
        except Exception:
            pass

    # -------------------
    # 字体/DPI
    # -------------------
    def apply_global_font(self, family="微软雅黑", size=16):
        try:
            for name in (
                "TkDefaultFont",
                "TkTextFont",
                "TkFixedFont",
                "TkMenuFont",
                "TkHeadingFont",
                "TkCaptionFont",
                "TkSmallCaptionFont",
                "TkIconFont",
                "TkTooltipFont",
            ):
                f = tkfont.nametofont(name)
                f.configure(family=family, size=size)
        except Exception:
            pass
        try:
            self.style.configure(".", font=(family, size))
        except Exception:
            pass
        try:
            self.root.tk.call("tk", "scaling", 1.0)
        except Exception:
            pass

    # -------------------
    # 日志
    # -------------------
    def log(self, msg=""):
        self.writer.write(str(msg) + "\n")

    # -------------------
    # 按像素摆放底部按钮（✅随分辨率缩放）
    # -------------------
    def _place_bottom_buttons(self):
        w, h = self._scale_i(160), self._scale_i(90)
        gap = self._scale_i(10)
        y = self._scale_i(10)
        x = self._scale_i(10)
        for btn in (self.btn_caps, self.btn_f4, self.btn_f5, self.btn_f6, self.btn_f7, self.btn_f12):
            btn.place(x=x, y=y, width=w, height=h)
            x += w + gap

    # -------------------
    # 数据快照（给 poller 用）
    # -------------------
    def get_wow_hwnds_snapshot(self):
        with self._lock:
            return list(self.wow_hwnds)

    def get_global_vk_set_snapshot(self):
        with self._lock:
            return set(self.global_vk_set)

    def is_suspended(self):
        return bool(self.suspend_on)

    # -------------------
    # 刷新窗口列表 + 解析全局按键
    # -------------------
    def on_refresh_windows(self):
        title_keyword = (self.keyword_var.get() or "").strip()
        contains = bool(self.contains_var.get())
        if not title_keyword:
            self.log("窗口标题不能为空。")
            return

        hwnds = enum_windows_by_title(title_keyword, contains)
        with self._lock:
            self.wow_hwnds = hwnds

        self.refresh_listbox()
        self.update_visible_rows(len(hwnds))

        tokens = (self.global_keys_var.get() or "").strip().split()
        vk_set = set()
        for t in tokens:
            vk = map_vk_token(t)
            if vk is not None:
                vk_set.add(vk)

        with self._lock:
            self.global_vk_set = vk_set

        keys_dbg = [t.strip() for t in tokens if t.strip()]
        self.log(f"[刷新] 找到 WoW 窗口数：{len(hwnds)} | 全局按键解析数：{len(vk_set)} | keys={keys_dbg}")

        if self._loaded_wa_profiles_by_index:
            self.apply_loaded_profiles_by_index()

    def refresh_listbox(self):
        self.lb_windows.delete(0, "end")
        hwnds = self.get_wow_hwnds_snapshot()
        for i, h in enumerate(hwnds, 1):
            title = win32gui.GetWindowText(h)
            self.lb_windows.insert("end", f"{i}. {title} (hwnd={h})")

    # -------------------
    # 窗口排序（仅上移/下移）
    # -------------------
    def on_move_up(self):
        sel = self.lb_windows.curselection()
        if not sel:
            return
        idx = sel[0]
        if idx <= 0:
            return
        with self._lock:
            self.wow_hwnds[idx - 1], self.wow_hwnds[idx] = self.wow_hwnds[idx], self.wow_hwnds[idx - 1]
        self.refresh_listbox()
        self.lb_windows.selection_set(idx - 1)

    def on_move_down(self):
        sel = self.lb_windows.curselection()
        if not sel:
            return
        idx = sel[0]
        hwnds = self.get_wow_hwnds_snapshot()
        if idx >= len(hwnds) - 1:
            return
        with self._lock:
            self.wow_hwnds[idx + 1], self.wow_hwnds[idx] = self.wow_hwnds[idx], self.wow_hwnds[idx + 1]
        self.refresh_listbox()
        self.lb_windows.selection_set(idx + 1)

    # -------------------
    # 行显隐/disable
    # -------------------
    def update_visible_rows(self, wow_count: int):
        for i, row in enumerate(self.win_rows, 1):
            visible = i <= wow_count
            if visible:
                row["cb"].configure(state="readonly")
                row["ent_a"].configure(state="normal")
                row["ent_b"].configure(state="normal")
                row["ent_c"].configure(state="normal")
                row["frame"].pack(fill="x", pady=(0, int(round(6 * self.ui_scale))))
            else:
                row["cb"].configure(state="disabled")
                row["ent_a"].configure(state="disabled")
                row["ent_b"].configure(state="disabled")
                row["ent_c"].configure(state="disabled")
                row["frame"].pack_forget()

    # -------------------
    # GUI 放到“六号窗”位置（✅顶部留2px + 底边贴任务栏上缘）
    # -------------------
    def place_self_as_window6(self):
        try:
            self.root.update_idletasks()

            sw, sh, wl, wt, usable_w, usable_h, taskbar_x = get_usable_screen_metrics()

            TOP_PAD = 2  # ✅ 屏幕顶部留 2px（基于 WorkArea.top 再往下 2px）
            wt2 = wt + TOP_PAD
            usable_h2 = max(1, usable_h - TOP_PAD)

            # ✅ 用“补齐法”避免整除带来的 1~2px 缝隙，保证底边能贴到 WorkArea.bottom
            two_thirds_w = (usable_w * 2) // 3
            one_third_w = usable_w - two_thirds_w
            two_thirds_h = (usable_h2 * 2) // 3
            one_third_h = usable_h2 - two_thirds_h

            target_client_x = wl + two_thirds_w
            target_client_w = one_third_w

            # ✅ GUI 高度默认占 1/3（不再预留 reserve），并让“下缘贴 taskbar 上缘”
            min_h = 200
            target_client_h = max(min_h, one_third_h)
            if target_client_h > usable_h2:
                target_client_h = usable_h2

            # ✅ 关键：把 client 的 bottom 对齐到 WorkArea.bottom（任务栏上缘）
            target_client_y = wt2 + usable_h2 - target_client_h

            hwnd_top = get_tk_toplevel_hwnd(self.root)

            set_window_pos_size(hwnd_top, 50, 50, 900, 700, activate=False)
            self.root.update_idletasks()

            left, top, right, bottom = get_border_insets(hwnd_top)
            outer_x = target_client_x - left
            outer_y = target_client_y - top
            outer_w = target_client_w + left + right
            outer_h = target_client_h + top + bottom

            _, _, cw, ch = calibrate_client_size_ceil(
                hwnd_top,
                outer_x, outer_y,
                outer_w, outer_h,
                target_client_w, target_client_h,
                max_rounds=10,
            )

            self.log(
                f"[GUI] TOP_PAD={TOP_PAD}px | WorkArea={usable_w}x{usable_h} (taskbar≈{taskbar_x}px) | "
                f"底边贴 taskbar 上缘完成 | 客户区={cw}x{ch}（目标 {target_client_w}x{target_client_h}） | "
                f"ui_scale={self.ui_scale:.3f} font={self._ui_font_size}"
            )
        except Exception as e:
            self.log(f"[GUI] place_self_as_window6 异常：{e}")

    # -------------------
    # 平铺
    # -------------------
    def on_layout_clicked(self):
        if self.is_suspended():
            self.log("[平铺] 当前挂起中，已忽略。")
            return
        threading.Thread(target=self.run_layout_script, daemon=True).start()

    def run_layout_script(self):
        p = self.log
        try:
            hwnds = self.get_wow_hwnds_snapshot()
            if not hwnds:
                p("未找到 WoW 窗口，请先刷新窗口列表。")
                return

            sw, sh, wl, wt, usable_w, usable_h, taskbar_x = get_usable_screen_metrics()

            TOP_PAD = 2  # ✅ 屏幕顶部留 2px
            wt2 = wt + TOP_PAD
            usable_h2 = max(1, usable_h - TOP_PAD)

            # ✅ 补齐法：避免整除导致底部/右侧出现 1~2px 缝隙
            two_thirds_w = (usable_w * 2) // 3
            one_third_w = usable_w - two_thirds_w
            two_thirds_h = (usable_h2 * 2) // 3
            one_third_h = usable_h2 - two_thirds_h

            base_left, base_top, base_right, base_bottom = get_border_insets(hwnds[0])
            p(
                f"[平铺] 屏幕={sw}x{sh} | WorkArea={usable_w}x{usable_h} (taskbar≈{taskbar_x}px) | "
                f"TOP_PAD={TOP_PAD}px | 基准边框 L{base_left} T{base_top} R{base_right} B{base_bottom}"
            )
            p("[平铺] 校准：统一取大（>=目标）")

            def outer_size_for_client(cw, ch):
                return cw + base_left + base_right, ch + base_top + base_bottom

            def outer_xy_for_client_origin(cx, cy):
                return cx - base_left, cy - base_top

            main_client_w, main_client_h = two_thirds_w, two_thirds_h
            small_client_w, small_client_h = one_third_w, one_third_h

            main_outer_w0, main_outer_h0 = outer_size_for_client(main_client_w, main_client_h)
            small_outer_w0, small_outer_h0 = outer_size_for_client(small_client_w, small_client_h)

            # ✅ 所有 y 都从 wt2 开始（顶部留 2px），底边自然贴到 WorkArea.bottom（任务栏上缘）
            pos = {
                1: (wl + 0,               wt2 + 0),
                2: (wl + two_thirds_w,    wt2 + 0),
                3: (wl + two_thirds_w,    wt2 + one_third_h),
                4: (wl + 0,               wt2 + two_thirds_h),
                5: (wl + one_third_w,     wt2 + two_thirds_h),
                "6+": (wl + two_thirds_w, wt2 + two_thirds_h),
            }

            for idx, hwnd in enumerate(hwnds, start=1):
                if idx == 1:
                    cx, cy = pos[1]
                    x, y = outer_xy_for_client_origin(cx, cy)
                    ow, oh, cw, ch = calibrate_client_size_ceil(
                        hwnd, x, y, main_outer_w0, main_outer_h0, main_client_w, main_client_h, max_rounds=10
                    )
                    p(f"→ 1号：外框({x},{y}) {ow}x{oh} | 客户区={cw}x{ch}")
                else:
                    cx, cy = pos[idx] if 2 <= idx <= 5 else pos["6+"]
                    x, y = outer_xy_for_client_origin(cx, cy)
                    ow, oh, cw, ch = calibrate_client_size_ceil(
                        hwnd, x, y, small_outer_w0, small_outer_h0, small_client_w, small_client_h, max_rounds=10
                    )
                    p(f"→ {idx}号：外框({x},{y}) {ow}x{oh} | 客户区={cw}x{ch}")

            p("[平铺] 完成。\n")
            self.update_visible_rows(len(hwnds))

        except Exception as e:
            p(f"[平铺] 异常：{e}")

    # -------------------
    # WA识别初始化（记录 profile）
    # -------------------
    def on_scan_clicked(self):
        if self.is_suspended():
            self.log("[WA] 当前挂起中，已忽略。")
            return
        threading.Thread(target=self.run_wa_scan_mss, daemon=True).start()

    def run_wa_scan_mss(self):
        p = self.log
        try:
            hwnds = self.get_wow_hwnds_snapshot()
            if not hwnds:
                p("未找到 WoW 窗口，请先刷新窗口列表。")
                return

            p("\n===== 开始识别 WA 色块坐标（初始化）=====")
            t0 = time.perf_counter()
            full_bgra, mon_left, mon_top, mon_w, mon_h = capture_fullscreen_mss()
            t1 = time.perf_counter()
            p(f"[抓屏] {mon_w}x{mon_h} 耗时={(t1 - t0) * 1000:.2f} ms")

            new_profiles = {}
            for i, hwnd in enumerate(hwnds, 1):
                title = win32gui.GetWindowText(hwnd)
                bbox = get_client_rect_screen(hwnd)
                x0, y0, x1, y1, cw, ch = bbox

                w_t0 = time.perf_counter()
                blocks, feature_rect, grid, x_centers, y_centers_desc, dbg = detect_blocks_in_window_from_fullscreen(
                    full_bgra, mon_left, mon_top, bbox
                )
                w_t1 = time.perf_counter()

                p(f"[窗口{i}] {title}")
                p(f"  Client(Screen)=({x0},{y0})-({x1},{y1}) {cw}x{ch} | ROI={dbg.get('roi_size')} | {(w_t1 - w_t0) * 1000:.2f} ms")

                if not blocks:
                    p("  未识别到色块。\n")
                    continue

                p(f"  色块数={len(blocks)} | 特征区(Client)={feature_rect}")
                p("  二维数组（0无 1蓝 2绿 3红；(1,1)=左下角）：")
                p(format_grid_for_log(grid))
                p("")

                new_profiles[hwnd] = {"feature_rect": feature_rect, "x_centers": x_centers, "y_centers_desc": y_centers_desc}

            with self._lock:
                self.wa_profiles = new_profiles

            p(f"===== 结束：已记录 WA Profile 数={len(new_profiles)} =====\n")

        except Exception as e:
            p(f"[WA初始化] 异常：{e}\n")

    # -------------------
    # Worker：扫描 + 输出/治疗（挂起时停止）
    # -------------------
    def ensure_worker_running(self):
        need = (self.output_on or self.heal_on or self.f7_anti_afk_on)
        if self.is_suspended():
            need = False

        if need and (self.worker_thread is None or not self.worker_thread.is_alive()):
            self.worker_stop.clear()
            self.worker_thread = threading.Thread(target=self.worker_loop, daemon=True)
            self.worker_thread.start()
            self.log("[Worker] 启动。")

        if (not need) and self.worker_thread and self.worker_thread.is_alive():
            self.worker_stop.set()
            self.log("[Worker] 请求停止。")

    def get_scan_interval_sec(self):
        try:
            ms = int((self.scan_interval_ms_var.get() or "100").strip())
            ms = max(10, min(5000, ms))
            return ms / 1000.0
        except Exception:
            return 0.1

    def get_random_key_delay_sec(self):
        try:
            delay_min = int((self.key_delay_min_var.get() or "5").strip())
            delay_max = int((self.key_delay_max_var.get() or "50").strip())
            delay_min = max(0, min(1000, delay_min))
            delay_max = max(delay_min, min(1000, delay_max))
            if delay_min == delay_max:
                return delay_min / 1000.0
            return random.uniform(delay_min, delay_max) / 1000.0
        except Exception:
            return random.uniform(5, 50) / 1000.0

    @staticmethod
    def parse_key_tokens(s: str):
        s = (s or "").strip()
        if not s:
            return []
        if " " in s:
            return [t for t in s.split() if t.strip()]
        return list(s)

    @staticmethod
    def col_to_number_key(col_index_0: int):
        if col_index_0 == 9:
            return "0"
        return str(col_index_0 + 1)

    def _normalize_single_key_token(self, s: str) -> str:
        # 只取一个 token（用于爆发键）
        s = (s or "").strip()
        if not s:
            return ""
        parts = s.split()
        return parts[0] if parts else s[:1]

    # ✅ 新增：输出模式无WA时的退化发送（滚键盘 + 填充键）
    def process_output_without_profile(self, idx: int, hwnd: int, a_text: str, b_text: str):
        a_tokens = self.parse_key_tokens(a_text)
        fill_token = (b_text or "").strip()
        if not a_tokens and not fill_token:
            return "输出(无WA): 未配置按键"

        sent = []
        for t in a_tokens:
            vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
            if vk is not None:
                post_tap(hwnd, vk)
                sent.append(t)
                time.sleep(self.get_random_key_delay_sec())

        if fill_token:
            vk = map_vk_token(fill_token) or (ord(fill_token.upper()) if len(fill_token) == 1 else None)
            if vk is not None:
                post_tap(hwnd, vk)
                sent.append(fill_token)

        return f"输出(无WA): scroll={a_tokens} fill={fill_token} | sent={sent}"

    def worker_loop(self):
        with mss.mss() as sct:
            mon = sct.monitors[1]
            mon_left, mon_top = mon["left"], mon["top"]

            while not self.worker_stop.is_set():
                if self.is_suspended():
                    time.sleep(0.05)
                    continue

                interval = self.get_scan_interval_sec()
                t_loop0 = time.perf_counter()

                with self._lock:
                    profiles = dict(self.wa_profiles)
                    hwnds = list(self.wow_hwnds)

                # F7 防暂离处理（不依赖 profiles）
                if self.f7_anti_afk_on and hwnds:
                    current_time = time.time()
                    for hwnd in hwnds:
                        last_time = self.f7_last_time.get(hwnd, 0)
                        time_since_last = current_time - last_time

                        if time_since_last == 0:
                            next_interval = random.uniform(1, 10)
                        else:
                            next_interval = self.f7_last_time.get(f"{hwnd}_interval", random.uniform(1, 10))

                        if time_since_last >= next_interval:
                            key_choice = random.choice([VK_SPACE, VK_1])
                            post_tap(hwnd, key_choice)

                            next_interval = random.uniform(1, 10)
                            self.f7_last_time[hwnd] = current_time
                            self.f7_last_time[f"{hwnd}_interval"] = next_interval

                # ✅ 滚键盘：不依赖 WA profiles
                # 只要 Caps(输出) = ON，且该行角色=滚键盘，就按该行文本框 a 发送
                if self.output_on and hwnds:
                    for idx, hwnd in enumerate(hwnds, start=1):
                        if idx > 10:
                            break
                        role = self.win_rows[idx - 1]["role_var"].get()
                        if role != "滚键盘":
                            continue

                        a_text = self.win_rows[idx - 1]["a_var"].get()
                        out_str = self.process_scroll_keys(idx, hwnd, a_text)

                        try:
                            self.win_rows[idx - 1]["c_var"].set(out_str)
                        except Exception:
                            pass

                # ✅【本次修复核心】输出模式 + 无WA profile：也要能发送 IULK + (1/9)
                if self.output_on and hwnds:
                    for idx, hwnd in enumerate(hwnds, start=1):
                        if idx > 10:
                            break
                        role = self.win_rows[idx - 1]["role_var"].get()
                        if role != "输出":
                            continue

                        prof = profiles.get(hwnd)
                        if prof:
                            continue  # 有 profile 的输出，后面走正常 WA 输出逻辑

                        # 无 profile：退化为滚键盘(a_var) + 填充键(b_var)
                        a_text = self.win_rows[idx - 1]["a_var"].get()
                        b_text = self.win_rows[idx - 1]["b_var"].get()
                        out_str = self.process_output_without_profile(idx, hwnd, a_text, b_text)
                        try:
                            self.win_rows[idx - 1]["c_var"].set(out_str)
                        except Exception:
                            pass

                # 输出/治疗：仍然需要 WA profiles（有 profiles 且确实需要时才抓屏）
                need_grid = False
                if profiles and hwnds:
                    for idx, hwnd in enumerate(hwnds, start=1):
                        if idx > 10:
                            break
                        role = self.win_rows[idx - 1]["role_var"].get()
                        if (role == "输出" and self.output_on) or (role == "治疗" and self.heal_on):
                            # 注意：输出但无profile已在上面退化处理，这里仍允许有profile的输出进入
                            if role == "输出" and self.output_on and (hwnd not in profiles):
                                continue
                            need_grid = True
                            break

                if need_grid:
                    shot = sct.grab(mon)
                    full = np.asarray(shot, dtype=np.uint8)

                    for idx, hwnd in enumerate(hwnds, start=1):
                        if idx > 10:
                            break

                        role = self.win_rows[idx - 1]["role_var"].get()

                        # ✅ 已在上面滚过键盘，避免重复发送/覆盖显示
                        if role == "滚键盘":
                            continue

                        prof = profiles.get(hwnd)
                        if not prof:
                            # 没 profile：
                            # - 输出：已在上面退化发送，这里不再覆盖
                            # - 治疗：继续提示未加载
                            if role == "治疗" and self.heal_on:
                                try:
                                    self.win_rows[idx - 1]["c_var"].set("未加载WA profile")
                                except Exception:
                                    pass
                            continue

                        a_text = self.win_rows[idx - 1]["a_var"].get()
                        b_text = self.win_rows[idx - 1]["b_var"].get()

                        bbox = get_client_rect_screen(hwnd)
                        grid = fast_update_grid_from_fullscreen(
                            full, mon_left, mon_top, bbox, prof["x_centers"], prof["y_centers_desc"]
                        )
                        if grid is None:
                            continue

                        out_str = ""
                        if role == "输出" and self.output_on:
                            out_str = self.process_output(idx, hwnd, grid, a_text, b_text)
                        elif role == "治疗" and self.heal_on:
                            out_str = self.process_heal(idx, hwnd, grid, a_text, b_text)
                        else:
                            row0 = grid[0] if grid else []
                            out_str = "row0=" + "".join(str(v) for v in row0)

                        try:
                            self.win_rows[idx - 1]["c_var"].set(out_str)
                        except Exception:
                            pass

                t_spent = time.perf_counter() - t_loop0
                sleep_left = interval - t_spent
                if sleep_left > 0:
                    time.sleep(sleep_left)

    def process_output(self, idx, hwnd, grid, a_text, b_text):
        if not grid:
            return "输出: grid空"
        row0 = grid[0]
        cols = len(row0)
        if cols == 0:
            return "输出: row0空"

        a_tokens = self.parse_key_tokens(a_text)
        fill_token = (b_text or "").strip()

        hits = [c for c in range(cols - 1, -1, -1) if row0[c] in (1, 3)]
        sent = []

        if not hits:
            for t in a_tokens:
                vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(t)
                    time.sleep(self.get_random_key_delay_sec())
            if fill_token:
                vk = map_vk_token(fill_token) or (ord(fill_token.upper()) if len(fill_token) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(fill_token)
            return f"输出: row0={''.join(str(v) for v in row0)} | sent={sent}"

        chosen = hits[:3]
        for c in chosen:
            if row0[c] == 3:
                new_b = self.col_to_number_key(c)
                self.win_rows[idx - 1]["b_var"].set(new_b)
                fill_token = new_b
                break

        for c in chosen:
            num_key = self.col_to_number_key(c)
            vk_num = map_vk_token(num_key) or ord(num_key)
            post_tap(hwnd, vk_num)
            sent.append(num_key)
            time.sleep(self.get_random_key_delay_sec())
            for t in a_tokens:
                vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(t)
                    time.sleep(self.get_random_key_delay_sec())

        return f"输出: row0={''.join(str(v) for v in row0)} | hit={chosen} | sent={sent}"

    def process_heal(self, idx, hwnd, grid, a_text, b_text):
        if len(grid) < 5:
            return "治疗: grid<5"
        rows = len(grid)
        cols = len(grid[0]) if rows else 0
        if cols < 10:
            return "治疗: cols<10"

        a_tokens = self.parse_key_tokens(a_text)
        fill_token = (b_text or "").strip()

        candidates = []
        for r in range(1, min(5, rows)):
            for c in range(0, min(10, cols)):
                candidates.append((r, c, grid[r][c]))

        def pick(color_value):
            items = [(r, c) for (r, c, v) in candidates if v == color_value]
            random.shuffle(items)
            return items[:3]

        picked_red = pick(3)
        picked = picked_red or pick(2) or pick(1)

        sent = []
        if not picked:
            # ✅ 无色块时也输出填充键（默认 9）
            for t in a_tokens:
                vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(t)
                    time.sleep(self.get_random_key_delay_sec())
            if fill_token:
                vk = map_vk_token(fill_token) or (ord(fill_token.upper()) if len(fill_token) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(fill_token)
            return f"治疗: none | fill={fill_token} | sent={sent}"

        # ✅ 功能二：如果本轮 pick(3) 有结果（即 picked_red 非空），先输出一次治疗爆发键（置于最前）
        if picked_red:
            burst = self._normalize_single_key_token(self.heal_burst_key_var.get())
            if burst:
                vk_burst = map_vk_token(burst) or (ord(burst.upper()) if len(burst) == 1 else None)
                if vk_burst is not None:
                    post_tap(hwnd, vk_burst)
                    sent.append(burst)
                    time.sleep(self.get_random_key_delay_sec())

        actions = []
        for (r, c) in picked:
            if r == 1:
                key = self.col_to_number_key(c)
                actions.append(("tap", key))
            elif r == 2:
                fkey = f"F{c+1}"
                actions.append(("combo", [VK_CONTROL], fkey))
            elif r == 3:
                fkey = f"F{c+1}"
                actions.append(("combo", [VK_SHIFT], fkey))
            elif r == 4:
                key = self.col_to_number_key(c)
                actions.append(("combo", [VK_CONTROL], key))

        random.shuffle(actions)

        for act in actions:
            for t in a_tokens:
                vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(t)
                    time.sleep(self.get_random_key_delay_sec())

            if act[0] == "tap":
                key = act[1]
                vk = map_vk_token(key) or (ord(key.upper()) if len(key) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(key)
                    time.sleep(self.get_random_key_delay_sec())
            else:
                mods, key = act[1], act[2]
                vk = map_vk_token(key) or (ord(key.upper()) if len(key) == 1 else None)
                if vk is not None:
                    post_combo_tap(hwnd, mods, vk)
                    sent.append(f"{'+'.join(['CTRL' if m==VK_CONTROL else 'SHIFT' for m in mods])}+{key}")
                    time.sleep(self.get_random_key_delay_sec())

        return f"治疗: picked={picked} | red_pick={len(picked_red)} | sent={sent}"

    def process_scroll_keys(self, idx, hwnd, a_text):
        a_tokens = self.parse_key_tokens(a_text)
        if not a_tokens:
            return "滚键盘: 未配置按键"

        sent = []
        for t in a_tokens:
            vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
            if vk is not None:
                post_tap(hwnd, vk)
                sent.append(t)
                time.sleep(self.get_random_key_delay_sec())

        return f"滚键盘: sent={sent}"

    # -------------------
    # 大按钮：Caps 输出 / F4 治疗 / F12 挂起
    # -------------------
    def toggle_caps_output(self):
        if self.is_suspended():
            self.log("[Caps] 当前挂起中，已忽略。")
            return
        self.output_on = not self.output_on
        if self.output_on:
            self.btn_caps.configure(bg="#00FF00")
            if not self.heal_on:
                self.heal_on = True
                self.btn_f4.configure(bg="#00FF00")
            self.log("[状态] Caps 输出：ON（并强制 F4 治疗=ON）")
        else:
            self.btn_caps.configure(bg="#E5F1FB")
            if self.caps_toggle_heal_var.get():
                self.heal_on = False
                self.btn_f4.configure(bg="#E5F1FB")
                self.log("[状态] Caps 输出：OFF（已同时停止治疗）")
            else:
                self.log("[状态] Caps 输出：OFF（不改变 F4 治疗状态）")
        self.update_app_bg_follow_caps()
        self.ensure_worker_running()

    def toggle_f4_heal(self):
        if self.is_suspended():
            self.log("[F4] 当前挂起中，已忽略。")
            return
        self.heal_on = not self.heal_on
        self.btn_f4.configure(bg="#00FF00" if self.heal_on else "#E5F1FB")
        self.log(f"[状态] F4 治疗：{'ON' if self.heal_on else 'OFF'}")
        self.ensure_worker_running()

    # -------------------
    # 工作模式变化处理
    # -------------------
    def on_role_changed(self, row_index: int):
        if row_index < 0 or row_index >= len(self.win_rows):
            return

        row = self.win_rows[row_index]
        role = row["role_var"].get()

        if role == "滚键盘":
            row["a_var"].set("123IULK")
            row["b_var"].set("")
        elif role == "治疗":
            row["a_var"].set("IUL")
            row["b_var"].set("9")
        elif role == "输出":
            row["a_var"].set("IULK")
            row["b_var"].set("1")

    def toggle_suspend_from_hotkey(self):
        self.toggle_suspend(from_hotkey=True)

    def toggle_suspend(self, from_hotkey=False):
        self.suspend_on = not self.suspend_on
        if self.suspend_on:
            self._resume_state["output"] = self.output_on
            self._resume_state["heal"] = self.heal_on
            self._resume_state["f7"] = self.f7_anti_afk_on

            self.output_on = False
            self.heal_on = False
            self.f7_anti_afk_on = False
            self.btn_caps.configure(bg="#E5F1FB")
            self.btn_f4.configure(bg="#E5F1FB")
            self.btn_f7.configure(bg="#E5F1FB")
            self.ensure_worker_running()

            self.btn_f12.configure(bg="#FFD966")
            self.log("[状态] F12 挂起：ON（已停用 Caps/F4/F7/广播/循环，仅保留 F12）")
        else:
            self.btn_f12.configure(bg="#E5F1FB")
            self.output_on = bool(self._resume_state.get("output", False))
            self.heal_on = bool(self._resume_state.get("heal", False))
            self.f7_anti_afk_on = bool(self._resume_state.get("f7", False))
            self.btn_caps.configure(bg="#00FF00" if self.output_on else "#E5F1FB")
            self.btn_f4.configure(bg="#00FF00" if self.heal_on else "#E5F1FB")
            self.btn_f7.configure(bg="#00FF00" if self.f7_anti_afk_on else "#E5F1FB")
            self.log(f"[状态] F12 挂起：OFF（恢复 output={self.output_on} heal={self.heal_on} f7={self.f7_anti_afk_on}）")
            self.ensure_worker_running()

        self.update_app_bg_follow_caps()

    # -------------------
    # F7 防暂离
    # -------------------
    def toggle_f7_anti_afk(self):
        if self.is_suspended():
            self.log("[F7] 当前挂起中，已忽略。")
            return
        self.f7_anti_afk_on = not self.f7_anti_afk_on
        self.btn_f7.configure(bg="#00FF00" if self.f7_anti_afk_on else "#E5F1FB")
        self.log(f"[状态] F7 防暂离：{'ON' if self.f7_anti_afk_on else 'OFF'}")
        self.f7_last_time.clear()
        self.ensure_worker_running()

    # -------------------
    # 广播：点按钮发 F5/F6（挂起时忽略）
    # -------------------
    def broadcast_tap_to_all(self, token: str):
        if self.is_suspended():
            self.log(f"[广播] 当前挂起中，已忽略 {token}。")
            return
        vk = map_vk_token(token)
        if vk is None:
            return
        hwnds = self.get_wow_hwnds_snapshot()
        for h in hwnds:
            post_tap(h, vk)
        self.log(f"[广播] tap {token} -> {len(hwnds)} 个窗口")

    # -------------------
    # 轮询回调：处理键变化（无 hook）
    # -------------------
    def on_key_transition(self, vk: int, is_down: bool):
        wow_hwnds = self.get_wow_hwnds_snapshot()
        if not wow_hwnds:
            return
        fg = win32gui.GetForegroundWindow()
        targets = [h for h in wow_hwnds if h != fg]

        # ✅ 规则1：Shift+B 时，不执行 B 的任何脚本行为（不广播、不宏）
        if vk == ord("B"):
            if is_down:
                if _is_key_down(VK_SHIFT):
                    self._b_suppressed = True
                    return
            else:
                if self._b_suppressed:
                    self._b_suppressed = False
                    return

        if vk == VK_0 and is_down:
            if self.heal_on:
                self.heal_on = False
                self.btn_f4.configure(bg="#E5F1FB")
                self.ensure_worker_running()
                self.log("[热键] 0 按下：已关闭 F4 治疗循环。")

        if vk == VK_CAPITAL and (not is_down):
            self.toggle_caps_output()
            return

        if vk == VK_F4 and (not is_down):
            self.toggle_f4_heal()
            return

        if vk in self.get_global_vk_set_snapshot():
            # 普通的广播按键（Down/Up）到所有非前台窗口
            for h in targets:
                post_key(h, vk, is_down=is_down)

            # ✅ B 的附加脚本：只在“非 Shift+B”时触发（上面已屏蔽 Shift+B）
            if vk == ord("B") and is_down:
                main = wow_hwnds[0]
                t2 = [h for h in wow_hwnds if h != main]
                for h in t2:
                    post_tap(h, VK_DOWN)
                self.log(f"[热键] B 按下：向 {len(t2)} 个从窗发送 Down。")

        if vk == VK_OEM_3 and (not is_down):
            if targets:
                seq = [VK_OEM_3, VK_HOME, VK_END, VK_END, VK_END]
                for one_vk in seq:
                    for h in targets:
                        post_tap(h, one_vk)
                    time.sleep(0.006)
                self.log(f"[宏] ` 触发：对 {len(targets)} 个非前台窗口发送 ` + Home + End×3。")

        # ✅ 功能一：方向键映射两套配置（对除 active 外）
        if vk in (VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN):
            mode = int(self.arrow_map_mode_var.get() or 1)

            if vk == VK_LEFT:
                mapped = ord("S") if mode == 1 else ord("A")  # 左：S 或 A
            elif vk == VK_RIGHT:
                mapped = ord("F") if mode == 1 else ord("D")  # 右：F 或 D
            else:
                mapped = None  # 上/下：保持原键

            for h in targets:
                if mapped is None:
                    post_key(h, vk, is_down=is_down)
                else:
                    post_key(h, mapped, is_down=is_down)

    # -------------------
    # 保存/读取配置
    # -------------------
    def on_save_config(self):
        if self.is_suspended():
            self.log("[配置] 当前挂起中，仍可保存。")
        self.save_config()

    def on_load_config(self):
        self.load_config(auto=False)

    def save_config(self):
        try:
            path = get_config_path()
            wow_hwnds = self.get_wow_hwnds_snapshot()

            wa_list = []
            with self._lock:
                wa_profiles = dict(self.wa_profiles)

            for i, hwnd in enumerate(wow_hwnds, start=1):
                prof = wa_profiles.get(hwnd)
                if not prof:
                    wa_list.append(None)
                else:
                    wa_list.append(
                        {
                            "feature_rect": prof.get("feature_rect"),
                            "x_centers": prof.get("x_centers"),
                            "y_centers_desc": prof.get("y_centers_desc"),
                        }
                    )

            pump_rows = []
            for i in range(10):
                pump_rows.append(
                    {
                        "role": self.win_rows[i]["role_var"].get(),
                        "a": self.win_rows[i]["a_var"].get(),
                        "b": self.win_rows[i]["b_var"].get(),
                    }
                )

            data = {
                "version": 2,
                "title_keyword": self.keyword_var.get(),
                "contains": bool(self.contains_var.get()),
                "global_keys": self.global_keys_var.get(),
                "scan_interval_ms": self.scan_interval_ms_var.get(),
                "key_delay_min_ms": self.key_delay_min_var.get(),
                "key_delay_max_ms": self.key_delay_max_var.get(),
                "caps_toggle_heal": bool(self.caps_toggle_heal_var.get()),
                "pump_rows": pump_rows,
                "wa_profiles_by_index": wa_list,
                # ✅ 新增：客制化配置
                "custom_arrow_map_mode": int(self.arrow_map_mode_var.get() or 1),
                "custom_heal_burst_key": self.heal_burst_key_var.get(),
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }

            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            self.log(
                f"[配置] 保存成功：{path} | wa_profiles={sum(1 for x in wa_list if x)} | "
                f"arrow_mode={data['custom_arrow_map_mode']} burst={data['custom_heal_burst_key']}"
            )
        except Exception as e:
            self.log(f"[配置] 保存失败：{e}")

    def load_config(self, auto=False):
        path = get_config_path()
        try:
            if not os.path.exists(path):
                self.log(f"[配置] {'自动' if auto else ''}读取：未找到配置文件：{path}")
                return

            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)

            self.keyword_var.set(data.get("title_keyword", self.keyword_var.get()))
            self.contains_var.set(bool(data.get("contains", self.contains_var.get())))
            self.global_keys_var.set(data.get("global_keys", self.global_keys_var.get()))
            self.scan_interval_ms_var.set(str(data.get("scan_interval_ms", self.scan_interval_ms_var.get())))
            self.key_delay_min_var.set(str(data.get("key_delay_min_ms", self.key_delay_min_var.get())))
            self.key_delay_max_var.set(str(data.get("key_delay_max_ms", self.key_delay_max_var.get())))
            self.caps_toggle_heal_var.set(bool(data.get("caps_toggle_heal", self.caps_toggle_heal_var.get())))

            pump_rows = data.get("pump_rows", [])
            for i in range(min(10, len(pump_rows))):
                r = pump_rows[i] or {}
                if "role" in r:
                    self.win_rows[i]["role_var"].set(r["role"])
                if "a" in r:
                    self.win_rows[i]["a_var"].set(r["a"])
                if "b" in r:
                    self.win_rows[i]["b_var"].set(r["b"])

            self._loaded_wa_profiles_by_index = data.get("wa_profiles_by_index", None)

            # ✅ 新增：客制化配置读取
            self.arrow_map_mode_var.set(int(data.get("custom_arrow_map_mode", self.arrow_map_mode_var.get() or 1)))
            self.heal_burst_key_var.set(str(data.get("custom_heal_burst_key", self.heal_burst_key_var.get() or "K")))

            self.log(
                f"[配置] {'自动' if auto else ''}读取成功：{path} | saved_at={data.get('saved_at')} | "
                f"arrow_mode={self.arrow_map_mode_var.get()} burst={self.heal_burst_key_var.get()}"
            )
            if self._loaded_wa_profiles_by_index:
                self.log(f"[配置] 已加载 WA profiles_by_index 数={len(self._loaded_wa_profiles_by_index)}（将在刷新窗口后应用）")
            else:
                self.log("[配置] 未包含 WA profiles_by_index 或为空。")

            self.on_refresh_windows()

        except Exception as e:
            self.log(f"[配置] {'自动' if auto else ''}读取失败：{e}")

    def apply_loaded_profiles_by_index(self):
        wow_hwnds = self.get_wow_hwnds_snapshot()
        prof_list = self._loaded_wa_profiles_by_index
        if not wow_hwnds or not prof_list:
            return

        applied = 0
        new_profiles = {}
        for i, hwnd in enumerate(wow_hwnds, start=1):
            if i - 1 >= len(prof_list):
                continue
            p = prof_list[i - 1]
            if not p:
                continue
            if not p.get("x_centers") or not p.get("y_centers_desc"):
                continue
            new_profiles[hwnd] = {
                "feature_rect": p.get("feature_rect"),
                "x_centers": p.get("x_centers"),
                "y_centers_desc": p.get("y_centers_desc"),
            }
            applied += 1

        if applied:
            with self._lock:
                self.wa_profiles.update(new_profiles)

        self.log(f"[配置] WA profiles 已应用到当前窗口：{applied}/{len(wow_hwnds)}")
        self._loaded_wa_profiles_by_index = None

    # -------------------
    # 关闭
    # -------------------
    def on_close(self):
        try:
            self.worker_stop.set()
            if self.poller:
                self.poller.stop()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
