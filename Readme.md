# YT Audio Splitter — Setup & Run Guide

## What it does
- Upload a `.xlsx` / `.xls` / `.csv` with YouTube links
- Choose which column has links, and optionally a row range
- Downloads audio from each link, splits into N-second clips (default 10s)
- Resamples to 16 kHz or 48 kHz
- Saves as WAV / MP3 / FLAC / OGG
- Outputs a ZIP containing all audio clips + a results spreadsheet

---

## Prerequisites

### 1. Python 3.9+
```bash
python --version
```

### 2. FFmpeg (required by pydub + yt-dlp)
```bash
# Ubuntu/Debian
sudo apt install ffmpeg

# macOS
brew install ffmpeg

# Windows → Download from https://ffmpeg.org/download.html and add to PATH
```

### 3. Python dependencies
```bash
cd backend
pip install -r requirements.txt
```

---

## Run

### Backend
```bash
cd backend
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

### Frontend
Open `frontend/index.html` directly in your browser.
*(No build step needed — it's a plain HTML file)*

> Make sure the backend is running on `http://localhost:8000` before using the frontend.

---

## Usage

1. **Upload** your Excel/CSV file
2. The app auto-detects the YouTube link column — confirm or change it
3. Set optional **row range** (e.g. rows 1–5) or leave blank for all
4. Choose **split duration** (default 10 seconds per clip)
5. Choose **sample rate** (16 kHz for speech/STT, 48 kHz for music)
6. Choose **output format** (WAV recommended for ML pipelines)
7. Choose **results spreadsheet** mode:
   - *New file* → clean table of clips only
   - *Merge into original* → adds clip columns alongside your original rows
8. Click **Start Processing**
9. Watch live logs and progress bar
10. Download the ZIP when done

---

## Output ZIP Contents

```
yt_audio_<job_id>.zip
├── VideoTitle_clip001.wav        ← first 10-sec clip
├── VideoTitle_clip002.wav        ← second 10-sec clip
├── VideoTitle_clip003.wav        ← ...
├── AnotherVideo_clip001.wav
├── ...
└── result_<job_id>.xlsx          ← spreadsheet with all clip metadata
```

### Result Spreadsheet Columns
| Column | Description |
|---|---|
| original_url | Source YouTube link |
| clip_index | Clip number (1-based) |
| clip_filename | Saved filename |
| start_sec | Clip start time in seconds |
| end_sec | Clip end time in seconds |
| sample_rate_hz | Target sample rate |
| format | Output format |
| status | OK or FAILED: <reason> |

---

## Notes
- YouTube Shorts are fully supported
- Last clip may be shorter than the split duration (remainder)
- All clips are converted to **mono** (single channel) for ML compatibility
- Temp files are auto-cleaned after each job
- Failed links are logged and noted in the spreadsheet — they don't stop the job

---

## Project Structure
```
yt_audio_tool/
├── backend/
│   ├── main.py             ← FastAPI app
│   ├── requirements.txt
│   ├── uploads/            ← auto-created: temp uploaded files
│   ├── outputs/            ← auto-created: result ZIPs
│   └── temp/               ← auto-created: intermediate audio files
└── frontend/
    └── index.html          ← open directly in browser
```