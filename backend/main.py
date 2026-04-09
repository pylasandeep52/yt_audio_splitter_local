"""
YouTube Audio Downloader & Splitter - FastAPI Backend
Run: uvicorn main:app --host 0.0.0.0 --port 8000 --reload
"""

import os
import uuid
import shutil
import asyncio
import traceback
from pathlib import Path
from typing import Optional, List

import pandas as pd
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="YT Audio Splitter", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Directories ────────────────────────────────────────────────────────────────
BASE_DIR     = Path(__file__).parent
UPLOAD_DIR   = BASE_DIR / "uploads"
OUTPUT_DIR   = BASE_DIR / "outputs"
TEMP_DIR     = BASE_DIR / "temp"

for d in [UPLOAD_DIR, OUTPUT_DIR, TEMP_DIR]:
    d.mkdir(parents=True, exist_ok=True)

# ── In-memory job store ───────────────────────────────────────────────────────
jobs: dict = {}   # job_id -> { status, progress, logs, result_file, error }


# ══════════════════════════════════════════════════════════════════════════════
#  HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def read_spreadsheet(path: str) -> pd.DataFrame:
    """Read .xlsx or .csv into a DataFrame."""
    p = path.lower()
    if p.endswith(".xlsx") or p.endswith(".xls"):
        return pd.read_excel(path)
    return pd.read_csv(path)


def detect_link_column(df: pd.DataFrame) -> Optional[str]:
    """Auto-detect which column contains YouTube URLs."""
    for col in df.columns:
        sample = df[col].dropna().astype(str)
        if sample.str.contains("youtube.com|youtu.be", case=False, regex=True).any():
            return col
    return None


def sanitize_filename(name: str) -> str:
    """Remove characters unsafe for filenames."""
    import re
    return re.sub(r'[\\/*?:"<>|]', "_", name)[:80]


# ══════════════════════════════════════════════════════════════════════════════
#  CORE PROCESSING  (runs in a thread-pool so it doesn't block the event loop)
# ══════════════════════════════════════════════════════════════════════════════

def process_job(
    job_id: str,
    spreadsheet_path: str,
    link_column: str,
    row_start: Optional[int],       # 1-based, inclusive
    row_end: Optional[int],         # 1-based, inclusive
    sample_rate: int,               # 16000 or 48000
    output_format: str,             # wav | mp3 | flac | ogg
    split_seconds: int,             # default 10
    save_mode: str,                 # "new_csv" | "same_csv"
    output_dir: str,
):
    import yt_dlp
    from pydub import AudioSegment

    log = jobs[job_id]["logs"]

    def emit(msg: str):
        log.append(msg)
        print(f"[{job_id[:8]}] {msg}")

    def set_progress(p: int):
        jobs[job_id]["progress"] = p

    try:
        # ── 1. Load spreadsheet ───────────────────────────────────────────────
        df = read_spreadsheet(spreadsheet_path)
        emit(f"Loaded spreadsheet: {len(df)} total rows, columns: {list(df.columns)}")

        # ── 2. Slice rows (user-chosen range) ────────────────────────────────
        r_start = (row_start - 1) if row_start else 0          # convert to 0-based
        r_end   = row_end          if row_end   else len(df)   # exclusive
        df_slice = df.iloc[r_start:r_end].reset_index(drop=True)
        emit(f"Processing rows {r_start+1}–{r_end} ({len(df_slice)} links)")

        # ── 3. Validate link column ───────────────────────────────────────────
        if link_column not in df_slice.columns:
            raise ValueError(f"Column '{link_column}' not found in spreadsheet.")

        links: List[str] = df_slice[link_column].dropna().astype(str).tolist()
        total = len(links)
        if total == 0:
            raise ValueError("No links found in the selected range.")

        # ── 4. Prepare output folder ──────────────────────────────────────────
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)

        # ── 5. Track results for CSV output ──────────────────────────────────
        # Each row in result_rows = one 10-sec clip
        result_rows: List[dict] = []

        ydl_opts_base = {
            "format"          : "bestaudio/best",
            "quiet"           : True,
            "no_warnings"     : True,
            "outtmpl"         : str(TEMP_DIR / f"{job_id}_%(id)s.%(ext)s"),
            "postprocessors"  : [{
                "key"           : "FFmpegExtractAudio",
                "preferredcodec": "wav",
            }],
        }

        for idx, url in enumerate(links):
            url = url.strip()
            emit(f"[{idx+1}/{total}] Downloading: {url}")
            set_progress(int((idx / total) * 80))

            # ── Download ────────────────────────────────────────────────────
            try:
                with yt_dlp.YoutubeDL(ydl_opts_base) as ydl:
                    info   = ydl.extract_info(url, download=True)
                    vid_id = info.get("id", f"video_{idx}")
                    title  = sanitize_filename(info.get("title", vid_id))
            except Exception as e:
                emit(f"  ✗ Download failed: {e}")
                result_rows.append({
                    "original_url"  : url,
                    "clip_index"    : None,
                    "clip_filename" : None,
                    "start_sec"     : None,
                    "end_sec"       : None,
                    "sample_rate_hz": sample_rate,
                    "format"        : output_format,
                    "status"        : f"FAILED: {e}",
                })
                continue

            # Find the downloaded wav
            wav_candidates = list(TEMP_DIR.glob(f"{job_id}_{vid_id}*.wav"))
            if not wav_candidates:
                emit(f"  ✗ No WAV found after download for {vid_id}")
                continue
            raw_wav = wav_candidates[0]

            # ── Load & resample ─────────────────────────────────────────────
            emit(f"  ↳ Resampling to {sample_rate} Hz …")
            try:
                audio = AudioSegment.from_wav(str(raw_wav))
                audio = audio.set_frame_rate(sample_rate).set_channels(1)
            except Exception as e:
                emit(f"  ✗ Audio processing failed: {e}")
                raw_wav.unlink(missing_ok=True)
                continue

            duration_ms    = len(audio)
            split_ms       = split_seconds * 1000
            num_clips      = max(1, (duration_ms + split_ms - 1) // split_ms)  # ceil

            emit(f"  ↳ Duration {duration_ms/1000:.1f}s → {num_clips} clip(s) of {split_seconds}s")

            # ── Split & save ────────────────────────────────────────────────
            for clip_idx in range(num_clips):
                start_ms = clip_idx * split_ms
                end_ms   = min(start_ms + split_ms, duration_ms)
                clip     = audio[start_ms:end_ms]

                clip_name = f"{title}_clip{clip_idx+1:03d}.{output_format}"
                clip_path = out_path / clip_name

                export_kwargs = {"format": output_format}
                if output_format == "wav":
                    export_kwargs["parameters"] = ["-ar", str(sample_rate)]

                clip.export(str(clip_path), **export_kwargs)
                emit(f"    ✓ Saved: {clip_name}  ({(end_ms-start_ms)/1000:.1f}s)")

                result_rows.append({
                    "original_url"  : url,
                    "clip_index"    : clip_idx + 1,
                    "clip_filename" : clip_name,
                    "start_sec"     : round(start_ms / 1000, 2),
                    "end_sec"       : round(end_ms   / 1000, 2),
                    "sample_rate_hz": sample_rate,
                    "format"        : output_format,
                    "status"        : "OK",
                })

            raw_wav.unlink(missing_ok=True)   # clean up temp file

        # ── 6. Build result spreadsheet ───────────────────────────────────────
        set_progress(90)
        result_df = pd.DataFrame(result_rows)

        if save_mode == "same_csv":
            # Merge back into original DataFrame on original_url
            merged = df.copy()
            # One row per clip: explode result rows per original row
            merged = merged.rename(columns={link_column: "original_url"})
            final_df = merged.merge(result_df, on="original_url", how="left")
        else:
            final_df = result_df

        # Save as xlsx (always, so clips are clearly tabulated)
        out_file = out_path / f"result_{job_id[:8]}.xlsx"
        final_df.to_excel(str(out_file), index=False)
        emit(f"Result spreadsheet saved: {out_file.name}")

        # ── 7. Zip the audio clips + spreadsheet ─────────────────────────────
        set_progress(95)
        zip_path = OUTPUT_DIR / f"{job_id}.zip"
        shutil.make_archive(str(zip_path.with_suffix("")), "zip", str(out_path))
        emit(f"Archive created: {zip_path.name}")

        jobs[job_id]["status"]      = "done"
        jobs[job_id]["result_file"] = str(zip_path)
        jobs[job_id]["stats"] = {
            "total_links"   : total,
            "total_clips"   : len([r for r in result_rows if r["status"] == "OK"]),
            "failed"        : len([r for r in result_rows if "FAILED" in str(r["status"])]),
        }
        set_progress(100)
        emit("✅ All done!")

    except Exception:
        err = traceback.format_exc()
        emit(f"❌ Fatal error:\n{err}")
        jobs[job_id]["status"] = "error"
        jobs[job_id]["error"]  = err
    finally:
        # Clean up temp job files
        for f in TEMP_DIR.glob(f"{job_id}_*"):
            f.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════════════════════
#  API ROUTES
# ══════════════════════════════════════════════════════════════════════════════

@app.post("/api/preview")
async def preview_file(file: UploadFile = File(...)):
    """Upload spreadsheet and return columns + row count for UI."""
    suffix = Path(file.filename).suffix.lower()
    if suffix not in (".xlsx", ".xls", ".csv"):
        raise HTTPException(400, "Only .xlsx, .xls, .csv supported")

    tmp = UPLOAD_DIR / f"preview_{uuid.uuid4()}{suffix}"
    try:
        with open(tmp, "wb") as f:
            shutil.copyfileobj(file.file, f)

        df = read_spreadsheet(str(tmp))
        auto_col = detect_link_column(df)

        return {
            "columns"    : list(df.columns),
            "total_rows" : len(df),
            "auto_link_column": auto_col,
            "preview"    : df.head(5).fillna("").to_dict(orient="records"),
            "tmp_path"   : str(tmp),   # reuse in /process so user doesn't re-upload
        }
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise HTTPException(500, str(e))


@app.post("/api/process")
async def start_process(
    background_tasks: BackgroundTasks,
    tmp_path     : str  = Form(...),
    link_column  : str  = Form(...),
    row_start    : Optional[int]  = Form(None),
    row_end      : Optional[int]  = Form(None),
    sample_rate  : int  = Form(16000),
    output_format: str  = Form("wav"),
    split_seconds: int  = Form(10),
    save_mode    : str  = Form("new_csv"),
):
    if not Path(tmp_path).exists():
        raise HTTPException(400, "Spreadsheet file not found. Please re-upload.")

    if output_format not in ("wav", "mp3", "flac", "ogg"):
        raise HTTPException(400, "Invalid output format.")

    if sample_rate not in (16000, 48000):
        raise HTTPException(400, "sample_rate must be 16000 or 48000.")

    job_id   = str(uuid.uuid4())
    job_out  = OUTPUT_DIR / job_id
    job_out.mkdir(parents=True, exist_ok=True)

    jobs[job_id] = {
        "status"     : "running",
        "progress"   : 0,
        "logs"       : [],
        "result_file": None,
        "error"      : None,
    }

    background_tasks.add_task(
        process_job,
        job_id       = job_id,
        spreadsheet_path = tmp_path,
        link_column  = link_column,
        row_start    = row_start,
        row_end      = row_end,
        sample_rate  = sample_rate,
        output_format= output_format,
        split_seconds= split_seconds,
        save_mode    = save_mode,
        output_dir   = str(job_out),
    )

    return {"job_id": job_id}


@app.get("/api/status/{job_id}")
async def get_status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "Job not found")
    j = jobs[job_id]
    return {
        "status"  : j["status"],
        "progress": j["progress"],
        "logs"    : j["logs"],
        "error"   : j["error"],
        "stats"   : j.get("stats"),
    }


@app.get("/api/download/{job_id}")
async def download_result(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "Job not found")
    result = jobs[job_id].get("result_file")
    if not result or not Path(result).exists():
        raise HTTPException(404, "Result not ready yet")
    return FileResponse(
        result,
        media_type="application/zip",
        filename=f"yt_audio_{job_id[:8]}.zip",
    )


@app.get("/health")
async def health():
    return {"status": "ok"}