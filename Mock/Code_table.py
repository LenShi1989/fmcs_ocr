#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模擬旋轉式流量計 (Rotary Flow Meter)
顯示瞬時流量與累積流量碼表，提供啟動/停止開關供 OCR 系統測試。
"""

import sys
import time
import threading
import random
from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFrame, QGroupBox,
)
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QFont


class RotaryFlowMeterDisplay(QWidget):
    """模擬旋轉式流量計視窗，碼表顯示供 OCR 擷取辨識。"""

    FLOW_RATE_MIN = 8.5    # L/min
    FLOW_RATE_MAX = 35.0   # L/min
    UPDATE_MS = 500        # 顯示更新間隔

    def __init__(self):
        super().__init__()
        self.setWindowTitle("旋轉式流量計 模擬器")
        self.setFixedSize(420, 320)

        self._running = False
        self._flow_rate = 0.0       # 瞬時流量 L/min
        self._total_volume = 0.0    # 累積流量 L
        self._lock = threading.Lock()
        self._accum_thread = None

        self._build_ui()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_display)
        self._timer.start(self.UPDATE_MS)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self):
        self.setStyleSheet("background-color: #ffffff;")

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # 標題
        title = QLabel("旋轉式流量計")
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont("Microsoft YaHei", 12, QFont.Bold))
        title.setStyleSheet("color: #000000;")
        root.addWidget(title)

        # 分隔線
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet("color: #aaa;")
        root.addWidget(line)

        # 瞬時流量
        rate_box = QGroupBox("瞬時流量")
        rate_box.setStyleSheet(
            "QGroupBox { color: #000000; border: 1px solid #aaa; border-radius: 4px; margin-top: 6px; padding-top: 6px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 8px; }"
        )
        rate_layout = QHBoxLayout(rate_box)
        self._rate_lbl = QLabel("0.00")
        self._rate_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._rate_lbl.setFont(QFont("Consolas", 36, QFont.Bold))
        self._rate_lbl.setStyleSheet("color: #000000; letter-spacing: 3px;")
        self._rate_lbl.setMinimumWidth(220)
        unit_lbl = QLabel("L/min")
        unit_lbl.setFont(QFont("Microsoft YaHei", 12))
        unit_lbl.setStyleSheet("color: #000000;")
        unit_lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        rate_layout.addWidget(self._rate_lbl)
        rate_layout.addWidget(unit_lbl)
        root.addWidget(rate_box)

        # 累積流量
        vol_box = QGroupBox("累積流量")
        vol_box.setStyleSheet(
            "QGroupBox { color: #000000; border: 1px solid #aaa; border-radius: 4px; margin-top: 6px; padding-top: 6px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 8px; }"
        )
        vol_layout = QHBoxLayout(vol_box)
        self._vol_lbl = QLabel("00000.00")
        self._vol_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._vol_lbl.setFont(QFont("Consolas", 32, QFont.Bold))
        self._vol_lbl.setStyleSheet("color: #000000; letter-spacing: 2px;")
        self._vol_lbl.setMinimumWidth(220)
        unit_lbl2 = QLabel("L")
        unit_lbl2.setFont(QFont("Microsoft YaHei", 12))
        unit_lbl2.setStyleSheet("color: #000000;")
        unit_lbl2.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        vol_layout.addWidget(self._vol_lbl)
        vol_layout.addWidget(unit_lbl2)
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

        # 控制按鈕列：啟動/停止 + 歸零
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self._toggle_btn = QPushButton("啟動")
        self._toggle_btn.setFixedHeight(44)
        self._toggle_btn.setFont(QFont("Microsoft YaHei", 12, QFont.Bold))
        self._toggle_btn.setStyleSheet(
            "QPushButton { background-color: #e0e0e0; color: #000000; border: 1px solid #aaa; border-radius: 6px; }"
            "QPushButton:hover { background-color: #c8c8c8; }"
            "QPushButton:pressed { background-color: #b0b0b0; }"
        )
        self._toggle_btn.clicked.connect(self._toggle)

        self._reset_btn = QPushButton("歸零")
        self._reset_btn.setFixedHeight(44)
        self._reset_btn.setFixedWidth(90)
        self._reset_btn.setFont(QFont("Microsoft YaHei", 12, QFont.Bold))
        self._reset_btn.setStyleSheet(
            "QPushButton { background-color: #e0e0e0; color: #000000; border: 1px solid #aaa; border-radius: 6px; }"
            "QPushButton:hover { background-color: #c8c8c8; }"
            "QPushButton:pressed { background-color: #b0b0b0; }"
        )
        self._reset_btn.clicked.connect(self._reset)

        btn_row.addWidget(self._toggle_btn)
        btn_row.addWidget(self._reset_btn)
        root.addLayout(btn_row)

    # ------------------------------------------------------------------
    # Logic
    # ------------------------------------------------------------------

    def _toggle(self):
        if self._running:
            self._stop()
        else:
            self._start()

    def _start(self):
        self._running = True
        self._toggle_btn.setText("停止")
        self._toggle_btn.setStyleSheet(
            "QPushButton { background-color: #e0e0e0; color: #000000; border: 1px solid #aaa; border-radius: 6px; }"
            "QPushButton:hover { background-color: #c8c8c8; }"
            "QPushButton:pressed { background-color: #b0b0b0; }"
        )
        self._status_dot.setStyleSheet("color: #000000;")
        self._status_lbl.setText("運行中")
        self._status_lbl.setStyleSheet("color: #000000;")

        self._accum_thread = threading.Thread(
            target=self._accumulate_loop, daemon=True)
        self._accum_thread.start()

    def _stop(self):
        self._running = False
        self._toggle_btn.setText("啟動")
        self._toggle_btn.setStyleSheet(
            "QPushButton { background-color: #e0e0e0; color: #000000; border: 1px solid #aaa; border-radius: 6px; }"
            "QPushButton:hover { background-color: #c8c8c8; }"
            "QPushButton:pressed { background-color: #b0b0b0; }"
        )
        self._status_dot.setStyleSheet("color: #aaa;")
        self._status_lbl.setText("停止")
        self._status_lbl.setStyleSheet("color: #555;")
        with self._lock:
            self._flow_rate = 0.0

    def _accumulate_loop(self):
        """背景執行緒：每 0.1 秒更新瞬時流量並累積總量。"""
        tick = 0.1  # 秒
        target_rate = random.uniform(self.FLOW_RATE_MIN, self.FLOW_RATE_MAX)

        while self._running:
            # 緩慢漂移 target_rate 以模擬真實流量波動
            target_rate += random.uniform(-0.5, 0.5)
            target_rate = max(self.FLOW_RATE_MIN,
                              min(self.FLOW_RATE_MAX, target_rate))

            # 瞬時流量加少量隨機雜訊
            noise = random.gauss(0, 0.3)
            instant = max(0.0, target_rate + noise)

            with self._lock:
                self._flow_rate = instant
                # L/min → L/tick
                self._total_volume += instant * tick / 60.0

            time.sleep(tick)

    def _reset(self):
        with self._lock:
            self._total_volume = 0.0

    def _refresh_display(self):
        with self._lock:
            rate = self._flow_rate
            volume = self._total_volume

        self._rate_lbl.setText(f"{rate:6.2f}")
        self._vol_lbl.setText(f"{volume:08.2f}")


def main():
    app = QApplication(sys.argv)
    app.setFont(QFont("Microsoft YaHei", 9))
    win = RotaryFlowMeterDisplay()
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
