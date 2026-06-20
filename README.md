# 虛擬環境

```sh
py -0p                                 # 查看電腦裡Python所有版本
py -3.10 -m venv venv310               # 現有的 Python 版本Python 3.10建立環境
venv310\Scripts\activate               # 進入虛擬環境
deactivate                             # 關閉虛擬環境
python -m pip install --upgrade pip    # 升級pip
pip install -r requirements.txt        # 安裝txt裡面的所有套件
```

# fmcs_ocr

AOI引用opencv相關技術
使用 Google Tesseract OCR
gui使用pyqt5

影像輸入來源

- 影像開啟進度條
- USB Webcam
  - 關閉串流時關閉攝影機
- ipcam
  - 支援http影像串流
    - 使用者可輸入帳號、密碼
  - 支援rtsp影像串流

框選辨識區域

- 框選後可自由移動框選區域
- 自動儲存框選後的區域
- 預設系統定義框選區域名稱
- 可自行定義框選區域名稱

- 指針型表類
  - 依照指針不同刻度使用者可自行校準調整參數值
- 碼表型表類
  - 判斷數字0-9

可調整時間排程紀錄數值

將最後辨識文字結果save csv檔

- 預設存檔路徑為ocr_log
- 可選擇儲存路徑
  - 紀錄儲存路徑下次所有csv都存放到此位置

# Mock

## Code_table.py

模擬旋轉式流量計
啟動+停止+歸零開關
黑字白底
