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
VK_F12 = 0x7B
VK_0 = 0x30

EXTENDED_KEYS = {
    VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN, VK_HOME, VK_END,
    0x21, 0x22,  # PGUP/PGDN
    0x2D, 0x2E,  # INS/DEL
    0xA3, 0xA5,  # RCTRL/RMENU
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
TOL = 15
COARSE_TOL = 45
MIN_BLOCK = 10
MIN_SEG_LEN = 8
KEY_QUANT = 4
SQUARE_TOL_RATIO = 0.25

# 目标 RGB -> BGR（mss 是 BGRA）
COLOR_MAP = {
    1: ("BLUE", (255, 0, 0)),       # RGB(0,0,255)
    2: ("GREEN", (0, 255, 122)),    # RGB(122,255,0)
    3: ("RED", (0, 0, 255)),        # RGB(255,0,0)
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
            return (C <= coarse_tol)
        if t == 255:
            return (C >= 255 - coarse_tol)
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


def fast_update_grid_from_fullscreen(full_bgra: np.ndarray, mon_left: int, mon_top: int,
                                    client_bbox_screen, x_centers, y_centers_desc):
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
        # 动态监测：全局按键集合会变化
        wow_hwnds = self.app.get_wow_hwnds_snapshot()
        fg = win32gui.GetForegroundWindow()
        wow_active = fg in wow_hwnds if wow_hwnds else False

        # F12 始终监听（挂起/恢复）
        watch = {VK_F12}

        # 非挂起才监听其余
        if not self.app.is_suspended():
            # Caps/F4/0/`/方向键 + 全局按键 + 客制化热键
            watch |= {VK_CAPITAL, VK_F4, VK_0, VK_OEM_3, VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN}
            watch |= self.app.get_global_vk_set_snapshot()
            watch |= self.app.get_custom_watch_vk_set_snapshot()

        # 只在“WoW前台”时处理广播与 Caps/F4/`/方向键/0（避免影响其他软件）
        # 但 F12 不受此限制
        for vk in list(watch):
            down = _is_key_down(vk)
            prev = self._prev.get(vk, False)
            if down == prev:
                continue
            self._prev[vk] = down

            if vk == VK_F12:
                # 用 keyup 切换，避免按住重复
                if (not down):
                    self.app.root.after(0, self.app.toggle_suspend_from_hotkey)
                continue

            # 其余：必须 WoW 前台且非挂起
            if not wow_active:
                continue
            if self.app.is_suspended():
                continue

            # 分发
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

        self.apply_global_font("微软雅黑", 16)

        # ttk 样式（背景跟随 Caps）
        self.style = ttk.Style()
        self.default_bg = self.root.cget("bg")
        self._apply_bg_to_ttk(self.default_bg)

        # 数据
        self._lock = threading.Lock()
        self.wow_hwnds = []
        self.wa_profiles = {}  # hwnd -> {feature_rect,x_centers,y_centers_desc}
        self.global_vk_set = set()

        # 配置加载暂存（按 index 存）
        self._loaded_wa_profiles_by_index = None

        # 运行控制
        self.scan_interval_ms_var = tk.StringVar(value="100")
        self.output_on = False
        self.heal_on = False
        self.suspend_on = False
        self._resume_state = {"output": False, "heal": False}

        self.worker_thread = None
        self.worker_stop = threading.Event()

        # -------------------
        # 客制化 #1：按住热键广播序列（默认关闭）
        # -------------------
        self.custom1_enabled = False
        self.custom1_hold_key_var = tk.StringVar(value="A")
        self.custom1_seq_var = tk.StringVar(value="xyzmnq")
        self.custom1_intra_ms_var = tk.StringVar(value="100")   # 组内间隔(ms)
        self.custom1_inter_ms_var = tk.StringVar(value="250")   # 组间间隔(ms)
        self.custom1_thread = None
        self.custom1_stop = threading.Event()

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
        frm = ttk.Frame(self.tab_init, padding=12)
        frm.pack(fill="both", expand=True)

        row_title = ttk.Frame(frm)
        row_title.pack(fill="x", pady=(0, 8))

        self.keyword_var = tk.StringVar(value="魔兽世界")
        self.contains_var = tk.BooleanVar(value=True)

        # 默认全局按键（加入 , B 0 SPACE T TAB）
        self.global_keys_var = tk.StringVar(value="Y H B J F9 F10 F11 0 SPACE , T TAB")

        ttk.Label(row_title, text="窗口标题：").pack(side="left")
        self.ent_title = ttk.Entry(row_title, textvariable=self.keyword_var, width=16)
        self.ent_title.pack(side="left", padx=(6, 8))
        ttk.Checkbutton(row_title, text="包含匹配", variable=self.contains_var).pack(side="left", padx=(0, 10))

        ttk.Label(row_title, text="全局按键：").pack(side="left")
        self.ent_global = ttk.Entry(row_title, textvariable=self.global_keys_var, width=30)
        self.ent_global.pack(side="left", padx=(6, 0), fill="x", expand=True)

        row_interval = ttk.Frame(frm)
        row_interval.pack(fill="x", pady=(0, 8))
        ttk.Label(row_interval, text="扫描间隔毫秒").pack(side="left")
        self.ent_interval = ttk.Entry(row_interval, textvariable=self.scan_interval_ms_var, width=16)
        self.ent_interval.pack(side="left", padx=(6, 0), fill="x", expand=True)

        row_btn = ttk.Frame(frm)
        row_btn.pack(fill="x", pady=(0, 10))
        ttk.Button(row_btn, text="刷新窗口列表", command=self.on_refresh_windows).pack(side="left")
        ttk.Button(row_btn, text="一键平铺WoW窗口", command=self.on_layout_clicked).pack(side="left", padx=(10, 0))
        ttk.Button(row_btn, text="识别WA色块坐标", command=self.on_scan_clicked).pack(side="left", padx=(10, 0))
        ttk.Button(row_btn, text="保存配置", command=self.on_save_config).pack(side="left", padx=(10, 0))
        ttk.Button(row_btn, text="读取配置", command=self.on_load_config).pack(side="left", padx=(10, 0))

        # 窗口排序区
        sort_box = ttk.Labelframe(frm, text="窗口序号调整（影响 1号主窗/2-6+从窗）", padding=8)
        sort_box.pack(fill="x", pady=(0, 10))
        row_sort = ttk.Frame(sort_box)
        row_sort.pack(fill="x")

        self.lb_windows = tk.Listbox(row_sort, height=5, font=("微软雅黑", 14))
        self.lb_windows.pack(side="left", fill="both", expand=True)

        sort_btns = ttk.Frame(row_sort)
        sort_btns.pack(side="left", padx=(10, 0), fill="y")
        ttk.Button(sort_btns, text="上移", command=self.on_move_up).pack(fill="x", pady=(0, 6))
        ttk.Button(sort_btns, text="下移", command=self.on_move_down).pack(fill="x", pady=(0, 6))
        ttk.Button(sort_btns, text="设为主窗(置顶)", command=self.on_set_main).pack(fill="x")

        ttk.Label(frm, text="输出日志：").pack(anchor="w", pady=(6, 0))
        text_frame = ttk.Frame(frm)
        text_frame.pack(fill="both", expand=True)

        self.text = tk.Text(text_frame, wrap="word", height=14, font=("微软雅黑", 16))
        self.text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(text_frame, orient="vertical", command=self.text.yview)
        scroll.pack(side="right", fill="y")
        self.text.configure(yscrollcommand=scroll.set)
        self.writer = TkTextWriter(self.text, self.root)

        # -------------------
        # 使劲抽 Tab UI
        # -------------------
        pump = ttk.Frame(self.tab_pump, padding=12)
        pump.pack(fill="both", expand=True)

        self.win_rows = []
        for i in range(1, 11):
            line = ttk.Frame(pump)
            line.pack(fill="x", pady=(0, 6))

            ttk.Label(line, text=f"{i}号窗:").pack(side="left")
            role_var = tk.StringVar(value="输出" if i in (1, 3) else "治疗")
            cb = ttk.Combobox(line, values=["输出", "治疗"], textvariable=role_var, width=6, state="readonly")
            cb.pack(side="left", padx=(6, 10))

            ttk.Label(line, text="滚键盘:").pack(side="left")
            a_var = tk.StringVar(value="LUKI" if i in (1, 3) else "LUI")
            ent_a = ttk.Entry(line, textvariable=a_var, width=10)
            ent_a.pack(side="left", padx=(6, 10))

            ttk.Label(line, text="填充键:").pack(side="left")
            b_var = tk.StringVar(value="1" if i in (1, 3) else "9")
            ent_b = ttk.Entry(line, textvariable=b_var, width=5)
            ent_b.pack(side="left", padx=(6, 10))

            c_var = tk.StringVar(value="")
            ent_c = ttk.Entry(line, textvariable=c_var)
            ent_c.pack(side="left", padx=(6, 0), fill="x", expand=True)

            self.win_rows.append({
                "frame": line,
                "role_var": role_var,
                "a_var": a_var,
                "b_var": b_var,
                "c_var": c_var,
                "cb": cb,
                "ent_a": ent_a,
                "ent_b": ent_b,
                "ent_c": ent_c,
            })

        # 底部大按钮（用 place 固定像素）
        self.bottom = tk.Frame(pump, height=110, bg=self.default_bg)
        self.bottom.pack(side="bottom", fill="x", pady=(12, 0))
        self.bottom.pack_propagate(False)

        self.btn_caps = tk.Button(self.bottom, text="Caps\n输出", font=("微软雅黑", 16), bg="#E5F1FB",
                                  command=self.toggle_caps_output)
        self.btn_f4 = tk.Button(self.bottom, text="F4\n治疗", font=("微软雅黑", 16), bg="#E5F1FB",
                                command=self.toggle_f4_heal)
        self.btn_f5 = tk.Button(self.bottom, text="F5\n一键分散", font=("微软雅黑", 16), bg="#E5F1FB",
                                command=lambda: self.broadcast_tap_to_all("F5"))
        self.btn_f6 = tk.Button(self.bottom, text="F6\n冠军试炼", font=("微软雅黑", 16), bg="#E5F1FB",
                                command=lambda: self.broadcast_tap_to_all("F6"))
        self.btn_f7 = tk.Button(self.bottom, text="F7\n防暂离", font=("微软雅黑", 16), bg="#E5F1FB",
                                command=lambda: self.broadcast_tap_to_all("F7"))
        self.btn_f12 = tk.Button(self.bottom, text="F12\n挂起", font=("微软雅黑", 16), bg="#E5F1FB",
                                 command=self.toggle_suspend)

        # 按像素摆放
        self._place_bottom_buttons()

        # 初始化：隐藏行
        self.update_visible_rows(0)

        # -------------------
        # 客制化 Tab UI（每项一个按钮开关，默认 OFF）
        # -------------------
        custom = ttk.Frame(self.tab_custom, padding=12)
        custom.pack(fill="both", expand=True)

        box1 = ttk.Labelframe(custom, text="客制化 #1：按住热键 → 向所有WoW窗口发送一组按键序列", padding=10)
        box1.pack(fill="x", pady=(0, 10))

        r1 = ttk.Frame(box1)
        r1.pack(fill="x", pady=(0, 8))
        ttk.Label(r1, text="热键(按住)：").pack(side="left")
        ttk.Entry(r1, textvariable=self.custom1_hold_key_var, width=8).pack(side="left", padx=(6, 18))
        ttk.Label(r1, text="序列：").pack(side="left")
        ttk.Entry(r1, textvariable=self.custom1_seq_var, width=22).pack(side="left", padx=(6, 0), fill="x", expand=True)

        r2 = ttk.Frame(box1)
        r2.pack(fill="x", pady=(0, 8))
        ttk.Label(r2, text="组内间隔(ms)：").pack(side="left")
        ttk.Entry(r2, textvariable=self.custom1_intra_ms_var, width=8).pack(side="left", padx=(6, 18))
        ttk.Label(r2, text="组间间隔(ms)：").pack(side="left")
        ttk.Entry(r2, textvariable=self.custom1_inter_ms_var, width=8).pack(side="left", padx=(6, 18))

        r3 = ttk.Frame(box1)
        r3.pack(fill="x")
        self.btn_custom1 = tk.Button(
            r3, text="启用：OFF", font=("微软雅黑", 16), bg="#E5F1FB",
            command=self.toggle_custom1_enabled
        )
        self.btn_custom1.pack(side="left")
        ttk.Label(r3, text="（默认关闭；启用后仅在 WoW 前台 & 非挂起时生效）").pack(side="left", padx=(10, 0))

        self._update_custom1_button()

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
    # 背景与 ttk 样式
    # -------------------
    def _apply_bg_to_ttk(self, bg: str):
        try:
            self.style.configure("TFrame", background=bg)
            self.style.configure("TLabelframe", background=bg)
            self.style.configure("TLabelframe.Label", background=bg)
            self.style.configure("TLabel", background=bg)
            self.style.configure("TNotebook", background=bg)
            self.style.configure("TNotebook.Tab", padding=(10, 6))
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
                "TkDefaultFont", "TkTextFont", "TkFixedFont", "TkMenuFont",
                "TkHeadingFont", "TkCaptionFont", "TkSmallCaptionFont",
                "TkIconFont", "TkTooltipFont"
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
    # 按像素摆放底部按钮
    # -------------------
    def _place_bottom_buttons(self):
        # 6 个按钮，160x90，左下角横向延伸
        w, h = 160, 90
        gap = 10
        y = 10
        x = 10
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
    # 客制化：通用 token->vk + watch 集合
    # -------------------
    def _token_to_vk(self, token: str):
        vk = map_vk_token(token)
        if vk is not None:
            return vk
        t = (token or "").strip()
        if len(t) == 1:
            u = t.upper()
            if ("A" <= u <= "Z") or ("0" <= u <= "9"):
                return ord(u)
        return None

    def get_custom1_hold_vk(self):
        if not self.custom1_enabled:
            return None
        return self._token_to_vk(self.custom1_hold_key_var.get())

    def get_custom_watch_vk_set_snapshot(self):
        vk = self.get_custom1_hold_vk()
        return {vk} if vk is not None else set()

    # -------------------
    # 客制化 #1：按钮开关 + 线程
    # -------------------
    def _update_custom1_button(self):
        try:
            if self.custom1_enabled:
                self.btn_custom1.configure(text="启用：ON", bg="#00FF00")
            else:
                self.btn_custom1.configure(text="启用：OFF", bg="#E5F1FB")
        except Exception:
            pass

    def toggle_custom1_enabled(self):
        self.custom1_enabled = not self.custom1_enabled
        if not self.custom1_enabled:
            self.stop_custom1_macro()
        self._update_custom1_button()
        self.log(f"[客制化#1] {'启用' if self.custom1_enabled else '停用'}")

    def start_custom1_macro(self):
        if not self.custom1_enabled:
            return
        if self.custom1_thread and self.custom1_thread.is_alive():
            return
        self.custom1_stop.clear()
        self.custom1_thread = threading.Thread(target=self._custom1_loop, daemon=True)
        self.custom1_thread.start()

    def stop_custom1_macro(self):
        self.custom1_stop.set()

    def _get_ms(self, var: tk.StringVar, default_ms: int, lo=0, hi=10000):
        try:
            v = int((var.get() or str(default_ms)).strip())
            v = max(lo, min(hi, v))
            return v
        except Exception:
            return default_ms

    def _custom1_loop(self):
        hold_vk = self.get_custom1_hold_vk()
        if hold_vk is None:
            return

        intra = self._get_ms(self.custom1_intra_ms_var, 100, lo=0, hi=5000) / 1000.0
        inter = self._get_ms(self.custom1_inter_ms_var, 250, lo=0, hi=5000) / 1000.0
        seq_tokens = self.parse_key_tokens(self.custom1_seq_var.get())

        if not seq_tokens:
            self.log("[客制化#1] 序列为空，已忽略。")
            return

        # 按住循环：松开 / 挂起 / 停用 / stop 任何一个满足都退出
        while (not self.custom1_stop.is_set()) and self.custom1_enabled and (not self.is_suspended()) and _is_key_down(hold_vk):
            hwnds = self.get_wow_hwnds_snapshot()
            if not hwnds:
                time.sleep(0.05)
                continue

            # 发送一组
            for t in seq_tokens:
                if self.custom1_stop.is_set() or (not self.custom1_enabled) or self.is_suspended() or (not _is_key_down(hold_vk)):
                    break
                vk = self._token_to_vk(t)
                if vk is None:
                    continue
                for h in hwnds:
                    post_tap(h, vk)
                if intra > 0:
                    time.sleep(intra)

            if self.custom1_stop.is_set() or (not self.custom1_enabled) or self.is_suspended() or (not _is_key_down(hold_vk)):
                break
            if inter > 0:
                time.sleep(inter)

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

        # 解析全局按键 -> vk set
        tokens = (self.global_keys_var.get() or "").strip().split()
        vk_set = set()
        for t in tokens:
            vk = map_vk_token(t)
            if vk is not None:
                vk_set.add(vk)

        with self._lock:
            self.global_vk_set = vk_set

        keys_dbg = []
        for t in tokens:
            if t.strip():
                keys_dbg.append(t.strip())
        self.log(f"[刷新] 找到 WoW 窗口数：{len(hwnds)} | 全局按键解析数：{len(vk_set)} | keys={keys_dbg}")

        # 若启动时加载过 profile，则按 index 应用到当前 hwnd
        if self._loaded_wa_profiles_by_index:
            self.apply_loaded_profiles_by_index()

    def refresh_listbox(self):
        self.lb_windows.delete(0, "end")
        hwnds = self.get_wow_hwnds_snapshot()
        for i, h in enumerate(hwnds, 1):
            title = win32gui.GetWindowText(h)
            self.lb_windows.insert("end", f"{i}. {title} (hwnd={h})")

    # -------------------
    # 窗口排序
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

    def on_set_main(self):
        sel = self.lb_windows.curselection()
        if not sel:
            return
        idx = sel[0]
        with self._lock:
            h = self.wow_hwnds.pop(idx)
            self.wow_hwnds.insert(0, h)
        self.refresh_listbox()
        self.lb_windows.selection_set(0)
        self.log("[排序] 已将选中窗口置为 1号主窗。")

    # -------------------
    # 行显隐/disable
    # -------------------
    def update_visible_rows(self, wow_count: int):
        for i, row in enumerate(self.win_rows, 1):
            visible = (i <= wow_count)
            if visible:
                row["cb"].configure(state="readonly")
                row["ent_a"].configure(state="normal")
                row["ent_b"].configure(state="normal")
                row["ent_c"].configure(state="normal")
                row["frame"].pack(fill="x", pady=(0, 6))
            else:
                row["cb"].configure(state="disabled")
                row["ent_a"].configure(state="disabled")
                row["ent_b"].configure(state="disabled")
                row["ent_c"].configure(state="disabled")
                row["frame"].pack_forget()

    # -------------------
    # GUI 放到“六号窗”位置（✅高度=1/3-63）
    # -------------------
    def place_self_as_window6(self):
        try:
            self.root.update_idletasks()
            screen_w, screen_h = get_screen_size()
            two_thirds_w = (screen_w * 2) // 3
            two_thirds_h = (screen_h * 2) // 3
            one_third_w = screen_w // 3
            one_third_h = screen_h // 3

            target_client_x = two_thirds_w
            target_client_y = two_thirds_h
            target_client_w = one_third_w
            target_client_h = max(200, one_third_h - 63)  # ✅

            hwnd_top = get_tk_toplevel_hwnd(self.root)

            set_window_pos_size(hwnd_top, 50, 50, 900, 700, activate=False)
            self.root.update_idletasks()

            left, top, right, bottom = get_border_insets(hwnd_top)
            outer_x = target_client_x - left
            outer_y = target_client_y - top
            outer_w = target_client_w + left + right
            outer_h = target_client_h + top + bottom

            _, _, cw, ch = calibrate_client_size_ceil(hwnd_top, outer_x, outer_y, outer_w, outer_h,
                                                      target_client_w, target_client_h, max_rounds=10)
            self.log(f"[GUI] 放置到六号窗区域完成 | 客户区={cw}x{ch}（目标 {target_client_w}x{target_client_h}）")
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

            screen_w, screen_h = get_screen_size()
            two_thirds_w = (screen_w * 2) // 3
            two_thirds_h = (screen_h * 2) // 3
            one_third_w = screen_w // 3
            one_third_h = screen_h // 3

            base_left, base_top, base_right, base_bottom = get_border_insets(hwnds[0])
            p(f"[平铺] 屏幕={screen_w}x{screen_h} | 基准边框 L{base_left} T{base_top} R{base_right} B{base_bottom}")
            p("[平铺] 校准：统一取大（>=目标）")

            def outer_size_for_client(cw, ch):
                return cw + base_left + base_right, ch + base_top + base_bottom

            def outer_xy_for_client_origin(cx, cy):
                return cx - base_left, cy - base_top

            main_client_w, main_client_h = two_thirds_w, two_thirds_h
            small_client_w, small_client_h = one_third_w, one_third_h

            main_outer_w0, main_outer_h0 = outer_size_for_client(main_client_w, main_client_h)
            small_outer_w0, small_outer_h0 = outer_size_for_client(small_client_w, small_client_h)

            pos = {
                1: (0, 0),
                2: (two_thirds_w, 0),
                3: (two_thirds_w, one_third_h),
                4: (0, two_thirds_h),
                5: (one_third_w, two_thirds_h),
                "6+": (two_thirds_w, two_thirds_h),
            }

            for idx, hwnd in enumerate(hwnds, start=1):
                if idx == 1:
                    cx, cy = pos[1]
                    x, y = outer_xy_for_client_origin(cx, cy)
                    ow, oh, cw, ch = calibrate_client_size_ceil(hwnd, x, y, main_outer_w0, main_outer_h0,
                                                                main_client_w, main_client_h, max_rounds=10)
                    p(f"→ 1号：外框({x},{y}) {ow}x{oh} | 客户区={cw}x{ch}")
                else:
                    cx, cy = pos[idx] if 2 <= idx <= 5 else pos["6+"]
                    x, y = outer_xy_for_client_origin(cx, cy)
                    ow, oh, cw, ch = calibrate_client_size_ceil(hwnd, x, y, small_outer_w0, small_outer_h0,
                                                                small_client_w, small_client_h, max_rounds=10)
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

                new_profiles[hwnd] = {
                    "feature_rect": feature_rect,
                    "x_centers": x_centers,
                    "y_centers_desc": y_centers_desc,
                }

            with self._lock:
                self.wa_profiles = new_profiles

            p(f"===== 结束：已记录 WA Profile 数={len(new_profiles)} =====\n")

        except Exception as e:
            p(f"[WA初始化] 异常：{e}\n")

    # -------------------
    # Worker：扫描 + 输出/治疗（挂起时停止）
    # -------------------
    def ensure_worker_running(self):
        need = (self.output_on or self.heal_on)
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

                if not profiles:
                    time.sleep(interval)
                    continue

                shot = sct.grab(mon)
                full = np.asarray(shot, dtype=np.uint8)

                for idx, hwnd in enumerate(hwnds, start=1):
                    if idx > 10:
                        break
                    prof = profiles.get(hwnd)
                    if not prof:
                        continue

                    role = self.win_rows[idx - 1]["role_var"].get()
                    a_text = self.win_rows[idx - 1]["a_var"].get()
                    b_text = self.win_rows[idx - 1]["b_var"].get()

                    bbox = get_client_rect_screen(hwnd)
                    grid = fast_update_grid_from_fullscreen(full, mon_left, mon_top, bbox,
                                                            prof["x_centers"], prof["y_centers_desc"])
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
            for t in a_tokens:
                vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(t)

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

        picked = pick(3) or pick(2) or pick(1)

        sent = []
        if not picked:
            # ✅ 无色块时也输出填充键（默认 9）
            for t in a_tokens:
                vk = map_vk_token(t) or (ord(t.upper()) if len(t) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(t)
            if fill_token:
                vk = map_vk_token(fill_token) or (ord(fill_token.upper()) if len(fill_token) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(fill_token)
            return f"治疗: none | fill={fill_token} | sent={sent}"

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

            if act[0] == "tap":
                key = act[1]
                vk = map_vk_token(key) or (ord(key.upper()) if len(key) == 1 else None)
                if vk is not None:
                    post_tap(hwnd, vk)
                    sent.append(key)
            else:
                mods, key = act[1], act[2]
                vk = map_vk_token(key) or (ord(key.upper()) if len(key) == 1 else None)
                if vk is not None:
                    post_combo_tap(hwnd, mods, vk)
                    sent.append(f"{'+'.join(['CTRL' if m==VK_CONTROL else 'SHIFT' for m in mods])}+{key}")

        return f"治疗: picked={picked} | sent={sent}"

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

    def toggle_suspend_from_hotkey(self):
        self.toggle_suspend(from_hotkey=True)

    def toggle_suspend(self, from_hotkey=False):
        # F12 始终生效
        self.suspend_on = not self.suspend_on
        if self.suspend_on:
            # 记录要恢复的状态
            self._resume_state["output"] = self.output_on
            self._resume_state["heal"] = self.heal_on

            # 停止所有循环
            self.output_on = False
            self.heal_on = False
            self.btn_caps.configure(bg="#E5F1FB")
            self.btn_f4.configure(bg="#E5F1FB")
            self.ensure_worker_running()

            # ✅ 停止客制化线程
            self.stop_custom1_macro()

            self.btn_f12.configure(bg="#FFD966")
            self.log("[状态] F12 挂起：ON（已停用 Caps/F4/广播/循环，仅保留 F12）")
        else:
            self.btn_f12.configure(bg="#E5F1FB")
            self.output_on = bool(self._resume_state.get("output", False))
            self.heal_on = bool(self._resume_state.get("heal", False))
            self.btn_caps.configure(bg="#00FF00" if self.output_on else "#E5F1FB")
            self.btn_f4.configure(bg="#00FF00" if self.heal_on else "#E5F1FB")
            self.log(f"[状态] F12 挂起：OFF（恢复 output={self.output_on} heal={self.heal_on}）")
            self.ensure_worker_running()

        # ✅ 背景跟随 Caps 按钮颜色（F12 变化时也同步）
        self.update_app_bg_follow_caps()

    # -------------------
    # 广播：点按钮发 F5/F6/F7（挂起时忽略）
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

        # 先处理 客制化#1：按住热键广播序列（启用才生效）
        hold_vk = self.get_custom1_hold_vk()
        if hold_vk is not None and vk == hold_vk:
            if is_down:
                self.start_custom1_macro()
            else:
                self.stop_custom1_macro()
            return

        # 非 active 窗口集合（避免 active 重复输入）
        targets = [h for h in wow_hwnds if h != fg]

        # 0：按下 -> 关闭治疗循环
        if vk == VK_0 and is_down:
            if self.heal_on:
                self.heal_on = False
                self.btn_f4.configure(bg="#E5F1FB")
                self.ensure_worker_running()
                self.log("[热键] 0 按下：已关闭 F4 治疗循环。")

        # Caps：keyup 切换
        if vk == VK_CAPITAL and (not is_down):
            self.toggle_caps_output()
            return

        # F4：keyup 切换
        if vk == VK_F4 and (not is_down):
            self.toggle_f4_heal()
            return

        # 全局按键：广播到非 active WoW
        if vk in self.get_global_vk_set_snapshot():
            for h in targets:
                post_key(h, vk, is_down=is_down)

            # 特殊：按下 B -> 除主窗外 tap 一次“向下方向键”
            if vk == ord("B") and is_down:
                main = wow_hwnds[0]
                t2 = [h for h in wow_hwnds if h != main]
                for h in t2:
                    post_tap(h, VK_DOWN)
                self.log(f"[热键] B 按下：除主窗外 {len(t2)} 窗口已 tap 一次 Down。")

        # `：keyup 触发宏（对除 active 外）
        if vk == VK_OEM_3 and (not is_down):
            if targets:
                seq = [VK_OEM_3, VK_HOME, VK_END, VK_END, VK_END]
                for one_vk in seq:
                    for h in targets:
                        post_tap(h, one_vk)
                    time.sleep(0.006)
                self.log(f"[宏] ` 触发：对 {len(targets)} 个非前台窗口发送 ` + Home + End×3。")

        # 方向键：左右映射 S/F；上下保持原键（对除 active 外）
        if vk in (VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN):
            if vk == VK_LEFT:
                mapped = ord("S")  # ✅
            elif vk == VK_RIGHT:
                mapped = ord("F")  # ✅
            else:
                mapped = vk

            for h in targets:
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

            # 保存 WA profiles（按 index）
            wa_list = []
            with self._lock:
                wa_profiles = dict(self.wa_profiles)

            for i, hwnd in enumerate(wow_hwnds, start=1):
                prof = wa_profiles.get(hwnd)
                if not prof:
                    wa_list.append(None)
                else:
                    wa_list.append({
                        "feature_rect": prof.get("feature_rect"),
                        "x_centers": prof.get("x_centers"),
                        "y_centers_desc": prof.get("y_centers_desc"),
                    })

            # 保存 使劲抽配置（1..10）
            pump_rows = []
            for i in range(10):
                pump_rows.append({
                    "role": self.win_rows[i]["role_var"].get(),
                    "a": self.win_rows[i]["a_var"].get(),
                    "b": self.win_rows[i]["b_var"].get(),
                })

            data = {
                "version": 2,
                "title_keyword": self.keyword_var.get(),
                "contains": bool(self.contains_var.get()),
                "global_keys": self.global_keys_var.get(),
                "scan_interval_ms": self.scan_interval_ms_var.get(),
                "pump_rows": pump_rows,
                "wa_profiles_by_index": wa_list,
                "custom": {
                    "custom1": {
                        "enabled": bool(self.custom1_enabled),
                        "hold_key": self.custom1_hold_key_var.get(),
                        "sequence": self.custom1_seq_var.get(),
                        "intra_ms": self.custom1_intra_ms_var.get(),
                        "inter_ms": self.custom1_inter_ms_var.get(),
                    }
                },
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }

            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            self.log(f"[配置] 保存成功：{path} | wa_profiles={sum(1 for x in wa_list if x)}")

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

            pump_rows = data.get("pump_rows", [])
            for i in range(min(10, len(pump_rows))):
                r = pump_rows[i] or {}
                if "role" in r:
                    self.win_rows[i]["role_var"].set(r["role"])
                if "a" in r:
                    self.win_rows[i]["a_var"].set(r["a"])
                if "b" in r:
                    self.win_rows[i]["b_var"].set(r["b"])

            # 客制化配置
            custom = data.get("custom", {}) or {}
            c1 = custom.get("custom1", {}) or {}
            if "enabled" in c1:
                self.custom1_enabled = bool(c1.get("enabled"))
            if "hold_key" in c1:
                self.custom1_hold_key_var.set(str(c1.get("hold_key")))
            if "sequence" in c1:
                self.custom1_seq_var.set(str(c1.get("sequence")))
            if "intra_ms" in c1:
                self.custom1_intra_ms_var.set(str(c1.get("intra_ms")))
            if "inter_ms" in c1:
                self.custom1_inter_ms_var.set(str(c1.get("inter_ms")))
            self._update_custom1_button()

            self._loaded_wa_profiles_by_index = data.get("wa_profiles_by_index", None)

            self.log(f"[配置] {'自动' if auto else ''}读取成功：{path} | saved_at={data.get('saved_at')}")
            if self._loaded_wa_profiles_by_index:
                self.log(f"[配置] 已加载 WA profiles_by_index 数={len(self._loaded_wa_profiles_by_index)}（将在刷新窗口后应用）")
            else:
                self.log("[配置] 未包含 WA profiles_by_index 或为空。")

            # 读取后立即刷新窗口列表（以便应用 profiles）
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
                # 只覆盖能应用的
                self.wa_profiles.update(new_profiles)

        self.log(f"[配置] WA profiles 已应用到当前窗口：{applied}/{len(wow_hwnds)}")
        # 应用一次后清掉（避免重复刷）
        self._loaded_wa_profiles_by_index = None

    # -------------------
    # 关闭
    # -------------------
    def on_close(self):
        try:
            self.worker_stop.set()
            self.stop_custom1_macro()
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
