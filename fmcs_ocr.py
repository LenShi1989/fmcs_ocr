#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FMCS OCR - 儀表影像辨識系統
支援 USB Webcam / IP Cam (HTTP/RTSP)，框選指針表與碼表辨識，排程記錄並匯出 CSV。
"""

import pytesseract
import cv2
import numpy as np
import sys
import threading
import time
import csv
import os
import re
import json
import queue
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QVBoxLayout, QHBoxLayout,
    QPushButton, QRadioButton, QButtonGroup, QListWidget, QTextEdit,
    QLineEdit, QGroupBox, QDialog, QFormLayout, QDialogButtonBox,
    QMessageBox, QFileDialog, QInputDialog, QAction, QSizePolicy,
    QProgressBar, QSpinBox, QDoubleSpinBox, QComboBox, QCheckBox,
)
from PyQt5.QtCore import Qt, QTimer, QRect, pyqtSignal
from PyQt5.QtGui import QPixmap, QImage, QPainter, QPen, QColor, QFont, QIcon


# ---------------------------------------------------------------------------
# Tesseract-OCR path auto-detection
# pytesseract 只是包裝器，tesseract.exe 必須獨立存在於目標機器。
# 優先順序：exe 旁的 Tesseract-OCR 資料夾 → 常見系統安裝路徑 → PATH
# ---------------------------------------------------------------------------

def _setup_tesseract():
    if getattr(sys, 'frozen', False):
        _base = os.path.dirname(sys.executable)
        _bundled = os.path.join(_base, "Tesseract-OCR", "tesseract.exe")
        if os.path.isfile(_bundled):
            pytesseract.pytesseract.tesseract_cmd = _bundled
            return
    for _p in [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]:
        if os.path.isfile(_p):
            pytesseract.pytesseract.tesseract_cmd = _p
            return


_setup_tesseract()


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
            _put_text_unicode(
                frame, label, (x, max(y - 18, 0)), color_bgr=color)
        return frame


# ---------------------------------------------------------------------------
# Pointer gauge reader
# ---------------------------------------------------------------------------

class PointerGaugeReader:
    def __init__(self):
        self.min_value = 0.0
        self.max_value = 100.0
        self.min_angle = -135.0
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
            if np.hypot(x1 - cx, y1 - cy) > np.hypot(x2 - cx, y2 - cy):
                tip_x, tip_y = x1, y1
            else:
                tip_x, tip_y = x2, y2

            dx, dy = tip_x - cx, -(tip_y - cy)
            angle = np.degrees(np.arctan2(dx, dy))

            span = self.max_angle - self.min_angle
            if span == 0:
                return None, round(angle, 1)

            value = self.min_value + \
                (angle - self.min_angle) / span * \
                (self.max_value - self.min_value)
            value = max(self.min_value, min(self.max_value, value))
            return round(value, 2), round(angle, 1)

        except Exception:
            return None, None


# ---------------------------------------------------------------------------
# Digital gauge reader (OCR)
# ---------------------------------------------------------------------------

class DigitalGaugeReader:
    def __init__(self):
        self.psm = 7                 # Tesseract PSM mode
        self.clahe_clip = 3.0        # CLAHE clip limit (0 = 停用)
        self.invert_mode = 'auto'    # 'auto' | 'always' | 'never'
        self.thresh_mode = 'otsu'    # 'otsu' | 'adaptive' | 'manual'
        self.thresh_val = 128        # manual threshold value
        self.min_w = 300             # minimum width after scaling
        self.min_h = 80              # minimum height after scaling
        self.scale = 1.0             # extra scale multiplier

    @property
    def _config(self):
        return f'--oem 3 --psm {self.psm} -c tessedit_char_whitelist=0123456789.-'

    def preprocess(self, roi_bgr):
        """Return preprocessed binary (uint8) image ready for OCR."""
        gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
        if self.clahe_clip > 0:
            clahe = cv2.createCLAHE(clipLimit=self.clahe_clip, tileGridSize=(4, 4))
            gray = clahe.apply(gray)
        if self.thresh_mode == 'adaptive':
            binary = cv2.adaptiveThreshold(gray, 255,
                                           cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                           cv2.THRESH_BINARY, 11, 2)
        elif self.thresh_mode == 'manual':
            _, binary = cv2.threshold(gray, self.thresh_val, 255, cv2.THRESH_BINARY)
        else:  # otsu
            _, binary = cv2.threshold(gray, 0, 255,
                                      cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        if self.invert_mode == 'always':
            binary = cv2.bitwise_not(binary)
        elif self.invert_mode == 'auto' and binary.mean() < 127:
            binary = cv2.bitwise_not(binary)
        bh, bw = binary.shape
        s = max(self.scale, self.min_w / bw, self.min_h / bh)
        if abs(s - 1.0) > 0.01:
            binary = cv2.resize(binary,
                                (max(1, int(bw * s)), max(1, int(bh * s))),
                                interpolation=cv2.INTER_CUBIC)
        binary = cv2.copyMakeBorder(binary, 10, 10, 10, 10,
                                    cv2.BORDER_CONSTANT, value=255)
        return binary

    def read(self, roi_bgr):
        """Return digit string or None."""
        try:
            binary = self.preprocess(roi_bgr)
            pil = Image.fromarray(binary)
            text = pytesseract.image_to_string(pil, config=self._config).strip()
            nums = re.findall(r'-?\d+\.?\d*', text)
            result = nums[0] if nums else None
            print(f"[OCR] raw={text!r}  nums={nums}  result={result}")
            return result
        except Exception as e:
            print(f"[OCR] error: {e}")
            return None


# ---------------------------------------------------------------------------
# Digital OCR settings dialog
# ---------------------------------------------------------------------------

class DigitalOCRSettingsDialog(QDialog):
    def __init__(self, reader, get_preview_crop, parent=None):
        super().__init__(parent)
        self.setWindowTitle("碼表 OCR 參數設定")
        self._reader = reader
        self._get_preview_crop = get_preview_crop
        self._build()
        self._load()

    def _build(self):
        layout = QFormLayout(self)
        layout.setLabelAlignment(Qt.AlignRight)

        self._psm_cb = QComboBox()
        for label, val in [
            ('6 — 統一文字區塊', 6),
            ('7 — 單行文字 (預設)', 7),
            ('8 — 單個詞語', 8),
            ('13 — 原始單行', 13),
        ]:
            self._psm_cb.addItem(label, val)
        layout.addRow("PSM 模式:", self._psm_cb)

        self._thresh_cb = QComboBox()
        for label, val in [
            ('Otsu 自動', 'otsu'),
            ('自適應高斯', 'adaptive'),
            ('手動門檻', 'manual'),
        ]:
            self._thresh_cb.addItem(label, val)
        self._thresh_cb.currentIndexChanged.connect(self._update_thresh_state)
        layout.addRow("二值化方式:", self._thresh_cb)

        self._thresh_spin = QSpinBox()
        self._thresh_spin.setRange(0, 255)
        layout.addRow("手動門檻值 (0–255):", self._thresh_spin)

        self._clahe_spin = QDoubleSpinBox()
        self._clahe_spin.setRange(0.0, 10.0)
        self._clahe_spin.setSingleStep(0.5)
        self._clahe_spin.setDecimals(1)
        self._clahe_spin.setSpecialValueText("0.0 (停用)")
        layout.addRow("CLAHE 強度:", self._clahe_spin)

        self._invert_cb = QComboBox()
        for label, val in [
            ('自動判斷 (依背景亮度)', 'auto'),
            ('強制反轉 (亮字暗底)', 'always'),
            ('不反轉 (暗字亮底)', 'never'),
        ]:
            self._invert_cb.addItem(label, val)
        layout.addRow("反轉模式:", self._invert_cb)

        self._minw_spin = QSpinBox()
        self._minw_spin.setRange(50, 2000)
        layout.addRow("最小寬度 (px):", self._minw_spin)

        self._minh_spin = QSpinBox()
        self._minh_spin.setRange(20, 500)
        layout.addRow("最小高度 (px):", self._minh_spin)

        self._scale_spin = QDoubleSpinBox()
        self._scale_spin.setRange(0.5, 5.0)
        self._scale_spin.setSingleStep(0.5)
        self._scale_spin.setDecimals(1)
        layout.addRow("額外縮放倍率:", self._scale_spin)

        preview_btn = QPushButton("預覽處理影像 + OCR 結果")
        preview_btn.clicked.connect(self._preview)
        layout.addRow("", preview_btn)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._accept)
        btns.rejected.connect(self.reject)
        layout.addRow(btns)

        self._update_thresh_state()

    def _update_thresh_state(self):
        self._thresh_spin.setEnabled(
            self._thresh_cb.currentData() == 'manual')

    def _load(self):
        r = self._reader
        for i in range(self._psm_cb.count()):
            if self._psm_cb.itemData(i) == r.psm:
                self._psm_cb.setCurrentIndex(i)
                break
        for i in range(self._thresh_cb.count()):
            if self._thresh_cb.itemData(i) == r.thresh_mode:
                self._thresh_cb.setCurrentIndex(i)
                break
        self._thresh_spin.setValue(r.thresh_val)
        self._clahe_spin.setValue(r.clahe_clip)
        for i in range(self._invert_cb.count()):
            if self._invert_cb.itemData(i) == r.invert_mode:
                self._invert_cb.setCurrentIndex(i)
                break
        self._minw_spin.setValue(r.min_w)
        self._minh_spin.setValue(r.min_h)
        self._scale_spin.setValue(r.scale)
        self._update_thresh_state()

    def _apply(self):
        r = self._reader
        r.psm = self._psm_cb.currentData()
        r.thresh_mode = self._thresh_cb.currentData()
        r.thresh_val = self._thresh_spin.value()
        r.clahe_clip = self._clahe_spin.value()
        r.invert_mode = self._invert_cb.currentData()
        r.min_w = self._minw_spin.value()
        r.min_h = self._minh_spin.value()
        r.scale = self._scale_spin.value()

    def _preview(self):
        crop = self._get_preview_crop()
        if crop is None:
            QMessageBox.information(self, "預覽",
                                    "請先框選碼表 ROI，並確認串流中有畫面")
            return
        self._apply()
        binary = self._reader.preprocess(crop)
        h, w = binary.shape
        qimg = QImage(binary.data, w, h, w, QImage.Format_Grayscale8)
        pix = QPixmap.fromImage(qimg).scaledToWidth(
            min(600, w), Qt.SmoothTransformation)
        try:
            pil = Image.fromarray(binary)
            raw_text = pytesseract.image_to_string(
                pil, config=self._reader._config).strip()
            nums = re.findall(r'-?\d+\.?\d*', raw_text)
            result = nums[0] if nums else '（未辨識到數字）'
        except Exception as e:
            raw_text, result = '', str(e)

        dlg = QDialog(self)
        dlg.setWindowTitle("預覽：Tesseract 輸入影像")
        vl = QVBoxLayout(dlg)
        img_lbl = QLabel()
        img_lbl.setPixmap(pix)
        vl.addWidget(img_lbl)
        vl.addWidget(QLabel(f"OCR 原始: {raw_text!r}"))
        vl.addWidget(QLabel(f"辨識結果: {result}"))
        dlg.exec_()

    def _accept(self):
        self._apply()
        self.accept()

    def to_dict(self):
        r = self._reader
        return {
            'psm': r.psm, 'thresh_mode': r.thresh_mode,
            'thresh_val': r.thresh_val, 'clahe_clip': r.clahe_clip,
            'invert_mode': r.invert_mode,
            'min_w': r.min_w, 'min_h': r.min_h, 'scale': r.scale,
        }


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
        log_dir = os.path.join(os.path.dirname(
            os.path.abspath(__file__)), 'ocr_log')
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
# Video canvas widget
# ---------------------------------------------------------------------------

class VideoCanvas(QLabel):
    roi_drawn = pyqtSignal(int, int, int, int)
    roi_moved = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(400, 300)
        self.setStyleSheet("background-color: #1a1a1a;")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self._rois = None
        self._selecting = False
        self._rb_start = None
        self._rb_rect = None

        self._drag_idx = None
        self._drag_start = None
        self._drag_origin = None

        self._scale = 1.0
        self._off_x = 0
        self._off_y = 0

    def set_rois(self, rois):
        self._rois = rois

    def start_selection(self):
        self._selecting = True
        self.setCursor(Qt.CrossCursor)

    def stop_selection(self):
        self._selecting = False
        self._rb_start = None
        self._rb_rect = None
        self.setCursor(Qt.ArrowCursor)
        self.update()

    def update_transform(self, scale, off_x, off_y):
        self._scale = scale
        self._off_x = off_x
        self._off_y = off_y

    def _c2f(self, cx, cy):
        if self._scale == 0:
            return 0, 0
        return int((cx - self._off_x) / self._scale), int((cy - self._off_y) / self._scale)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        if self._selecting:
            self._rb_start = event.pos()
            self._rb_rect = QRect(self._rb_start, self._rb_start)
        elif self._rois is not None:
            fx, fy = self._c2f(event.x(), event.y())
            for i, (x, y, w, h, *_) in enumerate(self._rois.rois):
                if x <= fx <= x + w and y <= fy <= y + h:
                    self._drag_idx = i
                    self._drag_start = event.pos()
                    self._drag_origin = (x, y)
                    self.setCursor(Qt.SizeAllCursor)
                    break

    def mouseMoveEvent(self, event):
        if self._selecting and self._rb_start is not None:
            self._rb_rect = QRect(self._rb_start, event.pos()).normalized()
            self.update()
        elif self._drag_idx is not None and self._scale > 0:
            fdx = int((event.x() - self._drag_start.x()) / self._scale)
            fdy = int((event.y() - self._drag_start.y()) / self._scale)
            ox, oy = self._drag_origin
            _, _, w, h, gtype, name = self._rois.rois[self._drag_idx]
            self._rois.rois[self._drag_idx] = (
                max(0, ox + fdx), max(0, oy + fdy), w, h, gtype, name)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        if self._drag_idx is not None:
            self._drag_idx = None
            self._drag_start = None
            self._drag_origin = None
            self.setCursor(Qt.ArrowCursor)
            self.roi_moved.emit()
            return
        if self._selecting and self._rb_start is not None:
            p = event.pos()
            x0, y0 = self._rb_start.x(), self._rb_start.y()
            x1, y1 = p.x(), p.y()
            fx0, fy0 = self._c2f(min(x0, x1), min(y0, y1))
            fx1, fy1 = self._c2f(max(x0, x1), max(y0, y1))
            fw, fh = fx1 - fx0, fy1 - fy0
            self._rb_start = None
            self._rb_rect = None
            self.update()
            self.stop_selection()
            if fw > 10 and fh > 10:
                self.roi_drawn.emit(fx0, fy0, fw, fh)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._selecting and self._rb_rect:
            painter = QPainter(self)
            pen = QPen(QColor(255, 255, 0), 2, Qt.DashLine)
            painter.setPen(pen)
            painter.drawRect(self._rb_rect)
            painter.end()


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------

class CameraDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("選擇影像來源")
        self.setFixedSize(380, 240)
        self.result_data = None

        layout = QVBoxLayout(self)

        self._src_group = QButtonGroup(self)
        self._usb_radio = QRadioButton("USB Webcam")
        self._http_radio = QRadioButton("IP Cam — HTTP 串流")
        self._rtsp_radio = QRadioButton("IP Cam — RTSP 串流")
        self._usb_radio.setChecked(True)
        self._src_group.addButton(self._usb_radio, 0)
        self._src_group.addButton(self._http_radio, 1)
        self._src_group.addButton(self._rtsp_radio, 2)
        layout.addWidget(self._usb_radio)
        layout.addWidget(self._http_radio)
        layout.addWidget(self._rtsp_radio)

        # USB fields
        self._usb_widget = QWidget()
        usb_row = QHBoxLayout(self._usb_widget)
        usb_row.setContentsMargins(0, 0, 0, 0)
        usb_row.addWidget(QLabel("設備索引:"))
        self._usb_idx = QLineEdit("0")
        self._usb_idx.setFixedWidth(50)
        usb_row.addWidget(self._usb_idx)
        usb_row.addStretch()
        layout.addWidget(self._usb_widget)

        # IP cam fields
        self._ip_widget = QWidget()
        ip_form = QFormLayout(self._ip_widget)
        ip_form.setContentsMargins(0, 0, 0, 0)
        self._url_edit = QLineEdit("http://192.168.1.100/video")
        self._user_edit = QLineEdit()
        self._pw_edit = QLineEdit()
        self._pw_edit.setEchoMode(QLineEdit.Password)
        ip_form.addRow("URL:", self._url_edit)
        ip_form.addRow("帳號:", self._user_edit)
        ip_form.addRow("密碼:", self._pw_edit)
        self._ip_widget.setVisible(False)
        layout.addWidget(self._ip_widget)

        self._src_group.buttonClicked.connect(self._refresh)

        btn_box = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btn_box.button(QDialogButtonBox.Ok).setText("連線")
        btn_box.button(QDialogButtonBox.Cancel).setText("取消")
        btn_box.accepted.connect(self._ok)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

    def _refresh(self):
        is_usb = self._usb_radio.isChecked()
        self._usb_widget.setVisible(is_usb)
        self._ip_widget.setVisible(not is_usb)
        if self._http_radio.isChecked():
            self._url_edit.setText("http://192.168.1.100/video")
        elif self._rtsp_radio.isChecked():
            self._url_edit.setText("rtsp://192.168.1.100/stream")

    def _ok(self):
        if self._usb_radio.isChecked():
            src_type = 'usb'
        elif self._http_radio.isChecked():
            src_type = 'http'
        else:
            src_type = 'rtsp'
        self.result_data = {
            'type': src_type,
            'usb_index': self._usb_idx.text(),
            'url': self._url_edit.text(),
            'username': self._user_edit.text() or None,
            'password': self._pw_edit.text() or None,
        }
        self.accept()


class ConnectingDialog(QDialog):
    """非同步連線對話框：在背景執行緒連線相機，主執行緒保持回應。"""

    _done = pyqtSignal(bool)

    def __init__(self, parent, camera, cfg):
        super().__init__(parent)
        self.setWindowTitle("連線中…")
        self.setFixedSize(320, 130)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowCloseButtonHint)

        self._camera = camera
        self._cfg = cfg
        self._cancelled = False
        self.success = False

        layout = QVBoxLayout(self)
        self._label = QLabel("正在連線影像來源，請稍候…")
        self._label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._label)

        self._bar = QProgressBar()
        self._bar.setRange(0, 0)  # 不定進度（動畫）
        layout.addWidget(self._bar)

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self._cancel)
        layout.addWidget(cancel_btn)

        self._done.connect(self._on_done)
        threading.Thread(target=self._connect, daemon=True).start()

    def _connect(self):
        cfg = self._cfg
        ok = False
        if not self._cancelled:
            if cfg['type'] == 'usb':
                ok = self._camera.open_usb(int(cfg['usb_index']))
            elif cfg['type'] == 'http':
                ok = self._camera.open_http(
                    cfg['url'], cfg['username'], cfg['password'])
            elif cfg['type'] == 'rtsp':
                ok = self._camera.open_rtsp(
                    cfg['url'], cfg['username'], cfg['password'])
        if not self._cancelled:
            self._done.emit(ok)

    def _on_done(self, ok):
        self.success = ok
        self.accept()

    def _cancel(self):
        self._cancelled = True
        self.reject()


class CalibrationDialog(QDialog):
    def __init__(self, parent, reader):
        super().__init__(parent)
        self.setWindowTitle("指針表校準")
        self.setFixedSize(300, 230)
        self._reader = reader

        layout = QFormLayout(self)

        self._min_v = QLineEdit(str(reader.min_value))
        self._max_v = QLineEdit(str(reader.max_value))
        self._min_a = QLineEdit(str(reader.min_angle))
        self._max_a = QLineEdit(str(reader.max_angle))
        layout.addRow("最小值:", self._min_v)
        layout.addRow("最大值:", self._max_v)
        layout.addRow("最小角度 (°):", self._min_a)
        layout.addRow("最大角度 (°):", self._max_a)

        hint = QLabel("角度基準: 0°=12點鐘方向，順時針為正\n"
                      "例: 最小刻度在 7點鐘 → -135°，最大在 5點鐘 → 135°")
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)
        layout.addRow(hint)

        btn_box = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btn_box.button(QDialogButtonBox.Ok).setText("套用")
        btn_box.button(QDialogButtonBox.Cancel).setText("關閉")
        btn_box.accepted.connect(self._apply)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

    def _apply(self):
        try:
            self._reader.calibrate(
                float(self._min_v.text()),
                float(self._max_v.text()),
                float(self._min_a.text()),
                float(self._max_a.text()),
            )
            self.accept()
        except ValueError:
            QMessageBox.critical(self, "錯誤", "請輸入有效數字")


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------

class FMCSApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FMCS OCR — 儀表影像辨識系統")
        self.resize(1200, 750)

        self._camera = CameraSource()
        self._rois = ROISelector()
        self._ptr_reader = PointerGaugeReader()
        self._dig_reader = DigitalGaugeReader()
        self._exporter = CSVExporter()
        self._scheduler = Scheduler(self._on_scheduled_trigger)

        self._frame_q = queue.Queue(maxsize=2)
        self._current_frame = None
        self._streaming = False
        self._pending_capture = False

        # Retry-on-empty state (scheduler only)
        self._retry_on_empty = True
        self._retry_interval = 1.0
        self._max_retries = 10
        self._retry_count = 0
        self._retry_pending = False
        self._retry_at = None
        self._skip_notice_until = 0.0

        self._build_ui()
        self._load_config()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        menubar = self.menuBar()
        file_menu = menubar.addMenu("檔案")
        csv_act = QAction("設定 CSV 儲存路徑…", self)
        csv_act.triggered.connect(self._pick_csv_path)
        file_menu.addAction(csv_act)
        file_menu.addSeparator()
        quit_act = QAction("離開", self)
        quit_act.triggered.connect(self.close)
        file_menu.addAction(quit_act)

        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(6)

        # ---- video canvas ----
        video_group = QGroupBox("影像顯示")
        vg_layout = QVBoxLayout(video_group)
        vg_layout.setContentsMargins(4, 4, 4, 4)
        self._canvas = VideoCanvas()
        self._canvas.set_rois(self._rois)
        self._canvas.roi_drawn.connect(self._on_roi_drawn)
        self._canvas.roi_moved.connect(self._on_roi_moved)
        vg_layout.addWidget(self._canvas)
        root_layout.addWidget(video_group, stretch=1)

        # ---- right panel ----
        right = QWidget()
        right.setFixedWidth(320)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)

        # Camera
        cam_group = QGroupBox("影像來源")
        cam_layout = QVBoxLayout(cam_group)
        btn_row = QHBoxLayout()
        src_btn = QPushButton("選擇來源…")
        src_btn.clicked.connect(self._select_camera)
        self._stream_btn = QPushButton("開始串流")
        self._stream_btn.clicked.connect(self._toggle_stream)
        btn_row.addWidget(src_btn)
        btn_row.addWidget(self._stream_btn)
        cam_layout.addLayout(btn_row)
        self._cam_lbl = QLabel("未連線")
        self._cam_lbl.setStyleSheet("color: #cc0000;")
        self._cam_lbl.setAlignment(Qt.AlignCenter)
        cam_layout.addWidget(self._cam_lbl)
        right_layout.addWidget(cam_group)

        # ROI
        roi_group = QGroupBox("辨識區域 (ROI)")
        roi_layout = QVBoxLayout(roi_group)

        type_row = QHBoxLayout()
        self._roi_type_group = QButtonGroup(self)
        self._ptr_radio = QRadioButton("指針表")
        self._dig_radio = QRadioButton("碼表 (數字)")
        self._ptr_radio.setChecked(True)
        self._roi_type_group.addButton(self._ptr_radio, 0)
        self._roi_type_group.addButton(self._dig_radio, 1)
        type_row.addWidget(self._ptr_radio)
        type_row.addWidget(self._dig_radio)
        roi_layout.addLayout(type_row)

        btn_row1 = QHBoxLayout()
        self._roi_btn = QPushButton("框選區域")
        self._roi_btn.clicked.connect(self._toggle_roi_select)
        rename_btn = QPushButton("重新命名")
        rename_btn.clicked.connect(self._rename_roi)
        btn_row1.addWidget(self._roi_btn)
        btn_row1.addWidget(rename_btn)
        roi_layout.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        del_btn = QPushButton("刪除選取")
        del_btn.clicked.connect(self._delete_roi)
        clear_btn = QPushButton("清除全部")
        clear_btn.clicked.connect(self._clear_rois)
        btn_row2.addWidget(del_btn)
        btn_row2.addWidget(clear_btn)
        roi_layout.addLayout(btn_row2)

        calib_btn = QPushButton("指針表校準…")
        calib_btn.clicked.connect(self._calibrate)
        roi_layout.addWidget(calib_btn)

        ocr_btn = QPushButton("碼表 OCR 設定…")
        ocr_btn.clicked.connect(self._open_ocr_settings)
        roi_layout.addWidget(ocr_btn)

        self._roi_lb = QListWidget()
        self._roi_lb.setMaximumHeight(100)
        roi_layout.addWidget(self._roi_lb)
        right_layout.addWidget(roi_group)

        # Results
        res_group = QGroupBox("辨識結果")
        res_layout = QVBoxLayout(res_group)
        self._result_txt = QTextEdit()
        self._result_txt.setReadOnly(True)
        self._result_txt.setFont(QFont("Consolas", 9))
        res_layout.addWidget(self._result_txt)
        capture_btn = QPushButton("立即擷取並記錄")
        capture_btn.clicked.connect(self._manual_capture)
        res_layout.addWidget(capture_btn)
        right_layout.addWidget(res_group, stretch=1)

        # Scheduler
        sched_group = QGroupBox("排程記錄")
        sched_layout = QVBoxLayout(sched_group)
        sr = QHBoxLayout()
        sr.addWidget(QLabel("間隔 (秒):"))
        self._interval_edit = QLineEdit("60")
        self._interval_edit.setFixedWidth(60)
        sr.addWidget(self._interval_edit)
        self._sched_btn = QPushButton("開始排程")
        self._sched_btn.clicked.connect(self._toggle_scheduler)
        sr.addWidget(self._sched_btn)
        sched_layout.addLayout(sr)

        self._retry_cb = QCheckBox("空值時自動重試")
        self._retry_cb.setChecked(True)
        self._retry_cb.toggled.connect(self._on_retry_cb_toggled)
        sched_layout.addWidget(self._retry_cb)

        retry_row = QHBoxLayout()
        retry_row.addWidget(QLabel("重試間隔(秒):"))
        self._retry_interval_spin = QDoubleSpinBox()
        self._retry_interval_spin.setRange(0.5, 30.0)
        self._retry_interval_spin.setSingleStep(0.5)
        self._retry_interval_spin.setDecimals(1)
        self._retry_interval_spin.setValue(1.0)
        self._retry_interval_spin.setFixedWidth(60)
        retry_row.addWidget(self._retry_interval_spin)
        retry_row.addWidget(QLabel("最多:"))
        self._max_retries_spin = QSpinBox()
        self._max_retries_spin.setRange(1, 60)
        self._max_retries_spin.setValue(10)
        self._max_retries_spin.setFixedWidth(50)
        retry_row.addWidget(self._max_retries_spin)
        retry_row.addWidget(QLabel("次"))
        retry_row.addStretch()
        sched_layout.addLayout(retry_row)

        self._sched_lbl = QLabel("排程：停止")
        self._sched_lbl.setStyleSheet("color: gray;")
        sched_layout.addWidget(self._sched_lbl)
        right_layout.addWidget(sched_group)

        # CSV
        csv_group = QGroupBox("CSV 輸出")
        csv_layout = QVBoxLayout(csv_group)
        self._csv_lbl = QLabel(self._exporter.filepath)
        self._csv_lbl.setStyleSheet("color: #555555;")
        self._csv_lbl.setWordWrap(True)
        csv_layout.addWidget(self._csv_lbl)
        right_layout.addWidget(csv_group)

        root_layout.addWidget(right)

    # ------------------------------------------------------------------
    # Camera
    # ------------------------------------------------------------------

    def _select_camera(self):
        dlg = CameraDialog(self)
        if dlg.exec_() != QDialog.Accepted:
            return
        cfg = dlg.result_data
        prog = ConnectingDialog(self, self._camera, cfg)
        accepted = prog.exec_() == QDialog.Accepted
        ok = accepted and prog.success

        if ok:
            self._cam_lbl.setText(f"已連線: {cfg['type'].upper()}")
            self._cam_lbl.setStyleSheet("color: #007700;")
        else:
            self._cam_lbl.setText("連線失敗")
            self._cam_lbl.setStyleSheet("color: #cc0000;")
            if accepted:
                QMessageBox.critical(self, "錯誤", "無法連線至影像來源，請確認設定是否正確。")

    def _toggle_stream(self):
        if not self._streaming:
            self._streaming = True
            self._stream_btn.setText("停止串流")
            threading.Thread(target=self._capture_loop, daemon=True).start()
        else:
            self._streaming = False
            self._stream_btn.setText("開始串流")
            self._camera.release()
            self._cam_lbl.setText("未連線")
            self._cam_lbl.setStyleSheet("color: #cc0000;")
            self._current_frame = None
            self._canvas.clear()

    def _capture_loop(self):
        while self._streaming:
            ok, frame = self._camera.read()
            if ok and frame is not None:
                self._current_frame = frame.copy()
                if not self._frame_q.full():
                    self._frame_q.put(frame.copy())
            time.sleep(0.033)

    # ------------------------------------------------------------------
    # Display tick (main thread, QTimer)
    # ------------------------------------------------------------------

    def _tick(self):
        if not self._frame_q.empty():
            frame = self._frame_q.get_nowait()
            display = self._rois.draw(frame)
            cw = self._canvas.width()
            ch = self._canvas.height()
            fh, fw = display.shape[:2]
            scale = min(cw / fw, ch / fh)
            nw, nh = int(fw * scale), int(fh * scale)
            resized = cv2.resize(
                display, (nw, nh), interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
            h, w, c = rgb.shape
            qimg = QImage(rgb.data, w, h, w * c, QImage.Format_RGB888)
            self._canvas.setPixmap(QPixmap.fromImage(qimg))
            off_x = (cw - nw) // 2
            off_y = (ch - nh) // 2
            self._canvas.update_transform(scale, off_x, off_y)

        if self._pending_capture:
            self._pending_capture = False
            results = self._read_rois()
            self._show_results(results)

            has_empty = not results or any(
                data['value'] is None or data['value'] == ''
                for data in results.values()
            )

            if has_empty and self._retry_on_empty and self._retry_count < self._max_retries:
                self._retry_count += 1
                self._retry_pending = True
                self._retry_at = time.monotonic() + self._retry_interval
                self._sched_lbl.setText(
                    f"排程：空值重試 ({self._retry_count}/{self._max_retries})…")
                self._sched_lbl.setStyleSheet("color: #cc7700;")
            else:
                if has_empty and self._retry_on_empty:
                    self._sched_lbl.setText(
                        f"排程：重試 {self._max_retries} 次後仍為空值，略過本筆")
                    self._sched_lbl.setStyleSheet("color: #cc0000;")
                    self._skip_notice_until = time.monotonic() + 5.0
                self._retry_count = 0
                self._retry_pending = False
                if not has_empty:
                    for i, data in results.items():
                        self._exporter.write_row(i + 1, data['name'], data['type'],
                                                 data['value'], data.get('angle'))

        if self._retry_pending and time.monotonic() >= self._retry_at:
            self._retry_pending = False
            self._pending_capture = True

        if (self._scheduler.running and not self._retry_pending
                and self._retry_count == 0
                and time.monotonic() >= self._skip_notice_until):
            rem = self._scheduler.remaining()
            if rem is not None:
                self._sched_lbl.setText(f"排程：運行中，下次記錄於 {int(rem)} 秒後")
                self._sched_lbl.setStyleSheet("color: #007700;")

    # ------------------------------------------------------------------
    # ROI
    # ------------------------------------------------------------------

    def _toggle_roi_select(self):
        if not self._canvas._selecting:
            self._roi_btn.setText("取消框選")
            self._canvas.start_selection()
        else:
            self._roi_btn.setText("框選區域")
            self._canvas.stop_selection()

    def _on_roi_drawn(self, fx0, fy0, fw, fh):
        self._roi_btn.setText("框選區域")
        gauge_type = 'pointer' if self._ptr_radio.isChecked() else 'digital'
        auto_name = f"ROI{len(self._rois.rois) + 1}"
        self._rois.add(fx0, fy0, fw, fh, gauge_type, auto_name)
        self._refresh_roi_list()
        self._save_config()

    def _on_roi_moved(self):
        self._refresh_roi_list()
        self._save_config()

    def _rename_roi(self):
        row = self._roi_lb.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "請先在清單中選取要重新命名的區域")
            return
        x, y, w, h, gtype, current_name = self._rois.rois[row]
        new_name, ok = QInputDialog.getText(self, "重新命名", "請輸入新名稱:",
                                            text=current_name)
        if ok:
            self._rois.rois[row] = (
                x, y, w, h, gtype, new_name.strip() or current_name)
            self._refresh_roi_list()
            self._save_config()

    def _delete_roi(self):
        row = self._roi_lb.currentRow()
        if row >= 0:
            self._rois.remove(row)
            self._refresh_roi_list()
            self._save_config()

    def _clear_rois(self):
        self._rois.clear()
        self._roi_lb.clear()
        self._save_config()

    def _refresh_roi_list(self):
        self._roi_lb.clear()
        for i, (x, y, w, h, gtype, name) in enumerate(self._rois.rois):
            label = '指針' if gtype == 'pointer' else '碼表'
            display = name if name else f"ROI{i + 1}"
            self._roi_lb.addItem(f"{display}: {label}  ({x},{y})  {w}×{h}")

    def _calibrate(self):
        CalibrationDialog(self, self._ptr_reader).exec_()

    def _get_ocr_preview_crop(self):
        if self._current_frame is None:
            return None
        for x, y, w, h, gtype, _ in self._rois.rois:
            if gtype == 'digital':
                crop = self._current_frame[max(0, y):max(0, y) + h,
                                           max(0, x):max(0, x) + w]
                if crop.size > 0:
                    return crop
        return None

    def _open_ocr_settings(self):
        dlg = DigitalOCRSettingsDialog(
            self._dig_reader, self._get_ocr_preview_crop, self)
        if dlg.exec_() == QDialog.Accepted:
            self._save_config()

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
                results[i] = {'type': 'pointer', 'value': value,
                              'angle': angle, 'name': name}
            else:
                value = self._dig_reader.read(crop)
                results[i] = {'type': 'digital',
                              'value': value, 'angle': None, 'name': name}
        return results

    def _show_results(self, results):
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        lines = [f"[{ts}]"]
        if not results:
            lines.append("（無 ROI 區域）")
        for i, data in results.items():
            tag = data['name'] if data['name'] else f"ROI{i + 1}"
            if data['type'] == 'pointer':
                v, a = data['value'], data['angle']
                line = f"{tag} [指針]: {v if v is not None else '—'}"
                if a is not None:
                    line += f"  (角度 {a}°)"
            else:
                v = data['value']
                line = f"{tag} [碼表]: {v if v else '—'}"
            lines.append(line)
        self._result_txt.setPlainText('\n'.join(lines))

    def _manual_capture(self):
        results = self._read_rois()
        self._show_results(results)
        for i, data in results.items():
            self._exporter.write_row(i + 1, data['name'], data['type'],
                                     data['value'], data.get('angle'))

    def _on_scheduled_trigger(self):
        self._retry_count = 0
        self._retry_pending = False
        self._pending_capture = True

    # ------------------------------------------------------------------
    # Scheduler
    # ------------------------------------------------------------------

    def _toggle_scheduler(self):
        if not self._scheduler.running:
            try:
                interval = int(self._interval_edit.text())
                assert interval >= 1
            except (ValueError, AssertionError):
                QMessageBox.critical(self, "錯誤", "請輸入有效的間隔秒數（≥1）")
                return
            self._retry_on_empty = self._retry_cb.isChecked()
            self._retry_interval = self._retry_interval_spin.value()
            self._max_retries = self._max_retries_spin.value()
            self._scheduler.start(interval)
            self._sched_btn.setText("停止排程")
        else:
            self._scheduler.stop()
            self._retry_pending = False
            self._retry_count = 0
            self._sched_btn.setText("開始排程")
            self._sched_lbl.setText("排程：停止")
            self._sched_lbl.setStyleSheet("color: gray;")

    def _on_retry_cb_toggled(self, checked):
        self._retry_interval_spin.setEnabled(checked)
        self._max_retries_spin.setEnabled(checked)
        self._save_config()

    # ------------------------------------------------------------------
    # CSV path
    # ------------------------------------------------------------------

    def _pick_csv_path(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "設定 CSV 儲存路徑",
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         'ocr_log', f"fmcs_ocr_{datetime.now().strftime('%Y%m%d')}.csv"),
            "CSV 檔案 (*.csv);;所有檔案 (*)"
        )
        if path:
            self._exporter.set_path(path)
            self._csv_lbl.setText(path)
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
                self._csv_lbl.setText(csv_path)
            for r in cfg.get('rois', []):
                self._rois.add(r['x'], r['y'], r['w'], r['h'],
                               r['gauge_type'], r.get('name', ''))
            if self._rois.rois:
                self._refresh_roi_list()
            if retry := cfg.get('retry_params'):
                v = retry.get('retry_on_empty', True)
                self._retry_cb.setChecked(v)
                self._retry_interval_spin.setValue(retry.get('retry_interval', 1.0))
                self._max_retries_spin.setValue(retry.get('max_retries', 10))
                self._on_retry_cb_toggled(v)
            if ocr := cfg.get('ocr_params'):
                d = self._dig_reader
                d.psm = ocr.get('psm', d.psm)
                d.thresh_mode = ocr.get('thresh_mode', d.thresh_mode)
                d.thresh_val = ocr.get('thresh_val', d.thresh_val)
                d.clahe_clip = ocr.get('clahe_clip', d.clahe_clip)
                d.invert_mode = ocr.get('invert_mode', d.invert_mode)
                d.min_w = ocr.get('min_w', d.min_w)
                d.min_h = ocr.get('min_h', d.min_h)
                d.scale = ocr.get('scale', d.scale)
        except Exception:
            pass

    def _save_config(self):
        try:
            rois_data = [
                {'x': x, 'y': y, 'w': w, 'h': h, 'gauge_type': gt, 'name': name}
                for x, y, w, h, gt, name in self._rois.rois
            ]
            d = self._dig_reader
            ocr_params = {
                'psm': d.psm, 'thresh_mode': d.thresh_mode,
                'thresh_val': d.thresh_val, 'clahe_clip': d.clahe_clip,
                'invert_mode': d.invert_mode,
                'min_w': d.min_w, 'min_h': d.min_h, 'scale': d.scale,
            }
            retry_params = {
                'retry_on_empty': self._retry_cb.isChecked(),
                'retry_interval': self._retry_interval_spin.value(),
                'max_retries': self._max_retries_spin.value(),
            }
            with open(self._CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump({
                    'csv_path': self._exporter.filepath,
                    'rois': rois_data,
                    'ocr_params': ocr_params,
                    'retry_params': retry_params,
                }, f, ensure_ascii=False)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Close
    # ------------------------------------------------------------------

    def closeEvent(self, event):
        self._streaming = False
        self._scheduler.stop()
        self._camera.release()
        event.accept()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    app = QApplication(sys.argv)
    app.setFont(QFont("Microsoft YaHei", 9))
    if getattr(sys, 'frozen', False):
        _base = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
    else:
        _base = os.path.dirname(os.path.abspath(__file__))
    _icon_path = os.path.join(_base, "icon.ico")
    if os.path.isfile(_icon_path):
        app.setWindowIcon(QIcon(_icon_path))
    win = FMCSApp()
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
