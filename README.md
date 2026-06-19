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

---

# 打包封裝成 exe

## 前置作業

```sh
venv310\Scripts\activate               # 進入虛擬環境
pip install pyinstaller                # 安裝 PyInstaller
```

## 確認 Tesseract 路徑

打包後程式無法使用系統 PATH，需在 `fmcs_ocr.py` 最上方明確指定 Tesseract 執行檔路徑：

```python
import pytesseract
pytesseract.pytesseract.tesseract_cmd = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
```

## 執行打包

```sh
pyinstaller --noconfirm --onedir --windowed ^
  --add-binary "venv310\Lib\site-packages\cv2\cv2*.pyd;cv2" ^
  --hidden-import cv2 ^
  --hidden-import pytesseract ^
  --hidden-import PIL ^
  --hidden-import PyQt5 ^
  --name fmcs_ocr ^
  fmcs_ocr.py
```

| 參數          | 說明                                  |
| ------------- | ------------------------------------- |
| `--onedir`    | 輸出為資料夾（比 `--onefile` 啟動快） |
| `--windowed`  | 不顯示黑色 cmd 視窗                   |
| `--noconfirm` | 覆蓋舊版輸出不詢問                    |

打包完成後輸出在 `dist\fmcs_ocr\` 資料夾。

## 執行檔發佈注意事項

1. 將整個 `dist\fmcs_ocr\` 資料夾複製到目標電腦
2. 目標電腦需安裝 **Tesseract-OCR**（[下載頁面](https://github.com/UB-Mannheim/tesseract/wiki)）
3. 確認 `fmcs_ocr.py` 內的 `tesseract_cmd` 路徑與目標電腦一致
4. 執行 `dist\fmcs_ocr\fmcs_ocr.exe`
