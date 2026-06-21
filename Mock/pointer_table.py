#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模擬指針式流量計 (Pointer/Analog Flow Meter)
顯示圓形指針錶盤、旋轉錶頭（1圈=10公升）與累積流量，
提供啟動/停止/歸零三個獨立開關供 OCR 系統測試。
"""

import sys
import math
import time
import threading
import random
from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFrame, QGroupBox,
)
from PyQt5.QtCore import Qt, QTimer, QPointF, QRectF
from PyQt5.QtGui import (
    QFont, QPainter, QPen, QBrush, QColor, QPolygonF,
)


# ──────────────────────────────────────────────────────────────────────────────
# 圓形錶盤元件
# ──────────────────────────────────────────────────────────────────────────────

class GaugeWidget(QWidget):
    """自繪圓形指針錶盤。量程 0–50 L/min，分三色區域。"""

    MAX_FLOW = 50.0   # L/min

    # 色區邊界 (L/min)
    YELLOW_START = 30.0
    RED_START = 40.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._display = 0.0   # 目前渲染值（平滑插值結果）
        self._target = 0.0   # 目標值（來自流量執行緒）
        self.setFixedSize(240, 240)

    # ── 外部介面 ──────────────────────────────────────────────────

    def set_target(self, value: float):
        self._target = max(0.0, min(self.MAX_FLOW, value))

    def smooth_step(self):
        """每幀呼叫一次，平滑逼近目標值後重繪。"""
        self._display += (self._target - self._display) * 0.18
        self.update()

    def reset(self):
        self._display = 0.0
        self._target = 0.0
        self.update()

    # ── 繪製 ─────────────────────────────────────────────────────

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        size = min(w, h)
        cx, cy = w / 2, h / 2
        r = size / 2 - 12          # 錶盤半徑

        # ── 錶盤底面 ─────────────────────────────────────────────
        p.setPen(QPen(QColor(160, 160, 160), 2))
        p.setBrush(QBrush(QColor(240, 240, 240)))
        p.drawEllipse(QRectF(cx - r, cy - r, 2*r, 2*r))

        # ── 彩色弧帶 (距圓心 r-14，寬度 10) ─────────────────────
        ar = r - 14
        arc_rect = QRectF(cx - ar, cy - ar, 2*ar, 2*ar)

        # 起點：225°（左下），順時針掃 270°；值越大角度越小
        # PyQt drawArc：startAngle(1/16°) 正 = 逆時針；spanAngle 負 = 順時針
        def _arc_span(v_start, v_end):
            """將流量範圍換算成 PyQt spanAngle（1/16°）"""
            return -int(270 * (v_end - v_start) / self.MAX_FLOW * 16)

        def _arc_start(v):
            """將流量值換算成 PyQt startAngle（1/16°）"""
            return int((225 - 270 * v / self.MAX_FLOW) * 16)

        zones = [
            (0.0,               self.YELLOW_START, QColor(0, 180, 0)),
            (self.YELLOW_START, self.RED_START,    QColor(255, 165, 0)),
            (self.RED_START,    self.MAX_FLOW,     QColor(210, 30, 30)),
        ]
        for v0, v1, color in zones:
            p.setPen(QPen(color, 10, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(arc_rect, _arc_start(v0), _arc_span(v0, v1))

        # ── 刻度與標籤 ────────────────────────────────────────────
        for val in range(0, 51):
            angle_rad = math.radians(225 - val / self.MAX_FLOW * 270)
            cos_a, sin_a = math.cos(angle_rad), math.sin(angle_rad)

            if val % 10 == 0:
                r_inner, pen_w = r - 26, 2.0
                # 數字
                lr = r - 40
                lx, ly = cx + lr * cos_a, cy - lr * sin_a
                p.setFont(QFont("Arial", 8, QFont.Bold))
                p.setPen(QPen(QColor(40, 40, 40), 1))
                p.drawText(QRectF(lx - 14, ly - 10, 28, 20),
                           Qt.AlignCenter, str(val))
            elif val % 5 == 0:
                r_inner, pen_w = r - 21, 1.5
            else:
                r_inner, pen_w = r - 15, 1.0

            r_outer = r - 7
            p.setPen(QPen(QColor(70, 70, 70), pen_w))
            p.drawLine(
                QPointF(cx + r_inner * cos_a, cy - r_inner * sin_a),
                QPointF(cx + r_outer * cos_a, cy - r_outer * sin_a),
            )

        # ── 單位文字 ──────────────────────────────────────────────
        p.setFont(QFont("Arial", 9))
        p.setPen(QPen(QColor(80, 80, 80), 1))
        p.drawText(QRectF(cx - 40, cy + r * 0.30, 80, 20),
                   Qt.AlignCenter, "L/min")

        # ── 指針 ──────────────────────────────────────────────────
        needle_angle_rad = math.radians(
            225 - self._display / self.MAX_FLOW * 270)
        cos_n = math.cos(needle_angle_rad)
        sin_n = math.sin(needle_angle_rad)

        needle_len = r - 28
        tip = QPointF(cx + needle_len * cos_n, cy - needle_len * sin_n)
        tail_len = 18
        tail = QPointF(cx - tail_len * cos_n, cy + tail_len * sin_n)

        base_w = 4
        cos_p, sin_p = math.cos(
            needle_angle_rad + math.pi/2), math.sin(needle_angle_rad + math.pi/2)
        b1 = QPointF(cx + base_w * cos_p, cy - base_w * sin_p)
        b2 = QPointF(cx - base_w * cos_p, cy + base_w * sin_p)

        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(200, 0, 0)))
        p.drawPolygon(QPolygonF([tip, b1, tail, b2]))

        # ── 中心蓋帽 ──────────────────────────────────────────────
        cap_r = 9
        p.setPen(QPen(QColor(100, 100, 100), 1))
        p.setBrush(QBrush(QColor(210, 210, 210)))
        p.drawEllipse(QRectF(cx - cap_r, cy - cap_r, 2*cap_r, 2*cap_r))

        # ── 數值讀出 ──────────────────────────────────────────────
        p.setFont(QFont("Consolas", 13, QFont.Bold))
        p.setPen(QPen(QColor(20, 20, 20), 1))
        p.drawText(
            QRectF(cx - 70, cy + r * 0.50, 140, 26),
            Qt.AlignCenter,
            f"{self._display:5.2f}",
        )


# ──────────────────────────────────────────────────────────────────────────────
# 旋轉錶頭（1 圈 = 10 公升）
# ──────────────────────────────────────────────────────────────────────────────

class TotalizerDial(QWidget):
    """
    小型旋轉子錶盤。指針從 12 點鐘方向順時針旋轉；
    轉滿一圈代表累積 10 公升，刻度 0–10 L。
    """

    LITERS_PER_REV = 10.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._volume = 0.0       # 累積公升（由外部 set_volume 更新）
        self.setFixedSize(160, 180)

    def set_volume(self, volume: float):
        self._volume = max(0.0, volume)
        self.update()

    def reset(self):
        self._volume = 0.0
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        dial_size = min(w, h - 24)        # 預留底部文字空間
        cx = w / 2
        cy = dial_size / 2 + 4
        r = dial_size / 2 - 8

        # ── 錶盤底面 ────────────────────────────────────────────────
        p.setPen(QPen(QColor(160, 160, 160), 1.5))
        p.setBrush(QBrush(QColor(248, 248, 248)))
        p.drawEllipse(QRectF(cx - r, cy - r, 2*r, 2*r))

        # ── 刻度（0–9，每格 1 L；0 與 10 同位置在 12 點鐘）──────
        for val in range(10):
            # 12 點鐘 = 90°（數學角），順時針 → 角度遞減
            angle_rad = math.radians(90 - val / self.LITERS_PER_REV * 360)
            cos_a, sin_a = math.cos(angle_rad), math.sin(angle_rad)

            if val % 5 == 0:          # 主刻度（0、5）
                r_inner, pen_w = r - 18, 2.0
                lr = r - 28
                lx, ly = cx + lr * cos_a, cy - lr * sin_a
                p.setFont(QFont("Arial", 8, QFont.Bold))
                p.setPen(QPen(QColor(30, 30, 30), 1))
                p.drawText(QRectF(lx - 10, ly - 9, 20, 18),
                           Qt.AlignCenter, str(val))
            else:                      # 次刻度
                r_inner, pen_w = r - 12, 1.0

            r_outer = r - 4
            p.setPen(QPen(QColor(80, 80, 80), pen_w))
            p.drawLine(
                QPointF(cx + r_inner * cos_a, cy - r_inner * sin_a),
                QPointF(cx + r_outer * cos_a, cy - r_outer * sin_a),
            )

        # ── 指針（順時針，0 在頂）───────────────────────────────────
        frac = (self._volume % self.LITERS_PER_REV) / self.LITERS_PER_REV
        needle_rad = math.radians(90 - frac * 360)
        cos_n, sin_n = math.cos(needle_rad), math.sin(needle_rad)

        needle_len = r - 14
        tip = QPointF(cx + needle_len * cos_n, cy - needle_len * sin_n)
        tail = QPointF(cx - 12 * cos_n,          cy + 12 * sin_n)

        bw = 3
        cos_p = math.cos(needle_rad + math.pi / 2)
        sin_p = math.sin(needle_rad + math.pi / 2)
        b1 = QPointF(cx + bw * cos_p, cy - bw * sin_p)
        b2 = QPointF(cx - bw * cos_p, cy + bw * sin_p)

        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(180, 0, 0)))
        p.drawPolygon(QPolygonF([tip, b1, tail, b2]))

        # ── 中心蓋帽 ────────────────────────────────────────────────
        cap_r = 6
        p.setPen(QPen(QColor(120, 120, 120), 1))
        p.setBrush(QBrush(QColor(200, 200, 200)))
        p.drawEllipse(QRectF(cx - cap_r, cy - cap_r, 2*cap_r, 2*cap_r))

        # ── 底部說明與圈數 ──────────────────────────────────────────
        revs = int(self._volume / self.LITERS_PER_REV)
        p.setFont(QFont("Arial", 7))
        p.setPen(QPen(QColor(80, 80, 80), 1))
        p.drawText(
            QRectF(0, cy + r + 6, w, 16),
            Qt.AlignCenter,
            f"×{self.LITERS_PER_REV:.0f}L/圈   已轉 {revs} 圈",
        )


# ──────────────────────────────────────────────────────────────────────────────
# 主視窗
# ──────────────────────────────────────────────────────────────────────────────

class PointerFlowMeterDisplay(QWidget):
    """指針式流量計模擬器主視窗。"""

    FLOW_RATE_MIN = 8.5
    FLOW_RATE_MAX = 35.0
    REFRESH_MS = 50      # 20 fps，足夠平滑的指針動畫

    _BTN_STYLE = (
        "QPushButton {{ background-color: {bg}; color: #000000; "
        "border: 1px solid #aaa; border-radius: 6px; }}"
        "QPushButton:hover {{ background-color: {hv}; }}"
        "QPushButton:pressed {{ background-color: {pr}; }}"
        "QPushButton:disabled {{ background-color: #e8e8e8; color: #aaa; }}"
    )

    def __init__(self):
        super().__init__()
        self.setWindowTitle("指針式流量計 模擬器")
        # self.setFixedSize(470, 530)
        # todo
        self.setFixedSize(710, 550)

        self._running = False
        self._flow_rate = 0.0
        self._total_volume = 0.0
        self._lock = threading.Lock()
        self._accum_thread = None

        self._build_ui()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(self.REFRESH_MS)

    # ── UI ───────────────────────────────────────────────────────

    def _build_ui(self):
        self.setStyleSheet("background-color: #ffffff;")
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        _box_style = (
            "QGroupBox { color: #000000; border: 1px solid #aaa; border-radius: 4px;"
            "            margin-top: 6px; padding-top: 4px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 8px; }"
        )

        # 標題
        title = QLabel("指針式流量計")
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont("Microsoft YaHei", 13, QFont.Bold))
        title.setStyleSheet("color: #000000;")
        root.addWidget(title)

        root.addWidget(self._hline())

        # ── 上排：主流量錶盤 + 旋轉錶頭（同排）─────────────────────
        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        # 左：主指針錶盤
        gauge_group = QGroupBox("瞬時流量")
        gauge_group.setStyleSheet(_box_style)
        gauge_layout = QVBoxLayout(gauge_group)
        gauge_layout.setContentsMargins(4, 4, 4, 4)
        self._gauge = GaugeWidget()
        gauge_layout.addWidget(self._gauge, alignment=Qt.AlignCenter)
        top_row.addWidget(gauge_group)

        # 右：旋轉錶頭
        dial_group = QGroupBox("旋轉錶頭 (10L/圈)")
        dial_group.setStyleSheet(_box_style)
        dial_layout = QVBoxLayout(dial_group)
        dial_layout.setContentsMargins(4, 4, 4, 4)
        # todo
        # dial_layout.setContentsMargins(60, 4, 60, 4)
        self._totalizer = TotalizerDial()
        dial_layout.addWidget(self._totalizer, alignment=Qt.AlignCenter)
        top_row.addWidget(dial_group)

        root.addLayout(top_row)
        # todo
        root.addSpacing(15)  # 加入空白px
        root.addWidget(self._hline())

        # todo
        root.addSpacing(15)  # 加入空白px

        # ── 下排：累積流量 ────────────────────────────────────────────
        vol_box = QGroupBox("累積流量")
        vol_box.setStyleSheet(_box_style)
        vol_layout = QHBoxLayout(vol_box)
        vol_layout.setContentsMargins(8, 4, 8, 4)
        # todo
        # vol_layout.setContentsMargins(8, 30, 8, 30)
        self._vol_lbl = QLabel("00000.00")
        self._vol_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._vol_lbl.setFont(QFont("Consolas", 28, QFont.Bold))
        self._vol_lbl.setStyleSheet("color: #000000; letter-spacing: 2px;")
        unit_lbl = QLabel("L")
        unit_lbl.setFont(QFont("Microsoft YaHei", 12))
        unit_lbl.setStyleSheet("color: #000000;")
        unit_lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        vol_layout.addStretch()
        vol_layout.addWidget(self._vol_lbl)
        vol_layout.addWidget(unit_lbl)
        vol_layout.addStretch()
        root.addWidget(vol_box)

        # 狀態列
        status_row = QHBoxLayout()
        self._status_dot = QLabel("●")
        self._status_dot.setFont(QFont("Arial", 14))
        self._status_dot.setStyleSheet("color: #aaa;")
        self._status_lbl = QLabel("停止")
        self._status_lbl.setFont(QFont("Microsoft YaHei", 10))
        self._status_lbl.setStyleSheet("color: #555;")
        status_row.addWidget(self._status_dot)
        status_row.addWidget(self._status_lbl)
        status_row.addStretch()
        root.addLayout(status_row)

        # 三個獨立按鈕
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        normal_style = self._BTN_STYLE.format(
            bg="#e0e0e0", hv="#c8c8c8", pr="#b0b0b0")

        self._start_btn = QPushButton("啟動")
        self._start_btn.setFixedHeight(46)
        self._start_btn.setFont(QFont("Microsoft YaHei", 12, QFont.Bold))
        self._start_btn.setStyleSheet(normal_style)
        self._start_btn.clicked.connect(self._start)

        self._stop_btn = QPushButton("停止")
        self._stop_btn.setFixedHeight(46)
        self._stop_btn.setFont(QFont("Microsoft YaHei", 12, QFont.Bold))
        self._stop_btn.setStyleSheet(normal_style)
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._stop)

        self._reset_btn = QPushButton("歸零")
        self._reset_btn.setFixedHeight(46)
        self._reset_btn.setFixedWidth(96)
        self._reset_btn.setFont(QFont("Microsoft YaHei", 12, QFont.Bold))
        self._reset_btn.setStyleSheet(normal_style)
        self._reset_btn.clicked.connect(self._reset)

        btn_row.addWidget(self._start_btn)
        btn_row.addWidget(self._stop_btn)
        btn_row.addWidget(self._reset_btn)
        root.addLayout(btn_row)

    @staticmethod
    def _hline():
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color: #ccc;")
        return line

    # ── 控制邏輯 ─────────────────────────────────────────────────

    def _start(self):
        if self._running:
            return
        self._running = True
        self._start_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._status_dot.setStyleSheet("color: #000000;")
        self._status_lbl.setText("運行中")
        self._status_lbl.setStyleSheet("color: #000000;")
        self._accum_thread = threading.Thread(
            target=self._accumulate_loop, daemon=True)
        self._accum_thread.start()

    def _stop(self):
        if not self._running:
            return
        self._running = False
        self._start_btn.setEnabled(True)
        self._stop_btn.setEnabled(False)
        self._status_dot.setStyleSheet("color: #aaa;")
        self._status_lbl.setText("停止")
        self._status_lbl.setStyleSheet("color: #555;")
        with self._lock:
            self._flow_rate = 0.0

    def _reset(self):
        """歸零：累積流量清零；若已停止也把主錶與旋轉錶頭歸到 0。"""
        with self._lock:
            self._total_volume = 0.0
        self._totalizer.reset()
        if not self._running:
            self._gauge.reset()

    # ── 背景執行緒 ────────────────────────────────────────────────

    def _accumulate_loop(self):
        tick = 0.1   # 秒
        target_rate = random.uniform(self.FLOW_RATE_MIN, self.FLOW_RATE_MAX)
        while self._running:
            target_rate += random.uniform(-0.5, 0.5)
            target_rate = max(self.FLOW_RATE_MIN,
                              min(self.FLOW_RATE_MAX, target_rate))
            instant = max(0.0, target_rate + random.gauss(0, 0.3))
            with self._lock:
                self._flow_rate = instant
                self._total_volume += instant * tick / 60.0
            time.sleep(tick)

    # ── 顯示刷新（QTimer，主執行緒）─────────────────────────────

    def _refresh(self):
        with self._lock:
            rate = self._flow_rate
            volume = self._total_volume

        self._gauge.set_target(rate)
        self._gauge.smooth_step()
        self._totalizer.set_volume(volume)
        self._vol_lbl.setText(f"{volume:08.2f}")


# ──────────────────────────────────────────────────────────────────────────────

def main():
    app = QApplication(sys.argv)
    app.setFont(QFont("Microsoft YaHei", 9))
    win = PointerFlowMeterDisplay()
    # win.resize(800, 755)
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
