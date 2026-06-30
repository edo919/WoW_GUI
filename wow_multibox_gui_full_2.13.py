# -*- coding: utf-8 -*-
"""
wow_multibox_gui_full_2.12.py

依赖：
    pip install pywin32 mss numpy

本版重点改进：
1. 修复源码注释和 GUI 中文乱码，统一按 UTF-8 编写。
2. 用常量 / 数据类替代大量散落的字符串判断。
3. 后台线程不再直接操作 Tk 变量，所有界面更新统一回到主线程。
4. 扫描与工作循环改为按窗口最小包围区域截图，减少整屏抓取开销。
5. 配置保存时附带窗口标题 / 类名 / 客户区大小，加载时优先做智能匹配。
6. 明确记录异常与状态变化，便于排查问题。
"""

from __future__ import annotations

import ctypes
import json
import os
import queue
import random
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, field
from tkinter import ttk

import mss
import numpy as np
import win32api
import win32con
import win32gui


MAX_WINDOWS = 10
TOP_PAD_PX = 2
UI_POLL_INTERVAL_MS = 40
CONFIG_VERSION = 3

ROLE_OUTPUT = "output"
ROLE_HEAL = "heal"
ROLE_SCROLL = "scroll"

ROLE_LABELS = {
    ROLE_OUTPUT: "输出",
    ROLE_HEAL: "治疗",
    ROLE_SCROLL: "滚键盘",
}
ROLE_LABEL_TO_CODE = {label: code for code, label in ROLE_LABELS.items()}

DEFAULT_ROW_PRESETS = {
    ROLE_OUTPUT: ("IULK", "1"),
    ROLE_HEAL: ("IUL", "9"),
    ROLE_SCROLL: ("123IULK", ""),
}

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
    0x22,  # PGUP / PGDN
    0x2D,
    0x2E,  # INS / DEL
    0xA3,
    0xA5,  # RCTRL / RMENU
}

TOL = 10
COARSE_TOL = 10
MIN_BLOCK = 10
MIN_SEG_LEN = 8
KEY_QUANT = 2
SQUARE_TOL_RATIO = 0.25

COLOR_MAP = {
    1: ("蓝", (255, 0, 0)),      # RGB(0,0,255) -> BGR
    2: ("绿", (0, 255, 122)),    # RGB(122,255,0) -> BGR
    3: ("红", (0, 0, 255)),      # RGB(255,0,0) -> BGR
}


@dataclass
class WindowProfile:
    feature_rect: tuple[int, int, int, int] | None
    x_centers: list[int]
    y_centers_desc: list[int]
    source_index: int = -1
    title_norm: str = ""
    class_name: str = ""
    client_size: tuple[int, int] = (0, 0)


@dataclass
class RowState:
    role_code: str = ROLE_HEAL
    a_text: str = ""
    b_text: str = ""
    status_text: str = ""


@dataclass
class RuntimeSettings:
    title_keyword: str = "魔兽世界"
    contains: bool = True
    global_keys_text: str = "Y H B J F9 F10 F11 0 SPACE , T TAB INS PGDN"
    scan_interval_ms: int = 100
    key_delay_min_ms: int = 5
    key_delay_max_ms: int = 50
    caps_toggle_heal: bool = False
    arrow_map_mode: int = 1
    heal_burst_key: str = "K"
    dual_layout_enabled: bool = False


@dataclass
class RowWidgets:
    frame: ttk.Frame
    role_var: tk.StringVar
    a_var: tk.StringVar
    b_var: tk.StringVar
    status_var: tk.StringVar
    cb: ttk.Combobox
    ent_a: ttk.Entry
    ent_b: ttk.Entry
    ent_status: ttk.Entry
    index: int


def normalize_window_title(title: str) -> str:
    return " ".join((title or "").strip().lower().split())


def normalize_role_value(value: str) -> str:
    if value in ROLE_LABEL_TO_CODE:
        return ROLE_LABEL_TO_CODE[value]
    if value in ROLE_LABELS:
        return value

    lowered = (value or "").strip().lower()
    aliases = {
        "输出": ROLE_OUTPUT,
        "治疗": ROLE_HEAL,
        "滚键盘": ROLE_SCROLL,
        "滚键盘 ": ROLE_SCROLL,
        "scroll": ROLE_SCROLL,
        "heal": ROLE_HEAL,
        "output": ROLE_OUTPUT,
    }
    return aliases.get(lowered, ROLE_HEAL)


def get_role_label(role_code: str) -> str:
    return ROLE_LABELS.get(normalize_role_value(role_code), ROLE_LABELS[ROLE_HEAL])


def get_window_class_name(hwnd: int) -> str:
    try:
        return win32gui.GetClassName(hwnd) or ""
    except Exception:
        return ""


def profile_to_dict(profile: WindowProfile) -> dict:
    return {
        "feature_rect": list(profile.feature_rect) if profile.feature_rect else None,
        "x_centers": list(profile.x_centers),
        "y_centers_desc": list(profile.y_centers_desc),
        "source_index": profile.source_index,
        "title_norm": profile.title_norm,
        "class_name": profile.class_name,
        "client_size": list(profile.client_size),
    }


def profile_from_dict(data: dict, source_index: int = -1) -> WindowProfile | None:
    if not data:
        return None

    x_centers = list(data.get("x_centers") or [])
    y_centers_desc = list(data.get("y_centers_desc") or [])
    if not x_centers or not y_centers_desc:
        return None

    feature_rect = data.get("feature_rect")
    if feature_rect:
        feature_rect = tuple(int(v) for v in feature_rect)

    client_size = tuple(int(v) for v in (data.get("client_size") or [0, 0])[:2])
    if len(client_size) < 2:
        client_size = (0, 0)

    return WindowProfile(
        feature_rect=feature_rect,
        x_centers=[int(v) for v in x_centers],
        y_centers_desc=[int(v) for v in y_centers_desc],
        source_index=int(data.get("source_index", source_index)),
        title_norm=str(data.get("title_norm", "")),
        class_name=str(data.get("class_name", "")),
        client_size=client_size,
    )


def build_window_profile(
    hwnd: int,
    feature_rect,
    x_centers,
    y_centers_desc,
    source_index: int = -1,
) -> WindowProfile:
    cw, ch = get_client_size(hwnd)
    return WindowProfile(
        feature_rect=tuple(feature_rect) if feature_rect else None,
        x_centers=[int(v) for v in x_centers],
        y_centers_desc=[int(v) for v in y_centers_desc],
        source_index=source_index,
        title_norm=normalize_window_title(win32gui.GetWindowText(hwnd)),
        class_name=get_window_class_name(hwnd),
        client_size=(int(cw), int(ch)),
    )


def enable_dpi_awareness():
    user32_ = ctypes.windll.user32
    try:
        user32_.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32_.SetProcessDPIAware()
    except Exception:
        pass


enable_dpi_awareness()


def _is_writable_dir(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        test_file = os.path.join(path, ".__wtest__")
        with open(test_file, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(test_file)
        return True
    except Exception:
        return False


def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_config_path(filename: str = "wow_multibox_config.json") -> str:
    primary_dir = get_app_dir()
    if _is_writable_dir(primary_dir):
        return os.path.join(primary_dir, filename)

    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
    fallback_dir = os.path.join(local, "NetEaseYouAi")
    os.makedirs(fallback_dir, exist_ok=True)
    return os.path.join(fallback_dir, filename)


user32 = ctypes.windll.user32
SPI_GETWORKAREA = 0x0030


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def get_screen_size():
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def get_work_area():
    rect = RECT()
    ok = user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    if not ok:
        sw, sh = get_screen_size()
        return 0, 0, sw, sh
    return rect.left, rect.top, rect.right, rect.bottom


def get_usable_screen_metrics():
    sw, sh = get_screen_size()
    wl, wt, wr, wb = get_work_area()
    usable_w = max(1, wr - wl)
    usable_h = max(1, wb - wt)
    taskbar_thickness = max(0, sh - usable_h)
    return sw, sh, wl, wt, usable_w, usable_h, taskbar_thickness


def get_monitors_workareas():
    monitors = []
    try:
        for hmon, _hdc, rc in win32api.EnumDisplayMonitors(None, None):
            info = win32api.GetMonitorInfo(hmon)
            monitor_rect = tuple(info.get("Monitor", rc))
            work_rect = tuple(info.get("Work", monitor_rect))
            is_primary = bool(info.get("Flags", 0) & 1)
            monitors.append(
                {
                    "hmon": hmon,
                    "monitor": monitor_rect,
                    "work": work_rect,
                    "primary": is_primary,
                }
            )
    except Exception:
        wl, wt, wr, wb = get_work_area()
        monitors.append(
            {
                "hmon": None,
                "monitor": (wl, wt, wr, wb),
                "work": (wl, wt, wr, wb),
                "primary": True,
            }
        )
    return monitors


def pick_primary_and_secondary(monitors):
    if not monitors:
        return None, None

    primary = next((m for m in monitors if m.get("primary")), monitors[0])
    secondaries = [m for m in monitors if m is not primary]
    secondary = sorted(secondaries, key=lambda item: item["monitor"][0])[0] if secondaries else None
    return primary, secondary


def rect_wh(left, top, right, bottom):
    return right - left, bottom - top


def get_outer_rect(hwnd):
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = rect_wh(left, top, right, bottom)
    return left, top, right, bottom, width, height


def get_client_size(hwnd):
    cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
    return cr - cl, cb - ct


def get_client_rect_screen(hwnd):
    cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
    cw = cr - cl
    ch = cb - ct
    x0, y0 = win32gui.ClientToScreen(hwnd, (0, 0))
    x1, y1 = win32gui.ClientToScreen(hwnd, (cw, ch))
    return x0, y0, x1, y1, cw, ch


def union_screen_bboxes(bboxes, pad=0):
    if not bboxes:
        return None
    left = min(b[0] for b in bboxes) - pad
    top = min(b[1] for b in bboxes) - pad
    right = max(b[2] for b in bboxes) + pad
    bottom = max(b[3] for b in bboxes) + pad
    width = max(1, right - left)
    height = max(1, bottom - top)
    return left, top, width, height


def capture_region_mss(sct, left: int, top: int, width: int, height: int):
    monitor = {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}
    shot = sct.grab(monitor)
    return np.asarray(shot, dtype=np.uint8)


def get_border_insets(hwnd):
    ol, ot, or_, ob, _, _ = get_outer_rect(hwnd)
    cl, ct, cr, cb, _, _ = get_client_rect_screen(hwnd)
    return cl - ol, ct - ot, or_ - cr, ob - cb


def enum_windows_by_title(title_keyword: str, contains: bool):
    hwnds = []

    def callback(hwnd, _):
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

    win32gui.EnumWindows(callback, None)

    def sort_key(hwnd):
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        return top, left, right, bottom

    hwnds.sort(key=sort_key)
    return hwnds


def set_window_pos_size(hwnd, x, y, w, h, activate=False):
    flags = win32con.SWP_NOZORDER
    if not activate:
        flags |= win32con.SWP_NOACTIVATE
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    win32gui.SetWindowPos(hwnd, None, int(x), int(y), int(w), int(h), flags)


def calibrate_client_size_ceil(hwnd, x, y, outer_w, outer_h, target_cw, target_ch, max_rounds=10):
    seen = set()
    best_any = None
    best_ceil = None

    def update_best(ow, oh, cw, ch):
        nonlocal best_any, best_ceil
        err = abs(cw - target_cw) + abs(ch - target_ch)
        candidate_any = (err, -cw, -ch, ow, oh, cw, ch)
        if best_any is None or candidate_any < best_any:
            best_any = candidate_any

        if cw >= target_cw and ch >= target_ch:
            candidate_ceil = (err, cw, ch, ow, oh, cw, ch)
            if best_ceil is None or candidate_ceil < best_ceil:
                best_ceil = candidate_ceil

    set_window_pos_size(hwnd, x, y, outer_w, outer_h, activate=False)

    for _ in range(max_rounds):
        cw, ch = get_client_size(hwnd)
        update_best(outer_w, outer_h, cw, ch)
        if cw == target_cw and ch == target_ch:
            return outer_w, outer_h, cw, ch

        key = (cw, ch)
        if key in seen:
            break
        seen.add(key)

        outer_w += target_cw - cw
        outer_h += target_ch - ch
        set_window_pos_size(hwnd, x, y, outer_w, outer_h, activate=False)

    if best_ceil is not None:
        _, _, _, ow, oh, cw, ch = best_ceil
        set_window_pos_size(hwnd, x, y, ow, oh, activate=False)
        return ow, oh, cw, ch

    _, _, _, ow, oh, cw, ch = best_any
    set_window_pos_size(hwnd, x, y, ow, oh, activate=False)
    return ow, oh, cw, ch


class TkTextWriter:
    def __init__(self, text_widget: tk.Text):
        self.text = text_widget

    def append(self, text: str):
        if not text:
            return
        self.text.insert("end", text)
        self.text.see("end")


def get_tk_toplevel_hwnd(root: tk.Tk) -> int:
    hwnd = root.winfo_id()
    parent = win32gui.GetParent(hwnd)
    return parent if parent else hwnd


def map_vk_token(token: str):
    text = (token or "").strip()
    if not text:
        return None

    upper = text.upper()
    if upper in ("`", "OEM_3"):
        return VK_OEM_3
    if upper == "HOME":
        return VK_HOME
    if upper == "END":
        return VK_END
    if upper == "UP":
        return VK_UP
    if upper == "DOWN":
        return VK_DOWN
    if upper == "LEFT":
        return VK_LEFT
    if upper == "RIGHT":
        return VK_RIGHT
    if upper == "TAB":
        return VK_TAB
    if upper in ("SPACE", "SPC"):
        return VK_SPACE
    if upper in (",", "COMMA", "OEM_COMMA"):
        return VK_OEM_COMMA
    if upper in ("CAPS", "CAPSLOCK"):
        return VK_CAPITAL
    if upper in ("INS", "INSERT"):
        return 0x2D
    if upper in ("PGDN", "PAGEDOWN"):
        return 0x22

    if upper.startswith("F"):
        try:
            number = int(upper[1:])
            if 1 <= number <= 24:
                return 0x70 + (number - 1)
        except Exception:
            return None

    if len(upper) == 1 and (("A" <= upper <= "Z") or ("0" <= upper <= "9")):
        return ord(upper)

    return None


def make_key_lparam(vk: int, is_keyup: bool):
    scan_code = user32.MapVirtualKeyW(vk, 0) & 0xFF
    repeat = 1
    extended = 1 if vk in EXTENDED_KEYS else 0
    prev = 1 if is_keyup else 0
    trans = 1 if is_keyup else 0
    return (repeat & 0xFFFF) | (scan_code << 16) | (extended << 24) | (prev << 30) | (trans << 31)


def post_key(hwnd: int, vk: int, is_down: bool):
    message = WM_KEYDOWN if is_down else WM_KEYUP
    lparam = make_key_lparam(vk, is_keyup=not is_down)
    user32.PostMessageW(hwnd, message, vk, lparam)


def post_tap(hwnd: int, vk: int, gap=0.001):
    post_key(hwnd, vk, True)
    time.sleep(gap)
    post_key(hwnd, vk, False)


def post_combo_tap(hwnd: int, mods, vk: int, gap=0.001):
    for mod in mods:
        post_key(hwnd, mod, True)
        time.sleep(gap)
    post_tap(hwnd, vk, gap=gap)
    for mod in reversed(mods):
        time.sleep(gap)
        post_key(hwnd, mod, False)


def cluster_1d(values, tol=6):
    if not values:
        return []
    sorted_values = sorted(values)
    centers = []
    current = [sorted_values[0]]
    for value in sorted_values[1:]:
        if abs(value - current[-1]) <= tol:
            current.append(value)
        else:
            centers.append(int(round(sum(current) / len(current))))
            current = [value]
    centers.append(int(round(sum(current) / len(current))))
    return centers


def nearest_index(centers, value):
    best_i = 0
    best_d = None
    for i, center in enumerate(centers):
        dist = abs(value - center)
        if best_d is None or dist < best_d:
            best_d = dist
            best_i = i
    return best_i, best_d


def coarse_mask_3ch_u8(B, G, R, tb, tg, tr, coarse_tol=COARSE_TOL):
    def channel_range(channel, target):
        if target == 0:
            return channel <= coarse_tol
        if target == 255:
            return channel >= 255 - coarse_tol
        lo = max(0, target - coarse_tol)
        hi = min(255, target + coarse_tol)
        return (channel >= lo) & (channel <= hi)

    return channel_range(B, tb) & channel_range(G, tg) & channel_range(R, tr)


def refine_abs_on_candidates_u8(B, G, R, candidate, tb, tg, tr, tol=TOL):
    if not candidate.any():
        return candidate
    flat = candidate.ravel()
    indices = np.flatnonzero(flat)
    if indices.size == 0:
        return candidate

    b = B.ravel()[indices].astype(np.int16)
    g = G.ravel()[indices].astype(np.int16)
    r = R.ravel()[indices].astype(np.int16)
    ok = (np.abs(b - tb) <= tol) & (np.abs(g - tg) <= tol) & (np.abs(r - tr) <= tol)
    output = np.zeros_like(flat, dtype=bool)
    output[indices] = ok
    return output.reshape(candidate.shape)


def mask_color_2stage_u8(B, G, R, target_bgr):
    tb, tg, tr = target_bgr
    candidate = coarse_mask_3ch_u8(B, G, R, tb, tg, tr, coarse_tol=COARSE_TOL)
    return refine_abs_on_candidates_u8(B, G, R, candidate, tb, tg, tr, tol=TOL)


def seg_key_quant(x0, x1, quant=KEY_QUANT):
    qx0 = ((x0 + quant // 2) // quant) * quant
    qx1 = ((x1 + quant // 2) // quant) * quant
    return int(qx0), int(qx1)


def find_rects_by_rle_fuzzy(mask: np.ndarray, min_seg_len=MIN_SEG_LEN, min_rect=MIN_SEG_LEN, quant=KEY_QUANT):
    height, width = mask.shape
    active = {}
    updated_this_row = set()
    neighbor_offsets = (-quant, 0, quant)
    rects = []

    for y in range(height):
        updated_this_row.clear()
        row = mask[y].view(np.uint8)
        diff = np.diff(row, prepend=0, append=0)
        starts = np.where(diff == 1)[0]
        ends = np.where(diff == -1)[0]

        segments = []
        for x0, x1 in zip(starts, ends):
            if (x1 - x0) >= min_seg_len:
                segments.append((int(x0), int(x1)))

        for x0, x1 in segments:
            base_k0, base_k1 = seg_key_quant(x0, x1, quant=quant)
            found_key = None
            for dx0 in neighbor_offsets:
                for dx1 in neighbor_offsets:
                    key = (base_k0 + dx0, base_k1 + dx1)
                    if key in active and key not in updated_this_row:
                        found_key = key
                        break
                if found_key is not None:
                    break

            if found_key is None:
                key = (base_k0, base_k1)
                active[key] = [x0, x1, y, y + 1]
                updated_this_row.add(key)
            else:
                ax0, ax1, ay0, ay1 = active[found_key]
                ax0 = min(ax0, x0)
                ax1 = max(ax1, x1)
                ay1 = y + 1
                new_key = seg_key_quant(ax0, ax1, quant=quant)
                if new_key != found_key:
                    del active[found_key]
                    active[new_key] = [ax0, ax1, ay0, ay1]
                    updated_this_row.add(new_key)
                else:
                    active[found_key] = [ax0, ax1, ay0, ay1]
                    updated_this_row.add(found_key)

        to_close = [key for key in list(active.keys()) if key not in updated_this_row]
        for key in to_close:
            x0, x1, y0, y1 = active[key]
            if (x1 - x0) >= min_rect and (y1 - y0) >= min_rect:
                rects.append((x0, y0, x1, y1))
            del active[key]

    for x0, x1, y0, y1 in active.values():
        if (x1 - x0) >= min_seg_len and (y1 - y0) >= min_seg_len:
            rects.append((x0, y0, x1, y1))

    return rects


def build_grid_from_blocks(blocks):
    if not blocks:
        return None, [], [], []

    minx = min(block["x0"] for block in blocks)
    miny = min(block["y0"] for block in blocks)
    maxx = max(block["x1"] for block in blocks) - 1
    maxy = max(block["y1"] for block in blocks) - 1
    feature_rect = (minx, miny, maxx, maxy)

    x_centers = cluster_1d([block["cx"] for block in blocks], tol=6)
    y_centers = cluster_1d([block["cy"] for block in blocks], tol=6)
    y_centers_desc = sorted(y_centers, reverse=True)

    rows = len(y_centers_desc)
    cols = len(x_centers)
    grid = [[0 for _ in range(cols)] for __ in range(rows)]
    priority = {0: 0, 1: 1, 2: 2, 3: 3}

    for block in blocks:
        col, dx = nearest_index(x_centers, block["cx"])
        row, dy = nearest_index(y_centers_desc, block["cy"])
        if dx <= 10 and dy <= 10:
            current = grid[row][col]
            if priority[block["v"]] >= priority[current]:
                grid[row][col] = block["v"]

    return feature_rect, x_centers, y_centers_desc, grid


def detect_blocks_in_window_from_fullscreen(full_bgra: np.ndarray, capture_left: int, capture_top: int, win_client_screen_bbox):
    x0, y0, x1, y1, cw, ch = win_client_screen_bbox
    lx0 = x0 - capture_left
    ly0 = y0 - capture_top
    lx1 = x1 - capture_left
    ly1 = y1 - capture_top

    height, width, _ = full_bgra.shape
    lx0c = max(0, min(width, lx0))
    lx1c = max(0, min(width, lx1))
    ly0c = max(0, min(height, ly0))
    ly1c = max(0, min(height, ly1))
    if lx1c <= lx0c or ly1c <= ly0c:
        return [], None, [], None, None, {"clipped": True}

    roi = full_bgra[ly0c:ly1c, lx0c:lx1c, :]
    B = roi[:, :, 0]
    G = roi[:, :, 1]
    R = roi[:, :, 2]

    blocks = []
    for value, (_name, target_bgr) in COLOR_MAP.items():
        mask = mask_color_2stage_u8(B, G, R, target_bgr)
        rects = find_rects_by_rle_fuzzy(mask, min_seg_len=MIN_SEG_LEN, min_rect=MIN_SEG_LEN, quant=KEY_QUANT)
        for rx0, ry0, rx1, ry1 in rects:
            bw = rx1 - rx0
            bh = ry1 - ry0
            if bw < MIN_BLOCK or bh < MIN_BLOCK:
                continue
            if abs(bw - bh) > int(max(bw, bh) * SQUARE_TOL_RATIO):
                continue
            cx = rx0 + bw // 2
            cy = ry0 + bh // 2
            blocks.append({"v": value, "x0": rx0, "y0": ry0, "x1": rx1, "y1": ry1, "cx": cx, "cy": cy})

    if not blocks:
        return [], None, [], None, None, {"clipped": False, "roi_size": (roi.shape[1], roi.shape[0])}

    feature_rect, x_centers, y_centers_desc, grid = build_grid_from_blocks(blocks)
    return blocks, feature_rect, grid, x_centers, y_centers_desc, {"clipped": False, "roi_size": (roi.shape[1], roi.shape[0])}


def format_grid_for_log(grid):
    if not grid:
        return "（空）"
    rows = len(grid)
    cols = len(grid[0]) if rows else 0
    lines = [
        f"网格尺寸：{rows} 行 x {cols} 列（row0=底行，(1,1)=左下角）",
        "显示顺序（从上到下）：",
    ]
    for row in range(rows - 1, -1, -1):
        lines.append("  " + " ".join(str(v) for v in grid[row]))
    return "\n".join(lines)


def classify_patch_3x3(roi_bgra: np.ndarray, x: int, y: int, tol=TOL):
    height, width = roi_bgra.shape[:2]
    x0 = max(0, x - 1)
    x1 = min(width, x + 2)
    y0 = max(0, y - 1)
    y1 = min(height, y + 2)
    patch = roi_bgra[y0:y1, x0:x1, :3].astype(np.int16)
    if patch.size == 0:
        return 0

    best_value = 0
    best_count = 0
    total = patch.shape[0] * patch.shape[1]

    for value, (_name, bgr) in COLOR_MAP.items():
        tb, tg, tr = bgr
        diff = np.abs(patch - np.array([tb, tg, tr], dtype=np.int16))
        ok = (diff[:, :, 0] <= tol) & (diff[:, :, 1] <= tol) & (diff[:, :, 2] <= tol)
        count = int(ok.sum())
        if count > best_count:
            best_count = count
            best_value = value

    if best_count >= max(1, int(total * 0.55)):
        return best_value
    return 0


def fast_update_grid_from_fullscreen(full_bgra: np.ndarray, capture_left: int, capture_top: int, client_bbox_screen, x_centers, y_centers_desc):
    x0, y0, x1, y1, cw, ch = client_bbox_screen
    lx0 = x0 - capture_left
    ly0 = y0 - capture_top
    lx1 = x1 - capture_left
    ly1 = y1 - capture_top

    height, width, _ = full_bgra.shape
    lx0c = max(0, min(width, lx0))
    lx1c = max(0, min(width, lx1))
    ly0c = max(0, min(height, ly0))
    ly1c = max(0, min(height, ly1))
    if lx1c <= lx0c or ly1c <= ly0c:
        return None

    roi = full_bgra[ly0c:ly1c, lx0c:lx1c, :]
    rows = len(y_centers_desc)
    cols = len(x_centers)
    grid = [[0 for _ in range(cols)] for __ in range(rows)]

    for row, cy in enumerate(y_centers_desc):
        for col, cx in enumerate(x_centers):
            grid[row][col] = classify_patch_3x3(roi, int(cx), int(cy), tol=TOL)

    return grid


def score_profile_match(profile: WindowProfile, hwnd: int):
    title_norm = normalize_window_title(win32gui.GetWindowText(hwnd))
    class_name = get_window_class_name(hwnd)
    client_size = get_client_size(hwnd)

    score = 0
    if profile.title_norm:
        score += 0 if profile.title_norm == title_norm else 60
    if profile.class_name:
        score += 0 if profile.class_name == class_name else 25
    if profile.client_size != (0, 0):
        score += abs(profile.client_size[0] - client_size[0]) // 8
        score += abs(profile.client_size[1] - client_size[1]) // 8
    if profile.source_index >= 0:
        score += profile.source_index * 0
    return score


def _is_key_down(vk: int) -> bool:
    return (user32.GetAsyncKeyState(vk) & 0x8000) != 0


class AsyncKeyPoller:
    def __init__(self, app, interval_sec=0.01):
        self.app = app
        self.interval = interval_sec
        self._stop = threading.Event()
        self._thread = None
        self._prev = {}

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.app.log("热键轮询已启动（GetAsyncKeyState）。")

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                self.app.log_async(f"[Poller] 异常：{exc}")
            time.sleep(self.interval)

    def tick(self):
        wow_hwnds = self.app.get_wow_hwnds_snapshot()
        foreground = win32gui.GetForegroundWindow()
        wow_active = foreground in wow_hwnds if wow_hwnds else False

        watch = {VK_F12}
        if not self.app.is_suspended():
            watch |= {VK_CAPITAL, VK_F4, VK_0, VK_OEM_3, VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN}
            watch |= self.app.get_global_vk_set_snapshot()

        for vk in list(watch):
            down = _is_key_down(vk)
            prev = self._prev.get(vk, False)
            if down == prev:
                continue
            self._prev[vk] = down

            if vk == VK_F12:
                if not down:
                    self.app.run_on_ui(self.app.toggle_suspend_from_hotkey)
                continue

            if not wow_active or self.app.is_suspended():
                continue

            self.app.run_on_ui(self.app.on_key_transition, vk, down)


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("网易有爱")

        self.ui_queue = queue.Queue()
        self._lock = threading.Lock()

        self.ui_scale = self._calc_ui_scale()
        self._ui_family = "微软雅黑"
        self._ui_font_size = self._calc_font_size()

        self.style = ttk.Style()
        self.apply_global_font(self._ui_family, self._ui_font_size)

        self.default_bg = self.root.cget("bg")
        self._apply_bg_to_ttk(self.default_bg)

        self.runtime = RuntimeSettings()
        self.row_states = []
        self.row_widgets = []

        self.wow_hwnds = []
        self.wa_profiles = {}
        self.global_vk_set = set()
        self.loaded_profiles = []

        self.output_on = False
        self.heal_on = False
        self.suspend_on = False
        self.f7_anti_afk_on = False
        self._resume_state = {"output": False, "heal": False, "f7": False}
        self.f7_last_time = {}
        self._b_suppressed = False

        self.worker_thread = None
        self.worker_stop = threading.Event()

        self._build_variables()
        self._build_ui()
        self._bind_variable_traces()
        self._sync_runtime_from_vars()

        self.poller = AsyncKeyPoller(self)
        self.poller.start()

        self.root.after(UI_POLL_INTERVAL_MS, self.process_ui_queue)
        self.root.after(200, lambda: self.load_config(auto=True))
        self.root.after(450, self.on_refresh_windows)
        self.root.after(700, self.place_self_as_window6)
        self.root.after(900, self.update_monitor_status)

    def _build_variables(self):
        self.keyword_var = tk.StringVar(value=self.runtime.title_keyword)
        self.contains_var = tk.BooleanVar(value=self.runtime.contains)
        self.global_keys_var = tk.StringVar(value=self.runtime.global_keys_text)
        self.scan_interval_ms_var = tk.StringVar(value=str(self.runtime.scan_interval_ms))
        self.key_delay_min_var = tk.StringVar(value=str(self.runtime.key_delay_min_ms))
        self.key_delay_max_var = tk.StringVar(value=str(self.runtime.key_delay_max_ms))
        self.caps_toggle_heal_var = tk.BooleanVar(value=self.runtime.caps_toggle_heal)
        self.arrow_map_mode_var = tk.IntVar(value=self.runtime.arrow_map_mode)
        self.heal_burst_key_var = tk.StringVar(value=self.runtime.heal_burst_key)
        self.dual_layout_enabled_var = tk.BooleanVar(value=self.runtime.dual_layout_enabled)
        self.monitor_status_var = tk.StringVar(value="显示器：尚未检测")

    def _build_ui(self):
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True)

        self.tab_init = ttk.Frame(self.nb)
        self.tab_pump = ttk.Frame(self.nb)
        self.tab_custom = ttk.Frame(self.nb)
        self.nb.add(self.tab_init, text="初始化")
        self.nb.add(self.tab_pump, text="执行控制")
        self.nb.add(self.tab_custom, text="自定义")

        self._build_init_tab()
        self._build_pump_tab()
        self._build_custom_tab()

    def _build_init_tab(self):
        frame = ttk.Frame(self.tab_init, padding=self._scale_i(12))
        frame.pack(fill="both", expand=True)

        row_title = ttk.Frame(frame)
        row_title.pack(fill="x", pady=(0, self._scale_i(8)))

        ttk.Label(row_title, text="窗口标题：").pack(side="left")
        ttk.Entry(row_title, textvariable=self.keyword_var, width=16).pack(
            side="left", padx=(self._scale_i(6), self._scale_i(8))
        )
        ttk.Checkbutton(row_title, text="包含匹配", variable=self.contains_var).pack(
            side="left", padx=(0, self._scale_i(10))
        )

        ttk.Label(row_title, text="全局按键：").pack(side="left")
        ttk.Entry(row_title, textvariable=self.global_keys_var, width=30).pack(
            side="left", padx=(self._scale_i(6), 0), fill="x", expand=True
        )

        row_interval = ttk.Frame(frame)
        row_interval.pack(fill="x", pady=(0, self._scale_i(8)))
        ttk.Label(row_interval, text="扫描间隔（毫秒）：").pack(side="left")
        ttk.Entry(row_interval, textvariable=self.scan_interval_ms_var, width=16).pack(
            side="left", padx=(self._scale_i(6), 0), fill="x", expand=True
        )

        row_delay = ttk.Frame(frame)
        row_delay.pack(fill="x", pady=(0, self._scale_i(8)))
        ttk.Label(row_delay, text="按键延迟（毫秒）：").pack(side="left")
        ttk.Entry(row_delay, textvariable=self.key_delay_min_var, width=6).pack(side="left", padx=(self._scale_i(6), 0))
        ttk.Label(row_delay, text="~").pack(side="left", padx=self._scale_i(4))
        ttk.Entry(row_delay, textvariable=self.key_delay_max_var, width=6).pack(side="left")

        row_caps = ttk.Frame(frame)
        row_caps.pack(fill="x", pady=(0, self._scale_i(8)))
        ttk.Checkbutton(
            row_caps,
            text="关闭 Caps 输出时，同时关闭治疗循环",
            variable=self.caps_toggle_heal_var,
        ).pack(side="left")

        row_btn = ttk.Frame(frame)
        row_btn.pack(fill="x", pady=(0, self._scale_i(10)))
        ttk.Button(row_btn, text="刷新窗口列表", command=self.on_refresh_windows).pack(side="left")
        ttk.Button(row_btn, text="一键平铺 WoW 窗口", command=self.on_layout_clicked).pack(
            side="left", padx=(self._scale_i(10), 0)
        )
        ttk.Button(row_btn, text="识别 WA 色块坐标", command=self.on_scan_clicked).pack(
            side="left", padx=(self._scale_i(10), 0)
        )
        ttk.Button(row_btn, text="保存配置", command=self.on_save_config).pack(
            side="left", padx=(self._scale_i(10), 0)
        )
        ttk.Button(row_btn, text="读取配置", command=self.on_load_config).pack(
            side="left", padx=(self._scale_i(10), 0)
        )

        sort_box = ttk.Labelframe(
            frame,
            text="窗口顺序调整（影响 1 号主窗、2-6 号从窗）",
            padding=self._scale_i(8),
        )
        sort_box.pack(fill="x", pady=(0, self._scale_i(10)))
        row_sort = ttk.Frame(sort_box)
        row_sort.pack(fill="x")

        self.lb_windows = tk.Listbox(
            row_sort,
            height=6,
            font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))),
        )
        self.lb_windows.pack(side="left", fill="both", expand=True)

        sort_btns = ttk.Frame(row_sort)
        sort_btns.pack(side="left", padx=(self._scale_i(10), 0), fill="y")
        ttk.Button(sort_btns, text="上移", command=self.on_move_up).pack(fill="x", pady=(0, self._scale_i(6)))
        ttk.Button(sort_btns, text="下移", command=self.on_move_down).pack(fill="x")

        ttk.Label(frame, text="输出日志：").pack(anchor="w", pady=(self._scale_i(6), 0))
        text_frame = ttk.Frame(frame)
        text_frame.pack(fill="both", expand=True)
        self.text = tk.Text(
            text_frame,
            wrap="word",
            height=14,
            font=(self._ui_family, max(9, int(round(11 * self.ui_scale)))),
        )
        self.text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(text_frame, orient="vertical", command=self.text.yview)
        scroll.pack(side="right", fill="y")
        self.text.configure(yscrollcommand=scroll.set)
        self.writer = TkTextWriter(self.text)

    def _build_pump_tab(self):
        pump = ttk.Frame(self.tab_pump, padding=self._scale_i(12))
        pump.pack(fill="both", expand=True)

        for i in range(MAX_WINDOWS):
            line = ttk.Frame(pump)
            line.pack(fill="x", pady=(0, self._scale_i(6)))

            ttk.Label(line, text=f"{i + 1} 号窗：").pack(side="left")

            default_role = ROLE_OUTPUT if i in (0, 2) else ROLE_HEAL
            role_var = tk.StringVar(value=get_role_label(default_role))
            a_default, b_default = DEFAULT_ROW_PRESETS[default_role]
            a_var = tk.StringVar(value=a_default)
            b_var = tk.StringVar(value=b_default)
            status_var = tk.StringVar(value="")

            cb = ttk.Combobox(
                line,
                values=[ROLE_LABELS[ROLE_OUTPUT], ROLE_LABELS[ROLE_HEAL], ROLE_LABELS[ROLE_SCROLL]],
                textvariable=role_var,
                width=8,
                state="readonly",
            )
            cb.pack(side="left", padx=(self._scale_i(6), self._scale_i(10)))

            ttk.Label(line, text="滚键串：").pack(side="left")
            ent_a = ttk.Entry(line, textvariable=a_var, width=12)
            ent_a.pack(side="left", padx=(self._scale_i(6), self._scale_i(10)))

            ttk.Label(line, text="填充键：").pack(side="left")
            ent_b = ttk.Entry(line, textvariable=b_var, width=6)
            ent_b.pack(side="left", padx=(self._scale_i(6), self._scale_i(10)))

            ent_status = ttk.Entry(line, textvariable=status_var)
            ent_status.pack(side="left", padx=(self._scale_i(6), 0), fill="x", expand=True)

            row_widgets = RowWidgets(
                frame=line,
                role_var=role_var,
                a_var=a_var,
                b_var=b_var,
                status_var=status_var,
                cb=cb,
                ent_a=ent_a,
                ent_b=ent_b,
                ent_status=ent_status,
                index=i,
            )
            self.row_widgets.append(row_widgets)
            self.row_states.append(RowState(role_code=default_role, a_text=a_default, b_text=b_default))

            cb.bind("<<ComboboxSelected>>", lambda _evt, idx=i: self.on_role_changed(idx))

        self.bottom = tk.Frame(pump, height=self._scale_i(110), bg=self.default_bg)
        self.bottom.pack(side="bottom", fill="x", pady=(self._scale_i(12), 0))
        self.bottom.pack_propagate(False)

        btn_font = (self._ui_family, max(9, int(round(11 * self.ui_scale))))
        self.btn_caps = tk.Button(self.bottom, text="Caps\n输出", font=btn_font, bg="#E5F1FB", command=self.toggle_caps_output)
        self.btn_f4 = tk.Button(self.bottom, text="F4\n治疗", font=btn_font, bg="#E5F1FB", command=self.toggle_f4_heal)
        self.btn_f5 = tk.Button(self.bottom, text="F5\n一键分散", font=btn_font, bg="#E5F1FB", command=lambda: self.broadcast_tap_to_all("F5"))
        self.btn_f6 = tk.Button(self.bottom, text="F6\n冠军试炼", font=btn_font, bg="#E5F1FB", command=lambda: self.broadcast_tap_to_all("F6"))
        self.btn_f7 = tk.Button(self.bottom, text="F7\n防暂离", font=btn_font, bg="#E5F1FB", command=self.toggle_f7_anti_afk)
        self.btn_f12 = tk.Button(self.bottom, text="F12\n挂起", font=btn_font, bg="#E5F1FB", command=self.toggle_suspend)

        self._place_bottom_buttons()
        self.update_visible_rows(0)

    def _build_custom_tab(self):
        custom = ttk.Frame(self.tab_custom, padding=self._scale_i(12))
        custom.pack(fill="both", expand=True)

        box_init = ttk.Labelframe(custom, text="快捷：执行初始化动作", padding=self._scale_i(10))
        box_init.pack(fill="x", pady=(0, self._scale_i(10)))
        ttk.Label(
            box_init,
            text="说明：等同于程序启动时的动作（自动读配置 -> 刷新窗口列表 -> GUI 摆位）。",
        ).pack(anchor="w")
        ttk.Button(box_init, text="执行初始化动作", command=self.on_run_startup_actions).pack(
            anchor="w", pady=(self._scale_i(8), 0)
        )

        box_layout = ttk.Labelframe(custom, text="布局：单屏 / 双屏", padding=self._scale_i(10))
        box_layout.pack(fill="x", pady=(0, self._scale_i(10)))
        ttk.Label(box_layout, textvariable=self.monitor_status_var).pack(anchor="w")
        ttk.Checkbutton(
            box_layout,
            text="启用双屏布局：主屏仅放 1 号窗，副屏按 2x2 摆放 2-5 号窗",
            variable=self.dual_layout_enabled_var,
        ).pack(anchor="w", pady=(self._scale_i(6), 0))
        ttk.Button(box_layout, text="检测显示器", command=self.update_monitor_status).pack(
            anchor="w", pady=(self._scale_i(8), 0)
        )

        box_arrow = ttk.Labelframe(custom, text="功能一：方向键映射（对非前台窗口）", padding=self._scale_i(10))
        box_arrow.pack(fill="x", pady=(0, self._scale_i(10)))
        ttk.Radiobutton(
            box_arrow,
            text="配置 1（默认）：左/右 映射为 S / F，上/下 保持原键",
            variable=self.arrow_map_mode_var,
            value=1,
        ).pack(anchor="w", pady=(0, self._scale_i(6)))
        ttk.Radiobutton(
            box_arrow,
            text="配置 2：左/右 映射为 A / D，上/下 保持原键",
            variable=self.arrow_map_mode_var,
            value=2,
        ).pack(anchor="w")

        box_burst = ttk.Labelframe(custom, text='功能二：“治疗爆发键”（默认 K）', padding=self._scale_i(10))
        box_burst.pack(fill="x", pady=(0, self._scale_i(10)))
        row_burst = ttk.Frame(box_burst)
        row_burst.pack(fill="x")
        ttk.Label(row_burst, text="治疗爆发键：").pack(side="left")
        ttk.Entry(row_burst, textvariable=self.heal_burst_key_var, width=10).pack(
            side="left", padx=(self._scale_i(8), 0)
        )
        ttk.Label(
            box_burst,
            text="说明：当治疗逻辑本轮 pick(3) 有命中时，会先额外按一次这个按键。",
        ).pack(anchor="w", pady=(self._scale_i(8), 0))

    def _bind_variable_traces(self):
        for var in (
            self.keyword_var,
            self.contains_var,
            self.global_keys_var,
            self.scan_interval_ms_var,
            self.key_delay_min_var,
            self.key_delay_max_var,
            self.caps_toggle_heal_var,
            self.arrow_map_mode_var,
            self.heal_burst_key_var,
            self.dual_layout_enabled_var,
        ):
            var.trace_add("write", lambda *_args: self._sync_runtime_from_vars())

        for idx, row in enumerate(self.row_widgets):
            row.role_var.trace_add("write", lambda *_args, index=idx: self._sync_row_state(index))
            row.a_var.trace_add("write", lambda *_args, index=idx: self._sync_row_state(index))
            row.b_var.trace_add("write", lambda *_args, index=idx: self._sync_row_state(index))

    def _sync_runtime_from_vars(self):
        with self._lock:
            self.runtime.title_keyword = (self.keyword_var.get() or "").strip()
            self.runtime.contains = bool(self.contains_var.get())
            self.runtime.global_keys_text = (self.global_keys_var.get() or "").strip()
            self.runtime.scan_interval_ms = self._safe_int(self.scan_interval_ms_var.get(), 100, 10, 5000)
            self.runtime.key_delay_min_ms = self._safe_int(self.key_delay_min_var.get(), 5, 0, 1000)
            max_default = max(self.runtime.key_delay_min_ms, self._safe_int(self.key_delay_max_var.get(), 50, 0, 1000))
            self.runtime.key_delay_max_ms = max_default
            self.runtime.caps_toggle_heal = bool(self.caps_toggle_heal_var.get())
            self.runtime.arrow_map_mode = 1 if int(self.arrow_map_mode_var.get() or 1) == 1 else 2
            self.runtime.heal_burst_key = self._normalize_single_key_token(self.heal_burst_key_var.get())
            self.runtime.dual_layout_enabled = bool(self.dual_layout_enabled_var.get())
            self.global_vk_set = self._parse_global_vk_set(self.runtime.global_keys_text)

    def _sync_row_state(self, index: int):
        row = self.row_widgets[index]
        with self._lock:
            self.row_states[index].role_code = normalize_role_value(row.role_var.get())
            self.row_states[index].a_text = row.a_var.get()
            self.row_states[index].b_text = row.b_var.get()
            self.row_states[index].status_text = row.status_var.get()

    def _safe_int(self, value: str, default: int, min_value: int, max_value: int) -> int:
        try:
            num = int((value or "").strip())
        except Exception:
            num = default
        return max(min_value, min(max_value, num))

    def _parse_global_vk_set(self, text: str):
        tokens = [token for token in (text or "").split() if token.strip()]
        vk_set = set()
        for token in tokens:
            vk = map_vk_token(token)
            if vk is not None:
                vk_set.add(vk)
        return vk_set

    def _calc_ui_scale(self) -> float:
        sw, _sh = get_screen_size()
        scale = float(sw) / 3840.0
        return max(0.45, min(1.25, scale))

    def _calc_font_size(self) -> int:
        size = int(round(16 * self.ui_scale))
        return max(10, min(20, size))

    def _scale_i(self, value: int) -> int:
        return int(round(value * self.ui_scale))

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
                tkfont.nametofont(name).configure(family=family, size=size)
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

    def run_on_ui(self, callback, *args, **kwargs):
        self.ui_queue.put((callback, args, kwargs))

    def process_ui_queue(self):
        while True:
            try:
                callback, args, kwargs = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback(*args, **kwargs)
            except Exception as exc:
                self.writer.append(f"[UI] 执行回调异常：{exc}\n")
        self.root.after(UI_POLL_INTERVAL_MS, self.process_ui_queue)

    def log(self, msg=""):
        self.writer.append(str(msg) + "\n")

    def log_async(self, msg=""):
        self.run_on_ui(self.log, msg)

    def set_row_status(self, row_index: int, text: str):
        if 0 <= row_index < len(self.row_widgets):
            self.row_widgets[row_index].status_var.set(text)
            self._sync_row_state(row_index)

    def set_row_status_async(self, row_index: int, text: str):
        self.run_on_ui(self.set_row_status, row_index, text)

    def set_row_fill_value(self, row_index: int, value: str):
        if 0 <= row_index < len(self.row_widgets):
            self.row_widgets[row_index].b_var.set(value)
            self._sync_row_state(row_index)

    def set_row_fill_value_async(self, row_index: int, value: str):
        self.run_on_ui(self.set_row_fill_value, row_index, value)

    def _place_bottom_buttons(self):
        width, height = self._scale_i(160), self._scale_i(90)
        gap = self._scale_i(10)
        x = self._scale_i(10)
        y = self._scale_i(10)
        for button in (self.btn_caps, self.btn_f4, self.btn_f5, self.btn_f6, self.btn_f7, self.btn_f12):
            button.place(x=x, y=y, width=width, height=height)
            x += width + gap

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

    def get_runtime_snapshot(self):
        with self._lock:
            return RuntimeSettings(**self.runtime.__dict__)

    def get_row_state_snapshot(self):
        with self._lock:
            return [RowState(**state.__dict__) for state in self.row_states]

    def get_wow_hwnds_snapshot(self):
        with self._lock:
            return list(self.wow_hwnds)

    def get_profiles_snapshot(self):
        with self._lock:
            return dict(self.wa_profiles)

    def get_global_vk_set_snapshot(self):
        with self._lock:
            return set(self.global_vk_set)

    def is_suspended(self):
        return bool(self.suspend_on)

    def _merge_hwnd_order_keep_previous(self, new_hwnds):
        with self._lock:
            old = [hwnd for hwnd in self.wow_hwnds if win32gui.IsWindow(hwnd)]

        new_set = {hwnd for hwnd in new_hwnds if win32gui.IsWindow(hwnd)}
        merged = []
        seen = set()

        for hwnd in old:
            if hwnd in new_set and hwnd not in seen:
                merged.append(hwnd)
                seen.add(hwnd)
        for hwnd in new_hwnds:
            if hwnd in new_set and hwnd not in seen:
                merged.append(hwnd)
                seen.add(hwnd)
        return merged

    def update_monitor_status(self):
        try:
            monitors = get_monitors_workareas()
            primary, secondary = pick_primary_and_secondary(monitors)
            if not primary:
                self.monitor_status_var.set("显示器：检测失败")
                return

            def fmt_rect(rect):
                left, top, right, bottom = rect
                return f"({left},{top})-({right},{bottom}) {right-left}x{bottom-top}"

            msg = f"显示器：共 {len(monitors)} 块 | 主屏 Work={fmt_rect(primary['work'])} Monitor={fmt_rect(primary['monitor'])}"
            if secondary:
                msg += f" | 副屏 Work={fmt_rect(secondary['work'])} Monitor={fmt_rect(secondary['monitor'])}"
            else:
                msg += " | 未检测到副屏"
            self.monitor_status_var.set(msg)

            if len(monitors) < 2:
                self.dual_layout_enabled_var.set(False)
        except Exception as exc:
            self.monitor_status_var.set(f"显示器：检测异常 {exc}")

    def on_run_startup_actions(self):
        self.log("[初始化] 执行：读取配置 -> 刷新窗口列表 -> GUI 摆位")
        self.root.after(0, lambda: self.load_config(auto=True))
        self.root.after(250, self.on_refresh_windows)
        self.root.after(500, self.place_self_as_window6)
        self.root.after(750, self.update_monitor_status)

    def on_refresh_windows(self):
        settings = self.get_runtime_snapshot()
        if not settings.title_keyword:
            self.log("窗口标题不能为空。")
            return

        new_hwnds = enum_windows_by_title(settings.title_keyword, settings.contains)
        hwnds = self._merge_hwnd_order_keep_previous(new_hwnds)

        with self._lock:
            self.wow_hwnds = hwnds
            self.wa_profiles = {hwnd: profile for hwnd, profile in self.wa_profiles.items() if hwnd in hwnds}

        self.refresh_listbox()
        self.update_visible_rows(len(hwnds))

        keys_dbg = [token for token in settings.global_keys_text.split() if token.strip()]
        self.log(f"[刷新] 找到 WoW 窗口：{len(hwnds)} 个 | 解析全局按键：{len(self.get_global_vk_set_snapshot())} 个 | keys={keys_dbg}")

        if self.loaded_profiles:
            self.apply_loaded_profiles()

    def refresh_listbox(self):
        self.lb_windows.delete(0, "end")
        for index, hwnd in enumerate(self.get_wow_hwnds_snapshot(), start=1):
            title = win32gui.GetWindowText(hwnd)
            self.lb_windows.insert("end", f"{index}. {title} (hwnd={hwnd})")

    def on_move_up(self):
        selection = self.lb_windows.curselection()
        if not selection:
            return
        idx = selection[0]
        if idx <= 0:
            return
        with self._lock:
            self.wow_hwnds[idx - 1], self.wow_hwnds[idx] = self.wow_hwnds[idx], self.wow_hwnds[idx - 1]
        self.refresh_listbox()
        self.lb_windows.selection_set(idx - 1)

    def on_move_down(self):
        selection = self.lb_windows.curselection()
        if not selection:
            return
        idx = selection[0]
        hwnds = self.get_wow_hwnds_snapshot()
        if idx >= len(hwnds) - 1:
            return
        with self._lock:
            self.wow_hwnds[idx + 1], self.wow_hwnds[idx] = self.wow_hwnds[idx], self.wow_hwnds[idx + 1]
        self.refresh_listbox()
        self.lb_windows.selection_set(idx + 1)

    def update_visible_rows(self, wow_count: int):
        for index, row in enumerate(self.row_widgets, start=1):
            visible = index <= wow_count
            if visible:
                row.cb.configure(state="readonly")
                row.ent_a.configure(state="normal")
                row.ent_b.configure(state="normal")
                row.ent_status.configure(state="normal")
                row.frame.pack(fill="x", pady=(0, self._scale_i(6)))
            else:
                row.cb.configure(state="disabled")
                row.ent_a.configure(state="disabled")
                row.ent_b.configure(state="disabled")
                row.ent_status.configure(state="disabled")
                row.frame.pack_forget()

    def place_self_as_window6(self):
        try:
            self.root.update_idletasks()
            monitors = get_monitors_workareas()
            primary, _secondary = pick_primary_and_secondary(monitors)
            if not primary:
                return

            wl, wt, wr, wb = primary["work"]
            usable_w = max(1, wr - wl)
            usable_h = max(1, wb - wt)
            wt2 = wt + TOP_PAD_PX
            usable_h2 = max(1, usable_h - TOP_PAD_PX)

            two_thirds_w = (usable_w * 2) // 3
            one_third_w = usable_w - two_thirds_w
            two_thirds_h = (usable_h2 * 2) // 3
            one_third_h = usable_h2 - two_thirds_h

            target_client_x = wl + two_thirds_w
            target_client_y = wt2 + two_thirds_h
            target_client_w = one_third_w
            target_client_h = max(200, one_third_h)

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
                outer_x,
                outer_y,
                outer_w,
                outer_h,
                target_client_w,
                target_client_h,
            )
            self.log(f"[GUI] 已摆放到 6 号区域 | 客户区 {cw}x{ch}")
        except Exception as exc:
            self.log(f"[GUI] 摆放异常：{exc}")

    def on_layout_clicked(self):
        if self.is_suspended():
            self.log("[平铺] 当前处于挂起状态，已忽略。")
            return
        threading.Thread(target=self.run_layout_script, daemon=True).start()

    def _layout_windows_single(self, hwnds, work_rect):
        wl, wt, wr, wb = work_rect
        usable_w = max(1, wr - wl)
        usable_h = max(1, wb - wt)
        wt2 = wt + TOP_PAD_PX
        usable_h2 = max(1, usable_h - TOP_PAD_PX)

        two_thirds_w = (usable_w * 2) // 3
        one_third_w = usable_w - two_thirds_w
        two_thirds_h = (usable_h2 * 2) // 3
        one_third_h = usable_h2 - two_thirds_h

        positions = {
            1: (wl + 0, wt2 + 0, two_thirds_w, two_thirds_h),
            2: (wl + two_thirds_w, wt2 + 0, one_third_w, one_third_h),
            3: (wl + two_thirds_w, wt2 + one_third_h, one_third_w, one_third_h),
            4: (wl + 0, wt2 + two_thirds_h, one_third_w, one_third_h),
            5: (wl + one_third_w, wt2 + two_thirds_h, one_third_w, one_third_h),
            "6+": (wl + two_thirds_w, wt2 + two_thirds_h, one_third_w, one_third_h),
        }

        base_left, base_top, base_right, base_bottom = get_border_insets(hwnds[0])

        for idx, hwnd in enumerate(hwnds, start=1):
            client_x, client_y, client_w, client_h = positions[idx] if idx <= 5 else positions["6+"]
            outer_x = client_x - base_left
            outer_y = client_y - base_top
            outer_w = client_w + base_left + base_right
            outer_h = client_h + base_top + base_bottom
            calibrate_client_size_ceil(hwnd, outer_x, outer_y, outer_w, outer_h, client_w, client_h)

    def _layout_windows_dual(self, hwnds, primary_rect, secondary_rect):
        p_left, p_top, p_right, p_bottom = primary_rect
        s_left, s_top, s_right, s_bottom = secondary_rect

        p_top2 = p_top + TOP_PAD_PX
        s_top2 = s_top + TOP_PAD_PX
        p_w = max(1, p_right - p_left)
        p_h = max(1, p_bottom - p_top2)
        s_w = max(1, s_right - s_left)
        s_h = max(1, s_bottom - s_top2)

        base_left, base_top, base_right, base_bottom = get_border_insets(hwnds[0])

        def place(hwnd, cx, cy, cw, ch):
            outer_x = cx - base_left
            outer_y = cy - base_top
            outer_w = cw + base_left + base_right
            outer_h = ch + base_top + base_bottom
            calibrate_client_size_ceil(hwnd, outer_x, outer_y, outer_w, outer_h, cw, ch)

        if hwnds:
            place(hwnds[0], p_left, p_top2, p_w, p_h)

        cell_w = max(1, s_w // 2)
        cell_h = max(1, s_h // 2)
        secondary_slots = [
            (s_left, s_top2, cell_w, cell_h),
            (s_left + cell_w, s_top2, s_w - cell_w, cell_h),
            (s_left, s_top2 + cell_h, cell_w, s_h - cell_h),
            (s_left + cell_w, s_top2 + cell_h, s_w - cell_w, s_h - cell_h),
        ]

        for idx, hwnd in enumerate(hwnds[1:], start=2):
            slot = secondary_slots[min(idx - 2, len(secondary_slots) - 1)]
            place(hwnd, *slot)

    def run_layout_script(self):
        try:
            hwnds = self.get_wow_hwnds_snapshot()
            if not hwnds:
                self.log_async("未找到 WoW 窗口，请先刷新窗口列表。")
                return

            monitors = get_monitors_workareas()
            primary, secondary = pick_primary_and_secondary(monitors)
            settings = self.get_runtime_snapshot()

            self.log_async(f"[平铺] 窗口数：{len(hwnds)} | 双屏布局：{settings.dual_layout_enabled}")
            if settings.dual_layout_enabled and secondary:
                self._layout_windows_dual(hwnds, primary["work"], secondary["work"])
                self.log_async("[平铺] 已按双屏布局完成。")
            else:
                target_rect = primary["work"] if primary else get_work_area()
                self._layout_windows_single(hwnds, target_rect)
                self.log_async("[平铺] 已按单屏布局完成。")

            self.run_on_ui(self.update_visible_rows, len(hwnds))
        except Exception as exc:
            self.log_async(f"[平铺] 异常：{exc}")

    def on_scan_clicked(self):
        if self.is_suspended():
            self.log("[WA] 当前处于挂起状态，已忽略。")
            return
        threading.Thread(target=self.run_wa_scan_mss, daemon=True).start()

    def run_wa_scan_mss(self):
        try:
            hwnds = self.get_wow_hwnds_snapshot()
            if not hwnds:
                self.log_async("未找到 WoW 窗口，请先刷新窗口列表。")
                return

            bboxes = []
            for hwnd in hwnds:
                if win32gui.IsWindow(hwnd):
                    bboxes.append(get_client_rect_screen(hwnd))

            union = union_screen_bboxes(bboxes, pad=4)
            if not union:
                self.log_async("[WA] 无法计算截图区域。")
                return

            left, top, width, height = union
            self.log_async("\n===== 开始识别 WA 色块坐标（初始化）=====")
            t0 = time.perf_counter()
            with mss.mss() as sct:
                capture = capture_region_mss(sct, left, top, width, height)
            t1 = time.perf_counter()
            self.log_async(f"[截图] ROI={width}x{height} 耗时={(t1 - t0) * 1000:.2f} ms")

            new_profiles = {}
            for i, hwnd in enumerate(hwnds, start=1):
                title = win32gui.GetWindowText(hwnd)
                bbox = get_client_rect_screen(hwnd)
                x0, y0, x1, y1, cw, ch = bbox

                w0 = time.perf_counter()
                blocks, feature_rect, grid, x_centers, y_centers_desc, dbg = detect_blocks_in_window_from_fullscreen(
                    capture, left, top, bbox
                )
                w1 = time.perf_counter()

                self.log_async(f"[窗口{i}] {title}")
                self.log_async(
                    f"  Client(Screen)=({x0},{y0})-({x1},{y1}) {cw}x{ch} | ROI={dbg.get('roi_size')} | {(w1 - w0) * 1000:.2f} ms"
                )

                if not blocks:
                    self.log_async("  未识别到色块。\n")
                    continue

                self.log_async(f"  色块数：{len(blocks)} | 特征区（Client）={feature_rect}")
                self.log_async("  二维数组（0无 1蓝 2绿 3红；(1,1)=左下角）：")
                self.log_async(format_grid_for_log(grid))
                self.log_async("")

                new_profiles[hwnd] = build_window_profile(hwnd, feature_rect, x_centers, y_centers_desc, i - 1)

            with self._lock:
                self.wa_profiles = new_profiles

            self.log_async(f"===== 结束：已记录 WA Profile 数量 {len(new_profiles)} =====\n")
        except Exception as exc:
            self.log_async(f"[WA] 初始化异常：{exc}\n")

    def ensure_worker_running(self):
        need = (self.output_on or self.heal_on or self.f7_anti_afk_on) and (not self.is_suspended())
        if need and (self.worker_thread is None or not self.worker_thread.is_alive()):
            self.worker_stop.clear()
            self.worker_thread = threading.Thread(target=self.worker_loop, daemon=True)
            self.worker_thread.start()
            self.log("[Worker] 已启动。")

        if (not need) and self.worker_thread and self.worker_thread.is_alive():
            self.worker_stop.set()
            self.log("[Worker] 已请求停止。")

    def get_scan_interval_sec(self):
        return self.get_runtime_snapshot().scan_interval_ms / 1000.0

    def get_random_key_delay_sec(self):
        settings = self.get_runtime_snapshot()
        if settings.key_delay_min_ms == settings.key_delay_max_ms:
            return settings.key_delay_min_ms / 1000.0
        return random.uniform(settings.key_delay_min_ms, settings.key_delay_max_ms) / 1000.0

    @staticmethod
    def parse_key_tokens(text: str):
        text = (text or "").strip()
        if not text:
            return []
        if " " in text:
            return [token for token in text.split() if token.strip()]
        return list(text)

    @staticmethod
    def col_to_number_key(col_index_0: int):
        if col_index_0 == 9:
            return "0"
        return str(col_index_0 + 1)

    def _normalize_single_key_token(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        parts = text.split()
        return parts[0] if parts else text[:1]

    def resolve_single_vk(self, token: str):
        return map_vk_token(token) or (ord(token.upper()) if len(token) == 1 else None)

    def tap_token(self, hwnd: int, token: str, sent: list[str]):
        vk = self.resolve_single_vk(token)
        if vk is None:
            return False
        post_tap(hwnd, vk)
        sent.append(token)
        return True

    def tap_combo_token(self, hwnd: int, modifiers: list[int], token: str, sent: list[str]):
        vk = self.resolve_single_vk(token)
        if vk is None:
            return False
        post_combo_tap(hwnd, modifiers, vk)
        names = ["CTRL" if m == VK_CONTROL else "SHIFT" if m == VK_SHIFT else str(m) for m in modifiers]
        sent.append(f"{'+'.join(names)}+{token}")
        return True

    def send_prefix_tokens(self, hwnd: int, tokens: list[str], sent: list[str]):
        for token in tokens:
            if self.tap_token(hwnd, token, sent):
                time.sleep(self.get_random_key_delay_sec())

    def process_output_without_profile(self, hwnd: int, row: RowState):
        a_tokens = self.parse_key_tokens(row.a_text)
        fill_token = (row.b_text or "").strip()
        if not a_tokens and not fill_token:
            return "输出（无 WA）：未配置按键"

        sent = []
        self.send_prefix_tokens(hwnd, a_tokens, sent)
        if fill_token:
            self.tap_token(hwnd, fill_token, sent)
        return f"输出（无 WA）：scroll={a_tokens} fill={fill_token} | sent={sent}"

    def worker_loop(self):
        with mss.mss() as sct:
            while not self.worker_stop.is_set():
                try:
                    if self.is_suspended():
                        time.sleep(0.05)
                        continue

                    interval = self.get_scan_interval_sec()
                    t0 = time.perf_counter()

                    hwnds = self.get_wow_hwnds_snapshot()
                    profiles = self.get_profiles_snapshot()
                    rows = self.get_row_state_snapshot()

                    if self.f7_anti_afk_on and hwnds:
                        self._run_anti_afk(hwnds)

                    if self.output_on and hwnds:
                        for idx, hwnd in enumerate(hwnds[:MAX_WINDOWS]):
                            row = rows[idx]
                            if row.role_code != ROLE_SCROLL:
                                continue
                            self.set_row_status_async(idx, self.process_scroll_keys(hwnd, row))

                    if self.output_on and hwnds:
                        for idx, hwnd in enumerate(hwnds[:MAX_WINDOWS]):
                            row = rows[idx]
                            if row.role_code != ROLE_OUTPUT:
                                continue
                            if hwnd in profiles:
                                continue
                            self.set_row_status_async(idx, self.process_output_without_profile(hwnd, row))

                    grid_targets = []
                    if profiles and hwnds:
                        for idx, hwnd in enumerate(hwnds[:MAX_WINDOWS]):
                            row = rows[idx]
                            if row.role_code == ROLE_SCROLL:
                                continue
                            if row.role_code == ROLE_OUTPUT and self.output_on and hwnd in profiles:
                                grid_targets.append((idx, hwnd, row, profiles[hwnd]))
                            elif row.role_code == ROLE_HEAL and self.heal_on and hwnd in profiles:
                                grid_targets.append((idx, hwnd, row, profiles[hwnd]))
                            elif row.role_code == ROLE_HEAL and self.heal_on and hwnd not in profiles:
                                self.set_row_status_async(idx, "未加载 WA profile")

                    if grid_targets:
                        bboxes = [get_client_rect_screen(hwnd) for _idx, hwnd, _row, _profile in grid_targets]
                        union = union_screen_bboxes(bboxes, pad=4)
                        if union:
                            left, top, width, height = union
                            capture = capture_region_mss(sct, left, top, width, height)
                            for idx, hwnd, row, profile in grid_targets:
                                bbox = get_client_rect_screen(hwnd)
                                grid = fast_update_grid_from_fullscreen(
                                    capture,
                                    left,
                                    top,
                                    bbox,
                                    profile.x_centers,
                                    profile.y_centers_desc,
                                )
                                if grid is None:
                                    continue

                                if row.role_code == ROLE_OUTPUT:
                                    out_text = self.process_output(idx, hwnd, grid, row)
                                elif row.role_code == ROLE_HEAL:
                                    out_text = self.process_heal(hwnd, grid, row)
                                else:
                                    out_text = "row0=" + "".join(str(v) for v in (grid[0] if grid else []))
                                self.set_row_status_async(idx, out_text)

                    spent = time.perf_counter() - t0
                    sleep_left = interval - spent
                    if sleep_left > 0:
                        time.sleep(sleep_left)
                except Exception as exc:
                    self.log_async(f"[Worker] 循环异常：{exc}")
                    time.sleep(0.1)

    def _run_anti_afk(self, hwnds):
        current_time = time.time()
        for hwnd in hwnds:
            last_time = self.f7_last_time.get(hwnd, 0.0)
            elapsed = current_time - last_time
            next_interval = self.f7_last_time.get(f"{hwnd}_interval", random.uniform(1, 10))
            if elapsed >= next_interval:
                key_choice = random.choice([VK_SPACE, VK_1])
                post_tap(hwnd, key_choice)
                self.f7_last_time[hwnd] = current_time
                self.f7_last_time[f"{hwnd}_interval"] = random.uniform(1, 10)

    def process_output(self, row_index: int, hwnd: int, grid, row: RowState):
        if not grid:
            return "输出：grid 为空"
        row0 = grid[0]
        cols = len(row0)
        if cols == 0:
            return "输出：row0 为空"

        a_tokens = self.parse_key_tokens(row.a_text)
        fill_token = (row.b_text or "").strip()
        hits = [col for col in range(cols - 1, -1, -1) if row0[col] in (1, 3)]
        sent = []

        if not hits:
            self.send_prefix_tokens(hwnd, a_tokens, sent)
            if fill_token:
                self.tap_token(hwnd, fill_token, sent)
            return f"输出：row0={''.join(str(v) for v in row0)} | sent={sent}"

        chosen = hits[:3]
        for col in chosen:
            if row0[col] == 3:
                new_fill = self.col_to_number_key(col)
                fill_token = new_fill
                self.set_row_fill_value_async(row_index, new_fill)
                break

        for col in chosen:
            num_key = self.col_to_number_key(col)
            if self.tap_token(hwnd, num_key, sent):
                time.sleep(self.get_random_key_delay_sec())
            self.send_prefix_tokens(hwnd, a_tokens, sent)

        return f"输出：row0={''.join(str(v) for v in row0)} | hit={chosen} | sent={sent}"

    def process_heal(self, hwnd: int, grid, row: RowState):
        if len(grid) < 5:
            return "治疗：grid 行数不足 5"
        cols = len(grid[0]) if grid else 0
        if cols < 10:
            return "治疗：列数不足 10"

        a_tokens = self.parse_key_tokens(row.a_text)
        fill_token = (row.b_text or "").strip()

        candidates = []
        for r in range(1, min(5, len(grid))):
            for c in range(0, min(10, cols)):
                candidates.append((r, c, grid[r][c]))

        def pick(color_value):
            items = [(r, c) for r, c, value in candidates if value == color_value]
            random.shuffle(items)
            return items[:3]

        picked_red = pick(3)
        picked = picked_red or pick(2) or pick(1)

        sent = []
        if not picked:
            self.send_prefix_tokens(hwnd, a_tokens, sent)
            if fill_token:
                self.tap_token(hwnd, fill_token, sent)
            return f"治疗：none | fill={fill_token} | sent={sent}"

        burst = self._normalize_single_key_token(self.get_runtime_snapshot().heal_burst_key)
        if picked_red and burst:
            if self.tap_token(hwnd, burst, sent):
                time.sleep(self.get_random_key_delay_sec())

        actions = []
        for r, c in picked:
            if r == 1:
                actions.append(("tap", self.col_to_number_key(c)))
            elif r == 2:
                actions.append(("combo", [VK_CONTROL], f"F{c + 1}"))
            elif r == 3:
                actions.append(("combo", [VK_SHIFT], f"F{c + 1}"))
            elif r == 4:
                actions.append(("combo", [VK_CONTROL], self.col_to_number_key(c)))

        random.shuffle(actions)

        for action in actions:
            self.send_prefix_tokens(hwnd, a_tokens, sent)
            if action[0] == "tap":
                if self.tap_token(hwnd, action[1], sent):
                    time.sleep(self.get_random_key_delay_sec())
            else:
                if self.tap_combo_token(hwnd, action[1], action[2], sent):
                    time.sleep(self.get_random_key_delay_sec())

        return f"治疗：picked={picked} | red_pick={len(picked_red)} | sent={sent}"

    def process_scroll_keys(self, hwnd: int, row: RowState):
        a_tokens = self.parse_key_tokens(row.a_text)
        if not a_tokens:
            return "滚键盘：未配置按键"

        sent = []
        self.send_prefix_tokens(hwnd, a_tokens, sent)
        return f"滚键盘：sent={sent}"

    def toggle_caps_output(self):
        if self.is_suspended():
            self.log("[Caps] 当前处于挂起状态，已忽略。")
            return

        self.output_on = not self.output_on
        if self.output_on:
            self.btn_caps.configure(bg="#00FF00")
            if not self.heal_on:
                self.heal_on = True
                self.btn_f4.configure(bg="#00FF00")
            self.log("[状态] Caps 输出：ON（并强制开启 F4 治疗）")
        else:
            self.btn_caps.configure(bg="#E5F1FB")
            if self.get_runtime_snapshot().caps_toggle_heal:
                self.heal_on = False
                self.btn_f4.configure(bg="#E5F1FB")
                self.log("[状态] Caps 输出：OFF（并同时关闭治疗）")
            else:
                self.log("[状态] Caps 输出：OFF（不改变 F4 治疗状态）")

        self.update_app_bg_follow_caps()
        self.ensure_worker_running()

    def toggle_f4_heal(self):
        if self.is_suspended():
            self.log("[F4] 当前处于挂起状态，已忽略。")
            return
        self.heal_on = not self.heal_on
        self.btn_f4.configure(bg="#00FF00" if self.heal_on else "#E5F1FB")
        self.log(f"[状态] F4 治疗：{'ON' if self.heal_on else 'OFF'}")
        self.ensure_worker_running()

    def on_role_changed(self, row_index: int):
        if not (0 <= row_index < len(self.row_widgets)):
            return
        role_code = normalize_role_value(self.row_widgets[row_index].role_var.get())
        a_default, b_default = DEFAULT_ROW_PRESETS[role_code]
        self.row_widgets[row_index].a_var.set(a_default)
        self.row_widgets[row_index].b_var.set(b_default)
        self._sync_row_state(row_index)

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
            self.btn_f12.configure(bg="#FFD966")
            self.ensure_worker_running()
            self.log("[状态] F12 挂起：ON（已停用 Caps/F4/F7/广播/循环，仅保留 F12）")
        else:
            self.output_on = bool(self._resume_state.get("output", False))
            self.heal_on = bool(self._resume_state.get("heal", False))
            self.f7_anti_afk_on = bool(self._resume_state.get("f7", False))
            self.btn_caps.configure(bg="#00FF00" if self.output_on else "#E5F1FB")
            self.btn_f4.configure(bg="#00FF00" if self.heal_on else "#E5F1FB")
            self.btn_f7.configure(bg="#00FF00" if self.f7_anti_afk_on else "#E5F1FB")
            self.btn_f12.configure(bg="#E5F1FB")
            self.log(
                f"[状态] F12 挂起：OFF（恢复 output={self.output_on} heal={self.heal_on} f7={self.f7_anti_afk_on}）"
            )
            self.ensure_worker_running()

        self.update_app_bg_follow_caps()

    def toggle_f7_anti_afk(self):
        if self.is_suspended():
            self.log("[F7] 当前处于挂起状态，已忽略。")
            return
        self.f7_anti_afk_on = not self.f7_anti_afk_on
        self.btn_f7.configure(bg="#00FF00" if self.f7_anti_afk_on else "#E5F1FB")
        self.f7_last_time.clear()
        self.log(f"[状态] F7 防暂离：{'ON' if self.f7_anti_afk_on else 'OFF'}")
        self.ensure_worker_running()

    def broadcast_tap_to_all(self, token: str):
        if self.is_suspended():
            self.log(f"[广播] 当前处于挂起状态，已忽略 {token}。")
            return
        vk = map_vk_token(token)
        if vk is None:
            self.log(f"[广播] 无法识别按键：{token}")
            return
        hwnds = self.get_wow_hwnds_snapshot()
        for hwnd in hwnds:
            post_tap(hwnd, vk)
        self.log(f"[广播] tap {token} -> {len(hwnds)} 个窗口")

    def on_key_transition(self, vk: int, is_down: bool):
        wow_hwnds = self.get_wow_hwnds_snapshot()
        if not wow_hwnds:
            return
        foreground = win32gui.GetForegroundWindow()
        targets = [hwnd for hwnd in wow_hwnds if hwnd != foreground]

        if vk == ord("B"):
            if is_down and _is_key_down(VK_SHIFT):
                self._b_suppressed = True
                return
            if (not is_down) and self._b_suppressed:
                self._b_suppressed = False
                return

        if vk == VK_0 and is_down and self.heal_on:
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
            for hwnd in targets:
                post_key(hwnd, vk, is_down=is_down)

            if vk == ord("B") and is_down:
                main_hwnd = wow_hwnds[0]
                followers = [hwnd for hwnd in wow_hwnds if hwnd != main_hwnd]
                for hwnd in followers:
                    post_tap(hwnd, VK_DOWN)
                self.log(f"[热键] B 按下：向 {len(followers)} 个从窗发送 Down。")

        if vk == VK_OEM_3 and (not is_down):
            if targets:
                seq = [VK_OEM_3, VK_HOME, VK_END, VK_END, VK_END]
                for one_vk in seq:
                    for hwnd in targets:
                        post_tap(hwnd, one_vk)
                    time.sleep(0.006)
                self.log(f"[宏] ` 触发：对 {len(targets)} 个非前台窗口发送 ` + Home + End x3。")

        if vk in (VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN):
            mode = self.get_runtime_snapshot().arrow_map_mode
            if vk == VK_LEFT:
                mapped = ord("S") if mode == 1 else ord("A")
            elif vk == VK_RIGHT:
                mapped = ord("F") if mode == 1 else ord("D")
            else:
                mapped = None

            for hwnd in targets:
                if mapped is None:
                    post_key(hwnd, vk, is_down=is_down)
                else:
                    post_key(hwnd, mapped, is_down=is_down)

    def on_save_config(self):
        if self.is_suspended():
            self.log("[配置] 当前处于挂起状态，仍可保存。")
        self.save_config()

    def on_load_config(self):
        self.load_config(auto=False)

    def save_config(self):
        try:
            path = get_config_path()
            settings = self.get_runtime_snapshot()
            rows = self.get_row_state_snapshot()
            hwnds = self.get_wow_hwnds_snapshot()
            profiles = self.get_profiles_snapshot()

            profile_list = []
            for index, hwnd in enumerate(hwnds):
                profile = profiles.get(hwnd)
                if profile is None:
                    profile_list.append(None)
                else:
                    profile.source_index = index
                    profile_list.append(profile_to_dict(profile))

            data = {
                "version": CONFIG_VERSION,
                "title_keyword": settings.title_keyword,
                "contains": settings.contains,
                "global_keys": settings.global_keys_text,
                "scan_interval_ms": settings.scan_interval_ms,
                "key_delay_min_ms": settings.key_delay_min_ms,
                "key_delay_max_ms": settings.key_delay_max_ms,
                "caps_toggle_heal": settings.caps_toggle_heal,
                "custom_arrow_map_mode": settings.arrow_map_mode,
                "custom_heal_burst_key": settings.heal_burst_key,
                "dual_layout_enabled": settings.dual_layout_enabled,
                "pump_rows": [
                    {"role": row.role_code, "a": row.a_text, "b": row.b_text}
                    for row in rows
                ],
                "wa_profiles": profile_list,
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }

            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            loaded_count = sum(1 for item in profile_list if item)
            self.log(f"[配置] 保存成功：{path} | WA profiles={loaded_count}")
        except Exception as exc:
            self.log(f"[配置] 保存失败：{exc}")

    def load_config(self, auto=False):
        path = get_config_path()
        try:
            if not os.path.exists(path):
                prefix = "自动" if auto else ""
                self.log(f"[配置] {prefix}读取：未找到配置文件：{path}")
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
            self.arrow_map_mode_var.set(int(data.get("custom_arrow_map_mode", self.arrow_map_mode_var.get() or 1)))
            self.heal_burst_key_var.set(str(data.get("custom_heal_burst_key", self.heal_burst_key_var.get() or "K")))
            self.dual_layout_enabled_var.set(bool(data.get("dual_layout_enabled", self.dual_layout_enabled_var.get())))

            pump_rows = data.get("pump_rows", [])
            for index in range(min(MAX_WINDOWS, len(pump_rows))):
                row_data = pump_rows[index] or {}
                role_code = normalize_role_value(row_data.get("role", self.row_states[index].role_code))
                self.row_widgets[index].role_var.set(get_role_label(role_code))
                self.row_widgets[index].a_var.set(str(row_data.get("a", self.row_states[index].a_text)))
                self.row_widgets[index].b_var.set(str(row_data.get("b", self.row_states[index].b_text)))
                self._sync_row_state(index)

            raw_profiles = data.get("wa_profiles")
            if raw_profiles is None:
                raw_profiles = data.get("wa_profiles_by_index", [])

            self.loaded_profiles = []
            for index, item in enumerate(raw_profiles or []):
                profile = profile_from_dict(item, source_index=index)
                if profile:
                    self.loaded_profiles.append(profile)

            prefix = "自动" if auto else ""
            self.log(
                f"[配置] {prefix}读取成功：{path} | saved_at={data.get('saved_at')} | loaded_profiles={len(self.loaded_profiles)}"
            )

            self.on_refresh_windows()
        except Exception as exc:
            prefix = "自动" if auto else ""
            self.log(f"[配置] {prefix}读取失败：{exc}")

    def apply_loaded_profiles(self):
        hwnds = self.get_wow_hwnds_snapshot()
        if not hwnds or not self.loaded_profiles:
            return

        unused_hwnds = set(hwnds)
        new_profiles = {}

        exact_matches = []
        for profile in self.loaded_profiles:
            scored = [(score_profile_match(profile, hwnd), hwnd) for hwnd in unused_hwnds]
            if not scored:
                continue
            scored.sort(key=lambda item: item[0])
            best_score, best_hwnd = scored[0]
            exact_matches.append((best_score, profile, best_hwnd))

        exact_matches.sort(key=lambda item: item[0])
        for score, profile, hwnd in exact_matches:
            if hwnd not in unused_hwnds:
                continue
            if score > 120 and profile.source_index >= 0 and profile.source_index < len(hwnds):
                fallback_hwnd = hwnds[profile.source_index]
                if fallback_hwnd in unused_hwnds:
                    hwnd = fallback_hwnd
            new_profiles[hwnd] = profile
            unused_hwnds.discard(hwnd)

        with self._lock:
            existing = {hwnd: profile for hwnd, profile in self.wa_profiles.items() if hwnd in hwnds}
            existing.update(new_profiles)
            self.wa_profiles = existing

        self.log(f"[配置] 已将 WA profiles 重新匹配到当前窗口：{len(new_profiles)}/{len(hwnds)}")
        self.loaded_profiles = []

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
