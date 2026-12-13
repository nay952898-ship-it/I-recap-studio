# ICE MINI RECAP TOOL

Private, single-owner Burmese movie-recap production MVP. FastAPI + FFmpeg + SQLite + vanilla HTML/CSS/JS.

## Included and real
- Private bearer-token API authentication (all `/api/*` endpoints).
- Upload source video and PNG/JPG watermark; upload progress in browser.
- Video metadata via `ffprobe`.
- Burmese recap/script editor.
- Optional translation through a self-hosted LibreTranslate-compatible endpoint.
- Optional Burmese TTS through a locally installed Piper voice.
- Audio upload fallback (works without a TTS provider).
- SRT generation/editing/export.
- MP4 rendering with narration, subtitles and watermark using FFmpeg.
- Persistent job metadata and files under `DATA_DIR`.

## Requirements
- Python 3.11+
- FFmpeg and ffprobe on PATH
- For generated speech: Piper installed and `PIPER_VOICE` pointing to a Burmese-compatible `.onnx` voice. If no suitable Burmese voice is installed, upload a Burmese narration audio file instead.
- Optional translation: set `TRANSLATE_URL` to a trusted LibreTranslate-compatible server. Translation quality and Burmese support depend on that server/model.

## Run locally
```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Set a long random ICE_API_TOKEN in .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
Open `http://localhost:8000`. The UI asks for the API token on first use.

## Docker
```bash
docker compose up --build
```
Set `ICE_API_TOKEN` in the environment before starting. Mount a persistent volume at `/data`.
For large uploads, also configure the reverse proxy's request-body limit and timeout.

## API authentication
Send `Authorization: Bearer YOUR_ICE_API_TOKEN` on every `/api/*` request. Never put provider keys in frontend code. The app is intended for a trusted private network or localhost; put it behind HTTPS and a VPN/reverse proxy before exposing it to the internet.

## API endpoints
- `POST /api/videos` multipart `file`: upload source video; returns id, filename, size, duration, dimensions.
- `POST /api/watermarks` multipart `file`: upload PNG/JPG watermark.
- `POST /api/jobs` JSON `{ "video_id": "...", "script": "..." }`: create private recap job.
- `GET /api/jobs/{job_id}`: status and available output metadata.
- `PUT /api/jobs/{job_id}/script` JSON `{ "script": "..." }`.
- `POST /api/jobs/{job_id}/translate` JSON `{ "target": "my" }`: optional LibreTranslate translation.
- `POST /api/jobs/{job_id}/narration` multipart `file`: upload narration audio.
- `POST /api/jobs/{job_id}/narration/generate` JSON `{}`: local Piper TTS, if configured.
- `POST /api/jobs/{job_id}/subtitles/generate` JSON `{ "duration": 120 }`: create editable SRT from script and audio/video duration.
- `PUT /api/jobs/{job_id}/subtitles` JSON `{ "srt": "..." }`: save edited SRT.
- `GET /api/jobs/{job_id}/subtitles.srt`: download SRT.
- `POST /api/jobs/{job_id}/export` JSON `{ "watermark_id": "...", "corner": "bottom-right", "size": 18, "opacity": 75 }`: render MP4.
- `GET /api/jobs/{job_id}/download`: download completed MP4.

## Important limitations
This MVP does not scrape or bypass streaming/DRM. Upload only video you own or are legally authorized to process. Subtitle timing is a first-pass evenly distributed alignment, not speech recognition or word-level forced alignment; edit the SRT before export. FFmpeg rendering can be CPU- and disk-intensive. MKV/MOV support depends on the codecs inside the container. ChatGPT is **not connected** to these endpoints yet; the API is documented for a future authenticated connector. No generated video/audio is claimed until a real server processes it.
