#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FMCS OCR - 儀表影像辨識系統
支援 USB Webcam / IP Cam (HTTP/RTSP)，框選指針表與碼表辨識，排程記錄並匯出 CSV。
"""

import cv2
import numpy as np
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
import threading
import time
import csv
import os
import re
import json
import queue
from datetime import datetime
from PIL import Image, ImageTk, ImageDraw, ImageFont
import pytesseract


# ---------------------------------------------------------------------------
# Unicode text overlay helper (cv2.putText 不支援中文，改用 PIL)
# ---------------------------------------------------------------------------

def _put_text_unicode(img_bgr, text, org, font_size=14, color_bgr=(0, 255, 0)):
    """Draw Unicode/CJK text onto a BGR numpy array in-place via PIL."""
    img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(img_rgb)
    draw = ImageDraw.Draw(pil_img)
    color_rgb = (color_bgr[2], color_bgr[1], color_bgr[0])
    font = None
    for candidate in ('msyh.ttc', 'msjh.ttc', 'simhei.ttf', 'simsun.ttc'):
        try:
            font = ImageFont.truetype(candidate, font_size)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()
    draw.text(org, text, font=font, fill=color_rgb)
    img_bgr[:] = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------------------
# Camera
# ---------------------------------------------------------------------------

class CameraSource:
    def __init__(self):
        self.cap = None
        self.source_type = None

    def open_usb(self, index=0):
        self._release()
        self.cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        self.source_type = 'usb'
        return self.cap.isOpened()

    def open_http(self, url, username=None, password=None):
        self._release()
        url = self._embed_credentials(url, username, password)
        self.cap = cv2.VideoCapture(url)
        self.source_type = 'http'
        return self.cap.isOpened()

    def open_rtsp(self, url, username=None, password=None):
        self._release()
        url = self._embed_credentials(url, username, password)
        self.cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        self.source_type = 'rtsp'
        return self.cap.isOpened()

    def _embed_credentials(self, url, username, password):
        if username and password and '://' in url:
            protocol, rest = url.split('://', 1)
            url = f"{protocol}://{username}:{password}@{rest}"
        return url

    def read(self):
        if self.cap and self.cap.isOpened():
            return self.cap.read()
        return False, None

    def _release(self):
        if self.cap:
            self.cap.release()
            self.cap = None

    def release(self):
        self._release()


# ---------------------------------------------------------------------------
# ROI management
# ---------------------------------------------------------------------------

class ROISelector:
    def __init__(self):
        self.rois = []  # list of (x, y, w, h, gauge_type, name)

    def add(self, x, y, w, h, gauge_type, name=''):
        self.rois.append((x, y, w, h, gauge_type, name))

    def remove(self, index):
        if 0 <= index < len(self.rois):
            self.rois.pop(index)

    def clear(self):
        self.rois = []

    def draw(self, frame):
        for i, (x, y, w, h, gtype, name) in enumerate(self.rois):
            color = (0, 200, 0) if gtype == 'pointer' else (0, 100, 255)
            cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
            display_name = name if name else f"ROI{i + 1}"
            label = f"{display_name}:{'指針' if gtype == 'pointer' else '碼表'}"
            _put_text_unicode(frame, label, (x, max(y - 18, 0)), color_bgr=color)
        return frame


# ---------------------------------------------------------------------------
# Pointer gauge reader
# ---------------------------------------------------------------------------

class PointerGaugeReader:
    def __init__(self):
        self.min_value = 0.0
        self.max_value = 100.0
        self.min_angle = -135.0   # degrees from 12 o'clock, clockwise positive
        self.max_angle = 135.0

    def calibrate(self, min_val, max_val, min_angle, max_angle):
        self.min_value = min_val
        self.max_value = max_val
        self.min_angle = min_angle
        self.max_angle = max_angle

    def read(self, roi_bgr):
        """Return (value, angle_deg) or (None, None) on failure."""
        try:
            gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
            h, w = gray.shape
            cx, cy = w // 2, h // 2

            blurred = cv2.GaussianBlur(gray, (9, 9), 2)
            circles = cv2.HoughCircles(
                blurred, cv2.HOUGH_GRADIENT, dp=1,
                minDist=min(w, h) // 2,
                param1=60, param2=25,
                minRadius=min(w, h) // 5,
                maxRadius=min(w, h) // 2
            )
            if circles is not None:
                c = circles[0][0]
                cx, cy = int(c[0]), int(c[1])

            edges = cv2.Canny(gray, 50, 150)
            mask = np.zeros_like(edges)
            cv2.circle(mask, (cx, cy), int(min(w, h) * 0.45), 255, -1)
            masked = cv2.bitwise_and(edges, mask)

            lines = cv2.HoughLinesP(
                masked, 1, np.pi / 180, threshold=15,
                minLineLength=min(w, h) // 6, maxLineGap=8
            )
            if lines is None:
                return None, None

            # Pick the line whose midpoint is nearest the circle centre
            best, best_dist = None, float('inf')
            for line in lines:
                x1, y1, x2, y2 = line[0]
                mx, my = (x1 + x2) / 2, (y1 + y2) / 2
                d = np.hypot(mx - cx, my - cy)
                if d < best_dist:
                    best_dist = d
                    best = (x1, y1, x2, y2)

            if best is None:
                return None, None

            x1, y1, x2, y2 = best
            # Tip is the endpoint farther from centre
            if np.hypot(x1 - cx, y1 - cy) > np.hypot(x2 - cx, y2 - cy):
                tip_x, tip_y = x1, y1
            else:
                tip_x, tip_y = x2, y2

            # Angle from 12 o'clock, clockwise = positive
            dx, dy = tip_x - cx, -(tip_y - cy)
            angle = np.degrees(np.arctan2(dx, dy))

            span = self.max_angle - self.min_angle
            if span == 0:
                return None, round(angle, 1)

            value = self.min_value + (angle - self.min_angle) / span * (self.max_value - self.min_value)
            value = max(self.min_value, min(self.max_value, value))
            return round(value, 2), round(angle, 1)

        except Exception:
            return None, None


# ---------------------------------------------------------------------------
# Digital gauge reader (OCR)
# ---------------------------------------------------------------------------

class DigitalGaugeReader:
    _CONFIG = '--oem 3 --psm 7 -c tessedit_char_whitelist=0123456789.-'

    def read(self, roi_bgr):
        """Return digit string or None."""
        try:
            gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            enhanced = clahe.apply(gray)
            _, binary = cv2.threshold(enhanced, 0, 255,
                                      cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            # Scale up small ROIs to improve OCR accuracy
            bh, bw = binary.shape
            if bw < 100 or bh < 40:
                scale = max(100 / bw, 40 / bh)
                binary = cv2.resize(binary, None, fx=scale, fy=scale,
                                    interpolation=cv2.INTER_CUBIC)
            pil = Image.fromarray(binary)
            text = pytesseract.image_to_string(pil, config=self._CONFIG).strip()
            nums = re.findall(r'-?\d+\.?\d*', text)
            return nums[0] if nums else None
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

class Scheduler:
    def __init__(self, callback):
        self.callback = callback
        self.interval = 60
        self.running = False
        self._thread = None
        self._next_at = None

    def start(self, interval_sec):
        if self.running:
            return
        self.interval = interval_sec
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False

    def remaining(self):
        if self._next_at and self.running:
            return max(0.0, self._next_at - time.monotonic())
        return None

    def _loop(self):
        while self.running:
            self._next_at = time.monotonic() + self.interval
            time.sleep(self.interval)
            if self.running:
                self.callback()


# ---------------------------------------------------------------------------
# CSV exporter
# ---------------------------------------------------------------------------

class CSVExporter:
    _FIELDS = ['timestamp', 'roi', 'name', 'gauge_type', 'value', 'angle']

    def __init__(self, filepath=None):
        self.filepath = filepath or self._default_path()
        self._ensure_header()

    @staticmethod
    def _default_path():
        log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ocr_log')
        os.makedirs(log_dir, exist_ok=True)
        return os.path.join(log_dir, f"fmcs_ocr_{datetime.now().strftime('%Y%m%d')}.csv")

    def _ensure_header(self):
        if not os.path.exists(self.filepath):
            with open(self.filepath, 'w', newline='', encoding='utf-8-sig') as f:
                csv.DictWriter(f, self._FIELDS).writeheader()

    def write_row(self, roi_idx, name, gauge_type, value, angle=None):
        row = {
            'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'roi': roi_idx,
            'name': name,
            'gauge_type': gauge_type,
            'value': value if value is not None else '',
            'angle': angle if angle is not None else '',
        }
        with open(self.filepath, 'a', newline='', encoding='utf-8-sig') as f:
            csv.DictWriter(f, self._FIELDS).writerow(row)

    def set_path(self, filepath):
        self.filepath = filepath
        self._ensure_header()


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------

class CameraDialog:
    def __init__(self, parent):
        self.result = None
        dlg = tk.Toplevel(parent)
        dlg.title("選擇影像來源")
        dlg.resizable(False, False)
        dlg.grab_set()
        self._dlg = dlg

        pad = ttk.Frame(dlg, padding=12)
        pad.pack(fill=tk.BOTH, expand=True)

        self._src = tk.StringVar(value='usb')
        for text, val in [('USB Webcam', 'usb'),
                           ('IP Cam — HTTP 串流', 'http'),
                           ('IP Cam — RTSP 串流', 'rtsp')]:
            ttk.Radiobutton(pad, text=text, variable=self._src, value=val,
                            command=self._refresh).pack(anchor=tk.W)

        self._fields = ttk.Frame(pad)
        self._fields.pack(fill=tk.X, pady=8)

        # USB widgets
        self._usb_frame = ttk.Frame(self._fields)
        ttk.Label(self._usb_frame, text="設備索引:").pack(side=tk.LEFT)
        self._usb_idx = tk.StringVar(value='0')
        ttk.Entry(self._usb_frame, textvariable=self._usb_idx, width=4).pack(side=tk.LEFT)

        # IP cam widgets
        self._ip_frame = ttk.Frame(self._fields)
        ttk.Label(self._ip_frame, text="URL:").pack(anchor=tk.W)
        self._url = tk.StringVar(value='http://192.168.1.100/video')
        ttk.Entry(self._ip_frame, textvariable=self._url, width=40).pack(fill=tk.X)
        cred = ttk.Frame(self._ip_frame)
        cred.pack(fill=tk.X, pady=4)
        ttk.Label(cred, text="帳號:").grid(row=0, column=0, sticky=tk.W)
        self._user = tk.StringVar()
        ttk.Entry(cred, textvariable=self._user, width=18).grid(row=0, column=1, padx=4)
        ttk.Label(cred, text="密碼:").grid(row=1, column=0, sticky=tk.W)
        self._pw = tk.StringVar()
        ttk.Entry(cred, textvariable=self._pw, width=18, show='*').grid(row=1, column=1, padx=4)

        bf = ttk.Frame(pad)
        bf.pack()
        ttk.Button(bf, text="連線", command=self._ok).pack(side=tk.LEFT, padx=4)
        ttk.Button(bf, text="取消", command=dlg.destroy).pack(side=tk.LEFT)

        self._refresh()
        parent.wait_window(dlg)

    def _refresh(self):
        for w in self._fields.winfo_children():
            w.pack_forget()
        src = self._src.get()
        if src == 'usb':
            self._usb_frame.pack(fill=tk.X)
        else:
            default = 'http://192.168.1.100/video' if src == 'http' else 'rtsp://192.168.1.100/stream'
            self._url.set(default)
            self._ip_frame.pack(fill=tk.X)

    def _ok(self):
        self.result = {
            'type': self._src.get(),
            'usb_index': self._usb_idx.get(),
            'url': self._url.get(),
            'username': self._user.get() or None,
            'password': self._pw.get() or None,
        }
        self._dlg.destroy()


class CalibrationDialog:
    def __init__(self, parent, reader: PointerGaugeReader):
        dlg = tk.Toplevel(parent)
        dlg.title("指針表校準")
        dlg.resizable(False, False)
        dlg.grab_set()

        pad = ttk.Frame(dlg, padding=12)
        pad.pack(fill=tk.BOTH, expand=True)

        fields = [
            ("最小值:", 'min_v', reader.min_value),
            ("最大值:", 'max_v', reader.max_value),
            ("最小角度 (°):", 'min_a', reader.min_angle),
            ("最大角度 (°):", 'max_a', reader.max_angle),
        ]
        self._vars = {}
        for label, key, default in fields:
            row = ttk.Frame(pad)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(row, text=label, width=14, anchor=tk.E).pack(side=tk.LEFT)
            v = tk.StringVar(value=str(default))
            self._vars[key] = v
            ttk.Entry(row, textvariable=v, width=12).pack(side=tk.LEFT)

        ttk.Label(pad,
                  text="角度基準: 0°=12點鐘方向，順時針為正\n"
                       "例: 最小刻度在 7點鐘 → -135°，最大在 5點鐘 → 135°",
                  foreground='gray', wraplength=280).pack(pady=4)

        bf = ttk.Frame(pad)
        bf.pack()
        ttk.Button(bf, text="套用", command=lambda: self._apply(reader, dlg)).pack(side=tk.LEFT, padx=4)
        ttk.Button(bf, text="關閉", command=dlg.destroy).pack(side=tk.LEFT)

    def _apply(self, reader, dlg):
        try:
            reader.calibrate(
                float(self._vars['min_v'].get()),
                float(self._vars['max_v'].get()),
                float(self._vars['min_a'].get()),
                float(self._vars['max_a'].get()),
            )
            dlg.destroy()
        except ValueError:
            messagebox.showerror("錯誤", "請輸入有效數字", parent=dlg)


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------

class FMCSApp:
    def __init__(self, root):
        self.root = root
        root.title("FMCS OCR — 儀表影像辨識系統")
        root.geometry("1200x750")

        self._camera = CameraSource()
        self._rois = ROISelector()
        self._ptr_reader = PointerGaugeReader()
        self._dig_reader = DigitalGaugeReader()
        self._exporter = CSVExporter()
        self._scheduler = Scheduler(self._on_scheduled)

        self._frame_q: queue.Queue = queue.Queue(maxsize=2)
        self._current_frame = None
        self._streaming = False
        self._selecting_roi = False

        # ROI rubber-band state (canvas coordinates)
        self._rb_start = None
        self._rb_id = None
        # ROI drag-move state
        self._drag_roi_idx = None
        self._drag_start = None
        self._drag_origin = None
        # Display transform
        self._scale = 1.0
        self._off_x = 0
        self._off_y = 0

        self._build_ui()
        self._load_config()
        self._tick()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        menu = tk.Menu(self.root)
        self.root.config(menu=menu)
        fm = tk.Menu(menu, tearoff=0)
        menu.add_cascade(label="檔案", menu=fm)
        fm.add_command(label="設定 CSV 儲存路徑…", command=self._pick_csv_path)
        fm.add_separator()
        fm.add_command(label="離開", command=self._on_close)

        main = ttk.Frame(self.root)
        main.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        # ---- video canvas ----
        lf_video = ttk.LabelFrame(main, text="影像顯示")
        lf_video.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._canvas = tk.Canvas(lf_video, bg='#1a1a1a')
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self._canvas.bind('<ButtonPress-1>', self._rb_press)
        self._canvas.bind('<B1-Motion>', self._rb_drag)
        self._canvas.bind('<ButtonRelease-1>', self._rb_release)

        # ---- right panel ----
        rp = ttk.Frame(main, width=320)
        rp.pack(side=tk.RIGHT, fill=tk.Y, padx=(6, 0))
        rp.pack_propagate(False)

        # Camera
        lf_cam = ttk.LabelFrame(rp, text="影像來源")
        lf_cam.pack(fill=tk.X, pady=3)
        row = ttk.Frame(lf_cam)
        row.pack(fill=tk.X, padx=6, pady=4)
        ttk.Button(row, text="選擇來源…", command=self._select_camera).pack(side=tk.LEFT)
        self._stream_btn = ttk.Button(row, text="開始串流", command=self._toggle_stream)
        self._stream_btn.pack(side=tk.LEFT, padx=4)
        self._cam_lbl = ttk.Label(lf_cam, text="未連線", foreground='#cc0000')
        self._cam_lbl.pack(padx=6, pady=(0, 4))

        # ROI
        lf_roi = ttk.LabelFrame(rp, text="辨識區域 (ROI)")
        lf_roi.pack(fill=tk.X, pady=3)
        type_row = ttk.Frame(lf_roi)
        type_row.pack(fill=tk.X, padx=6, pady=2)
        self._roi_type = tk.StringVar(value='pointer')
        ttk.Radiobutton(type_row, text="指針表", variable=self._roi_type, value='pointer').pack(side=tk.LEFT)
        ttk.Radiobutton(type_row, text="碼表 (數字)", variable=self._roi_type, value='digital').pack(side=tk.LEFT)
        btn_row = ttk.Frame(lf_roi)
        btn_row.pack(fill=tk.X, padx=6, pady=2)
        self._roi_btn = ttk.Button(btn_row, text="框選區域", command=self._toggle_roi_select)
        self._roi_btn.pack(side=tk.LEFT)
        ttk.Button(btn_row, text="重新命名", command=self._rename_roi).pack(side=tk.LEFT, padx=4)
        btn_row2 = ttk.Frame(lf_roi)
        btn_row2.pack(fill=tk.X, padx=6, pady=2)
        ttk.Button(btn_row2, text="刪除選取", command=self._delete_roi).pack(side=tk.LEFT)
        ttk.Button(btn_row2, text="清除全部", command=self._clear_rois).pack(side=tk.LEFT, padx=4)
        ttk.Button(lf_roi, text="指針表校準…", command=self._calibrate).pack(padx=6, pady=2, anchor=tk.W)
        self._roi_lb = tk.Listbox(lf_roi, height=5, selectmode=tk.SINGLE)
        self._roi_lb.pack(fill=tk.X, padx=6, pady=(0, 4))

        # Results
        lf_res = ttk.LabelFrame(rp, text="辨識結果")
        lf_res.pack(fill=tk.BOTH, expand=True, pady=3)
        self._result_txt = tk.Text(lf_res, height=7, state=tk.DISABLED,
                                   font=('Consolas', 9))
        self._result_txt.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        ttk.Button(lf_res, text="立即擷取並記錄", command=self._manual_capture).pack(pady=(0, 4))

        # Scheduler
        lf_sched = ttk.LabelFrame(rp, text="排程記錄")
        lf_sched.pack(fill=tk.X, pady=3)
        sr = ttk.Frame(lf_sched)
        sr.pack(fill=tk.X, padx=6, pady=4)
        ttk.Label(sr, text="間隔 (秒):").pack(side=tk.LEFT)
        self._interval_var = tk.StringVar(value='60')
        ttk.Entry(sr, textvariable=self._interval_var, width=7).pack(side=tk.LEFT, padx=4)
        self._sched_btn = ttk.Button(sr, text="開始排程", command=self._toggle_scheduler)
        self._sched_btn.pack(side=tk.LEFT)
        self._sched_lbl = ttk.Label(lf_sched, text="排程：停止", foreground='gray')
        self._sched_lbl.pack(padx=6, pady=(0, 4))

        # CSV path
        lf_csv = ttk.LabelFrame(rp, text="CSV 輸出")
        lf_csv.pack(fill=tk.X, pady=3)
        self._csv_lbl = ttk.Label(lf_csv, text=self._exporter.filepath,
                                  wraplength=300, foreground='#555')
        self._csv_lbl.pack(padx=6, pady=4)

    # ------------------------------------------------------------------
    # Camera
    # ------------------------------------------------------------------

    def _select_camera(self):
        d = CameraDialog(self.root)
        if not d.result:
            return
        cfg = d.result
        ok = False
        if cfg['type'] == 'usb':
            ok = self._camera.open_usb(int(cfg['usb_index']))
        elif cfg['type'] == 'http':
            ok = self._camera.open_http(cfg['url'], cfg['username'], cfg['password'])
        elif cfg['type'] == 'rtsp':
            ok = self._camera.open_rtsp(cfg['url'], cfg['username'], cfg['password'])

        if ok:
            self._cam_lbl.config(text=f"已連線: {cfg['type'].upper()}", foreground='#007700')
        else:
            self._cam_lbl.config(text="連線失敗", foreground='#cc0000')
            messagebox.showerror("錯誤", "無法連線至影像來源，請確認設定是否正確。")

    def _toggle_stream(self):
        if not self._streaming:
            self._streaming = True
            self._stream_btn.config(text="停止串流")
            threading.Thread(target=self._capture_loop, daemon=True).start()
        else:
            self._streaming = False
            self._stream_btn.config(text="開始串流")
            self._camera.release()
            self._cam_lbl.config(text="未連線", foreground='#cc0000')
            self._current_frame = None
            self._canvas.delete('all')

    def _capture_loop(self):
        while self._streaming:
            ok, frame = self._camera.read()
            if ok and frame is not None:
                self._current_frame = frame.copy()
                display = self._rois.draw(frame.copy())
                if not self._frame_q.full():
                    self._frame_q.put(display)
            time.sleep(0.033)

    # ------------------------------------------------------------------
    # Display tick
    # ------------------------------------------------------------------

    def _tick(self):
        try:
            if not self._frame_q.empty():
                frame = self._frame_q.get_nowait()
                cw = self._canvas.winfo_width()
                ch = self._canvas.winfo_height()
                if cw > 1 and ch > 1:
                    fh, fw = frame.shape[:2]
                    scale = min(cw / fw, ch / fh)
                    nw, nh = int(fw * scale), int(fh * scale)
                    resized = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
                    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
                    photo = ImageTk.PhotoImage(Image.fromarray(rgb))
                    ox = (cw - nw) // 2
                    oy = (ch - nh) // 2
                    self._canvas.delete('frame')
                    self._canvas.create_image(ox, oy, anchor=tk.NW, image=photo, tags='frame')
                    self._canvas._photo = photo
                    self._scale, self._off_x, self._off_y = scale, ox, oy

            # Update scheduler countdown label
            if self._scheduler.running:
                rem = self._scheduler.remaining()
                if rem is not None:
                    self._sched_lbl.config(
                        text=f"排程：運行中，下次記錄於 {int(rem)} 秒後",
                        foreground='#007700')
        except Exception:
            pass
        self.root.after(33, self._tick)

    # ------------------------------------------------------------------
    # ROI rubber-band selection
    # ------------------------------------------------------------------

    def _toggle_roi_select(self):
        self._selecting_roi = not self._selecting_roi
        if self._selecting_roi:
            self._roi_btn.config(text="取消框選")
            self._canvas.config(cursor='crosshair')
        else:
            self._roi_btn.config(text="框選區域")
            self._canvas.config(cursor='')

    def _rb_press(self, event):
        if self._selecting_roi:
            self._rb_start = (event.x, event.y)
        else:
            # Hit-test existing ROIs to start drag-move
            fx, fy = self._c2f(event.x, event.y)
            for i, (x, y, w, h, *_) in enumerate(self._rois.rois):
                if x <= fx <= x + w and y <= fy <= y + h:
                    self._drag_roi_idx = i
                    self._drag_start = (event.x, event.y)
                    self._drag_origin = (x, y)
                    self._canvas.config(cursor='fleur')
                    break

    def _rb_drag(self, event):
        if self._selecting_roi and self._rb_start:
            if self._rb_id:
                self._canvas.delete(self._rb_id)
            x0, y0 = self._rb_start
            self._rb_id = self._canvas.create_rectangle(
                x0, y0, event.x, event.y,
                outline='yellow', width=2, tags='rb')
        elif self._drag_roi_idx is not None:
            fdx = int((event.x - self._drag_start[0]) / self._scale)
            fdy = int((event.y - self._drag_start[1]) / self._scale)
            ox, oy = self._drag_origin
            _, _, w, h, gtype, name = self._rois.rois[self._drag_roi_idx]
            self._rois.rois[self._drag_roi_idx] = (max(0, ox + fdx), max(0, oy + fdy), w, h, gtype, name)

    def _rb_release(self, event):
        if self._drag_roi_idx is not None:
            self._drag_roi_idx = None
            self._drag_start = None
            self._drag_origin = None
            self._canvas.config(cursor='')
            self._refresh_roi_list()
            self._save_config()
            return
        if not (self._selecting_roi and self._rb_start):
            return
        x0, y0 = self._rb_start
        x1, y1 = event.x, event.y
        if self._rb_id:
            self._canvas.delete(self._rb_id)
            self._rb_id = None
        self._rb_start = None

        # Convert canvas → frame coordinates
        fx0, fy0 = self._c2f(min(x0, x1), min(y0, y1))
        fx1, fy1 = self._c2f(max(x0, x1), max(y0, y1))
        fw, fh = fx1 - fx0, fy1 - fy0
        if fw > 10 and fh > 10:
            auto_name = f"ROI{len(self._rois.rois) + 1}"
            self._rois.add(fx0, fy0, fw, fh, self._roi_type.get(), auto_name)
            self._refresh_roi_list()
            self._save_config()

        self._toggle_roi_select()

    def _c2f(self, cx, cy):
        fx = int((cx - self._off_x) / self._scale)
        fy = int((cy - self._off_y) / self._scale)
        return fx, fy

    def _rename_roi(self):
        sel = self._roi_lb.curselection()
        if not sel:
            messagebox.showinfo("提示", "請先在清單中選取要重新命名的區域")
            return
        idx = sel[0]
        x, y, w, h, gtype, current_name = self._rois.rois[idx]
        new_name = simpledialog.askstring("重新命名", "請輸入新名稱:",
                                          initialvalue=current_name, parent=self.root)
        if new_name is None:
            return
        self._rois.rois[idx] = (x, y, w, h, gtype, new_name.strip() or current_name)
        self._refresh_roi_list()
        self._save_config()

    def _delete_roi(self):
        sel = self._roi_lb.curselection()
        if sel:
            self._rois.remove(sel[0])
            self._refresh_roi_list()
            self._save_config()

    def _clear_rois(self):
        self._rois.clear()
        self._roi_lb.delete(0, tk.END)
        self._save_config()

    def _refresh_roi_list(self):
        self._roi_lb.delete(0, tk.END)
        for i, (x, y, w, h, gtype, name) in enumerate(self._rois.rois):
            label = '指針' if gtype == 'pointer' else '碼表'
            display = name if name else f"ROI{i + 1}"
            self._roi_lb.insert(tk.END, f"{display}: {label}  ({x},{y})  {w}×{h}")

    def _calibrate(self):
        CalibrationDialog(self.root, self._ptr_reader)

    # ------------------------------------------------------------------
    # Recognition
    # ------------------------------------------------------------------

    def _read_rois(self):
        if self._current_frame is None:
            return {}
        results = {}
        for i, (x, y, w, h, gtype, name) in enumerate(self._rois.rois):
            x, y = max(0, x), max(0, y)
            crop = self._current_frame[y:y + h, x:x + w]
            if crop.size == 0:
                continue
            if gtype == 'pointer':
                value, angle = self._ptr_reader.read(crop)
                results[i] = {'type': 'pointer', 'value': value, 'angle': angle, 'name': name}
            else:
                value = self._dig_reader.read(crop)
                results[i] = {'type': 'digital', 'value': value, 'angle': None, 'name': name}
        return results

    def _show_results(self, results):
        self._result_txt.config(state=tk.NORMAL)
        self._result_txt.delete('1.0', tk.END)
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        self._result_txt.insert(tk.END, f"[{ts}]\n")
        if not results:
            self._result_txt.insert(tk.END, "（無 ROI 區域）\n")
        for i, data in results.items():
            tag = data['name'] if data['name'] else f"ROI{i + 1}"
            if data['type'] == 'pointer':
                v = data['value']
                a = data['angle']
                line = (f"{tag} [指針]: {v if v is not None else '—'}"
                        + (f"  (角度 {a}°)" if a is not None else "") + "\n")
            else:
                v = data['value']
                line = f"{tag} [碼表]: {v if v else '—'}\n"
            self._result_txt.insert(tk.END, line)
        self._result_txt.config(state=tk.DISABLED)

    def _manual_capture(self):
        results = self._read_rois()
        self._show_results(results)
        for i, data in results.items():
            self._exporter.write_row(i + 1, data['name'], data['type'], data['value'], data.get('angle'))

    def _on_scheduled(self):
        results = self._read_rois()
        self.root.after(0, self._show_results, results)
        for i, data in results.items():
            self._exporter.write_row(i + 1, data['name'], data['type'], data['value'], data.get('angle'))

    # ------------------------------------------------------------------
    # Scheduler
    # ------------------------------------------------------------------

    def _toggle_scheduler(self):
        if not self._scheduler.running:
            try:
                interval = int(self._interval_var.get())
                assert interval >= 1
            except (ValueError, AssertionError):
                messagebox.showerror("錯誤", "請輸入有效的間隔秒數（≥1）")
                return
            self._scheduler.start(interval)
            self._sched_btn.config(text="停止排程")
        else:
            self._scheduler.stop()
            self._sched_btn.config(text="開始排程")
            self._sched_lbl.config(text="排程：停止", foreground='gray')

    # ------------------------------------------------------------------
    # CSV path
    # ------------------------------------------------------------------

    def _pick_csv_path(self):
        path = filedialog.asksaveasfilename(
            defaultextension='.csv',
            filetypes=[('CSV 檔案', '*.csv'), ('所有檔案', '*.*')],
            initialfile=f"fmcs_ocr_{datetime.now().strftime('%Y%m%d')}.csv"
        )
        if path:
            self._exporter.set_path(path)
            self._csv_lbl.config(text=path)
            self._save_config()

    # ------------------------------------------------------------------
    # Config persistence
    # ------------------------------------------------------------------

    _CONFIG_FILE = 'fmcs_ocr_config.json'

    def _load_config(self):
        if not os.path.exists(self._CONFIG_FILE):
            return
        try:
            with open(self._CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            if csv_path := cfg.get('csv_path'):
                self._exporter.set_path(csv_path)
                self._csv_lbl.config(text=csv_path)
            for r in cfg.get('rois', []):
                self._rois.add(r['x'], r['y'], r['w'], r['h'], r['gauge_type'], r.get('name', ''))
            if self._rois.rois:
                self._refresh_roi_list()
        except Exception:
            pass

    def _save_config(self):
        try:
            rois_data = [
                {'x': x, 'y': y, 'w': w, 'h': h, 'gauge_type': gt, 'name': name}
                for x, y, w, h, gt, name in self._rois.rois
            ]
            with open(self._CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump({'csv_path': self._exporter.filepath, 'rois': rois_data},
                          f, ensure_ascii=False)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Close
    # ------------------------------------------------------------------

    def _on_close(self):
        self._streaming = False
        self._scheduler.stop()
        self._camera.release()
        self.root.destroy()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    root = tk.Tk()
    app = FMCSApp(root)
    root.protocol("WM_DELETE_WINDOW", app._on_close)
    root.mainloop()


if __name__ == '__main__':
    main()
