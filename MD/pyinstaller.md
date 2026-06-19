# 打包封裝成 exe

## 前置作業

```sh
venv310\Scripts\activate               # 進入虛擬環境
pip install pyinstaller                # 安裝 PyInstaller
```

## 執行打包

**PowerShell（建議）** — 續行符為反引號 `` ` ``：

```powershell
pyinstaller --noconfirm --onedir --windowed `
  --add-binary "venv310\Lib\site-packages\cv2\cv2*.pyd;cv2" `
  --hidden-import cv2 `
  --hidden-import pytesseract `
  --hidden-import PIL `
  --hidden-import PyQt5 `
  --name fmcs_ocr `
  fmcs_ocr.py
```

**cmd.exe** — 續行符為 `^`：

```bat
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

## Tesseract-OCR 引用說明（打包 exe 的關鍵）

`pytesseract` 只是 **Python 包裝器**，OCR 實際由外部程式 `tesseract.exe` 執行。  
PyInstaller 只能封裝 Python 套件，**無法**自動打包 Tesseract 本體，因此需要額外處理。

程式啟動時會依以下順序自動尋找 `tesseract.exe`：

1. exe 同層目錄下的 `Tesseract-OCR\tesseract.exe`（隨程式附帶）
2. `C:\Program Files\Tesseract-OCR\tesseract.exe`（系統安裝預設路徑）
3. `C:\Program Files (x86)\Tesseract-OCR\tesseract.exe`
4. 系統 PATH 環境變數（由 pytesseract 預設行為處理）

---

### 方法一：目標電腦安裝 Tesseract（推薦）

1. 下載安裝 [Tesseract-OCR for Windows](https://github.com/UB-Mannheim/tesseract/wiki)
   - 預設安裝至 `C:\Program Files\Tesseract-OCR\`
   - 安裝時勾選 **Add to system PATH** 可讓 pytesseract 自動偵測
2. 程式會自動偵測上述路徑，**不需手動修改程式碼**

### 方法二：隨 exe 一起發佈 Tesseract 資料夾（離線部署）

1. 將整個 Tesseract 安裝目錄複製至 `dist\fmcs_ocr\Tesseract-OCR\`：

   ```
   dist\
   └── fmcs_ocr\
       ├── fmcs_ocr.exe
       ├── Tesseract-OCR\          ← 貼上整個 Tesseract 安裝資料夾
       │   ├── tesseract.exe
       │   ├── tessdata\
       │   │   └── eng.traineddata （需要哪個語言就帶哪個）
       │   └── ...
       └── ...
   ```

2. 程式啟動時會優先找到 `Tesseract-OCR\tesseract.exe`，自動套用

> **注意**：tessdata 語言檔必須包含辨識所需語言（本專案使用英數字，`eng.traineddata` 即可）

---

## 執行檔發佈注意事項

1. 將整個 `dist\fmcs_ocr\` 資料夾複製到目標電腦
2. 確認目標電腦可找到 `tesseract.exe`（方法一或方法二擇一）
3. 執行 `dist\fmcs_ocr\fmcs_ocr.exe`
