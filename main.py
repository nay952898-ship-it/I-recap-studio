from fastapi import FastAPI, UploadFile, File, HTTPException, Depends, Header, BackgroundTasks
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path
from dotenv import load_dotenv
import os, uuid, sqlite3, json, shutil, subprocess, mimetypes, time, re, requests

load_dotenv()
BASE = Path(os.getenv("DATA_DIR", "./data")).resolve()
BASE.mkdir(parents=True, exist_ok=True)
DB = BASE / "ice.sqlite3"
MAX_BYTES = int(os.getenv("MAX_UPLOAD_MB", "4096")) * 1024 * 1024
TOKEN = os.getenv("ICE_API_TOKEN", "")
app = FastAPI(title="ICE MINI RECAP TOOL API", version="0.1.0")
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

with conn() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS assets (
      id TEXT PRIMARY KEY, kind TEXT NOT NULL, filename TEXT NOT NULL,
      path TEXT NOT NULL, size INTEGER NOT NULL, metadata TEXT NOT NULL,
      created REAL NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS jobs (
      id TEXT PRIMARY KEY, video_id TEXT NOT NULL, script TEXT NOT NULL,
      srt TEXT NOT NULL DEFAULT '', audio_path TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'draft', progress INTEGER NOT NULL DEFAULT 0,
      error TEXT NOT NULL DEFAULT '', output_path TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL, updated REAL NOT NULL)""")

def auth(authorization: str | None = Header(default=None)):
    if not TOKEN:
        raise HTTPException(503, "ဆာဗာတွင် ICE_API_TOKEN မသတ်မှတ်ရသေးပါ")
    if authorization != f"Bearer {TOKEN}":
        raise HTTPException(401, "အတည်ပြုခွင့်မရှိပါ")

def asset(aid):
    with conn() as c:
        row = c.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone()
    if not row: raise HTTPException(404, "ဖိုင်မတွေ့ပါ")
    return dict(row)

def job(jid):
    with conn() as c:
        row = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row: raise HTTPException(404, "အလုပ်မတွေ့ပါ")
    return dict(row)

def update_job(jid, **kw):
    kw["updated"] = time.time()
    with conn() as c:
        c.execute("UPDATE jobs SET " + ",".join(f"{k}=?" for k in kw) + " WHERE id=?",
                  (*kw.values(), jid))

def run(cmd, timeout=None):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout or "လုပ်ဆောင်မှု မအောင်မြင်ပါ")[-1800:])
    return p.stdout

def probe(path):
    raw = run(["ffprobe","-v","error","-show_format","-show_streams","-of","json",str(path)])
    d = json.loads(raw); v = next((x for x in d["streams"] if x.get("codec_type")=="video"), {})
    return {"duration": float(d.get("format",{}).get("duration",0) or 0),
            "width": v.get("width"), "height": v.get("height"),
            "format": d.get("format",{}).get("format_name","unknown")}

async def save_upload(file: UploadFile, folder: str, allowed: set[str]):
    name = Path(file.filename or "upload").name
    ext = Path(name).suffix.lower()
    if ext not in allowed: raise HTTPException(400, "ဤဖိုင်အမျိုးအစားကို မပံ့ပိုးပါ")
    aid = uuid.uuid4().hex
    destdir = BASE / folder; destdir.mkdir(exist_ok=True)
    dest = destdir / f"{aid}{ext}"
    size = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024*1024)
                if not chunk: break
                size += len(chunk)
                if size > MAX_BYTES: raise HTTPException(413, "ဖိုင်အရွယ်အစား ကန့်သတ်ချက်ကျော်နေပါသည်")
                out.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True); raise
    return aid, name, dest, size

@app.get("/", response_class=HTMLResponse)
def home():
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")

@app.get("/api/health")
def health():
    return {"ok": True, "ffmpeg": shutil.which("ffmpeg") is not None,
            "ffprobe": shutil.which("ffprobe") is not None,
            "piper": bool(os.getenv("PIPER_VOICE"))}

@app.post("/api/videos", dependencies=[Depends(auth)])
async def upload_video(file: UploadFile = File(...)):
    aid, name, path, size = await save_upload(file, "videos", {".mp4",".mov",".mkv",".m4v",".webm",".avi"})
    try: meta = probe(path)
    except Exception as e:
        path.unlink(missing_ok=True); raise HTTPException(400, f"ဗီဒီယိုဖတ်မရပါ: {str(e)}")
    with conn() as c:
        c.execute("INSERT INTO assets VALUES (?,?,?,?,?,?,?)",
          (aid,"video",name,str(path),size,json.dumps(meta),time.time()))
    return {"id":aid,"filename":name,"size":size,**meta}

@app.post("/api/watermarks", dependencies=[Depends(auth)])
async def upload_watermark(file: UploadFile = File(...)):
    aid, name, path, size = await save_upload(file, "watermarks", {".png",".jpg",".jpeg"})
    with conn() as c:
        c.execute("INSERT INTO assets VALUES (?,?,?,?,?,?,?)",
          (aid,"watermark",name,str(path),size,"{}",time.time()))
    return {"id":aid,"filename":name,"size":size}

class JobCreate(BaseModel):
    video_id: str
    script: str = ""
class ScriptBody(BaseModel):
    script: str
class TranslateBody(BaseModel):
    target: str = "my"
class SrtBody(BaseModel):
    srt: str
class SubtitleGen(BaseModel):
    duration: float | None = None
class ExportBody(BaseModel):
    watermark_id: str | None = None
    corner: str = "bottom-right"
    size: int = 18
    opacity: int = 75

@app.post("/api/jobs", dependencies=[Depends(auth)])
def create_job(body: JobCreate):
    v = asset(body.video_id)
    if v["kind"] != "video": raise HTTPException(400,"ဗီဒီယိုဖိုင် မဟုတ်ပါ")
    jid=uuid.uuid4().hex; now=time.time()
    with conn() as c:
        c.execute("INSERT INTO jobs(id,video_id,script,status,created,updated) VALUES(?,?,?,?,?,?)",
                  (jid,body.video_id,body.script,"draft",now,now))
    return {"id":jid,"status":"draft"}

@app.get("/api/jobs/{jid}", dependencies=[Depends(auth)])
def get_job(jid: str):
    j=job(jid)
    v=asset(j["video_id"])
    return {"id":jid,"status":j["status"],"progress":j["progress"],"error":j["error"],
            "script":j["script"],"has_audio":bool(j["audio_path"]),"has_subtitles":bool(j["srt"]),
            "output_ready":bool(j["output_path"] and Path(j["output_path"]).exists()),
            "video":{"filename":v["filename"],**json.loads(v["metadata"])}}

@app.put("/api/jobs/{jid}/script", dependencies=[Depends(auth)])
def set_script(jid: str, body: ScriptBody):
    job(jid); update_job(jid,script=body.script,status="draft",error="")
    return {"ok":True}

@app.post("/api/jobs/{jid}/translate", dependencies=[Depends(auth)])
def translate(jid: str, body: TranslateBody):
    j=job(jid); url=os.getenv("TRANSLATE_URL","").strip()
    if not url: raise HTTPException(503,"ဘာသာပြန် API မချိတ်ဆက်ရသေးပါ။ TRANSLATE_URL သတ်မှတ်ပါ")
    payload={"q":j["script"],"source":"auto","target":body.target,"format":"text"}
    key=os.getenv("TRANSLATE_API_KEY","")
    if key: payload["api_key"]=key
    try:
        r=requests.post(url.rstrip("/")+"/translate",data=payload,timeout=90); r.raise_for_status()
        translated=r.json().get("translatedText")
        if not translated: raise ValueError("ဘာသာပြန်စာ မရရှိပါ")
    except Exception as e: raise HTTPException(502,f"ဘာသာပြန်မအောင်မြင်ပါ: {e}")
    update_job(jid,script=translated)
    return {"script":translated}

@app.post("/api/jobs/{jid}/narration", dependencies=[Depends(auth)])
async def upload_narration(jid: str, file: UploadFile = File(...)):
    job(jid)
    aid,name,path,size=await save_upload(file,"audio",{".mp3",".wav",".m4a",".aac",".ogg",".flac"})
    update_job(jid,audio_path=str(path),status="draft",error="")
    return {"filename":name,"size":size,"ok":True}

@app.post("/api/jobs/{jid}/narration/generate", dependencies=[Depends(auth)])
def generate_narration(jid: str):
    j=job(jid); voice=os.getenv("PIPER_VOICE",""); binary=os.getenv("PIPER_BIN","piper")
    if not voice: raise HTTPException(503,"Piper မြန်မာအသံမသတ်မှတ်ရသေးပါ။ PIPER_VOICE ထည့်ပါ သို့မဟုတ် အသံဖိုင်တင်ပါ")
    if not j["script"].strip(): raise HTTPException(400,"ဇာတ်လမ်းစာသား အရင်ထည့်ပါ")
    out=BASE/"audio"/f"{jid}.wav"; out.parent.mkdir(exist_ok=True)
    try:
        subprocess.run([binary,"--model",voice,"--output_file",str(out)],input=j["script"],text=True,capture_output=True,check=True,timeout=600)
    except Exception as e: raise HTTPException(502,f"အသံထုတ်မရပါ: {e}")
    update_job(jid,audio_path=str(out))
    return {"ok":True,"filename":out.name}

def stamp(sec):
    ms=max(0,int(sec*1000)); h=ms//3600000; ms%=3600000
    m=ms//60000; ms%=60000; s=ms//1000; ms%=1000
    return f"{h:02}:{m:02}:{s:02},{ms:03}"

@app.post("/api/jobs/{jid}/subtitles/generate", dependencies=[Depends(auth)])
def gen_srt(jid: str, body: SubtitleGen):
    j=job(jid); v=asset(j["video_id"]); duration=body.duration or json.loads(v["metadata"]).get("duration",0)
    if duration <= 0: raise HTTPException(400,"ဗီဒီယိုကြာချိန် မသိနိုင်ပါ")
    text=j["script"].strip()
    if not text: raise HTTPException(400,"ဇာတ်လမ်းစာသား အရင်ထည့်ပါ")
    # First-pass phrase timing. Review and edit before final export.
    chunks=re.split(r'(?<=[။!?])\s*|\n+',text)
    chunks=[x.strip() for x in chunks if x.strip()]
    if not chunks: chunks=[text]
    weights=[max(1,len(x)) for x in chunks]; total=sum(weights); cursor=0; rows=[]
    for i,(chunk,w) in enumerate(zip(chunks,weights),1):
        start=duration*cursor/total; cursor+=w; end=duration*cursor/total
        rows += [str(i),f"{stamp(start)} --> {stamp(end)}",chunk,""]
    srt="\n".join(rows)
    update_job(jid,srt=srt)
    return {"srt":srt,"note":"အချိန်ကို စာလုံးအရှည်အလိုက် ခန့်မှန်းထားသည်။ မထုတ်မီ ပြင်ဆင်ပါ။"}

@app.put("/api/jobs/{jid}/subtitles", dependencies=[Depends(auth)])
def save_srt(jid: str, body: SrtBody):
    job(jid); update_job(jid,srt=body.srt)
    return {"ok":True}

@app.get("/api/jobs/{jid}/subtitles.srt", dependencies=[Depends(auth)])
def download_srt(jid: str):
    j=job(jid)
    if not j["srt"]: raise HTTPException(404,"စာတန်းထိုး မရှိသေးပါ")
    p=BASE/"subs"/f"{jid}.srt"; p.parent.mkdir(exist_ok=True); p.write_text(j["srt"],encoding="utf-8-sig")
    return FileResponse(p,media_type="application/x-subrip",filename=f"{jid}.srt")

def render(jid, body: ExportBody):
    j=job(jid); v=asset(j["video_id"]); src=Path(v["path"])
    if not j["audio_path"] or not Path(j["audio_path"]).exists(): raise RuntimeError("မြန်မာအသံဖိုင် မရှိသေးပါ")
    if not j["srt"].strip(): raise RuntimeError("စာတန်းထိုး မရှိသေးပါ")
    outdir=BASE/"outputs"; outdir.mkdir(exist_ok=True); out=outdir/f"{jid}.mp4"
    subdir=BASE/"subs"; subdir.mkdir(exist_ok=True); srt=subdir/f"{jid}.srt"
    srt.write_text(j["srt"],encoding="utf-8-sig")
    audio=Path(j["audio_path"])
    fonts="/usr/share/fonts/truetype/noto"
    style=f"FontName=Noto Sans Myanmar,FontSize=22,Outline=2,Shadow=1,MarginV=35"
    srt_filter=str(srt).replace("\\","/").replace(":","\\:")
    filters=[f"subtitles='{srt_filter}':force_style='{style}'"]
    inputs=["-i",str(src),"-i",str(audio)]
    if body.watermark_id:
        w=asset(body.watermark_id)
        if w["kind"]!="watermark": raise RuntimeError("Watermark ဖိုင် မမှန်ပါ")
        inputs += ["-i",w["path"]]
        positions={"top-left":"24:24","top-right":"main_w-overlay_w-24:24",
                   "bottom-left":"24:main_h-overlay_h-24","bottom-right":"main_w-overlay_w-24:main_h-overlay_h-24"}
        pos=positions.get(body.corner,"main_w-overlay_w-24:main_h-overlay_h-24")
        scale=max(5,min(50,int(body.size)))
        opacity=max(5,min(100,int(body.opacity)))/100
        filters.append(f"[2:v]scale=iw*{scale}/100:-1,format=rgba,colorchannelmixer=aa={opacity}[wm]")
        filters.append(f"[0:v][wm]overlay={pos}[base]")
        filters.append("[base]"+filters.pop(0)+"[vout]")
        vf=";".join(filters)
        cmd=["ffmpeg","-y",*inputs,"-filter_complex",vf,"-map","[vout]","-map","1:a:0",
             "-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-b:a","192k",
             "-shortest","-movflags","+faststart",str(out)]
    else:
        cmd=["ffmpeg","-y",*inputs,"-vf",filters[0],"-map","0:v:0","-map","1:a:0",
             "-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-b:a","192k",
             "-shortest","-movflags","+faststart",str(out)]
    run(cmd,timeout=24*3600)
    return out

@app.post("/api/jobs/{jid}/export", dependencies=[Depends(auth)])
def export(jid: str, body: ExportBody, background: BackgroundTasks):
    j=job(jid)
    if j["status"]=="processing": raise HTTPException(409,"လုပ်ဆောင်နေဆဲဖြစ်သည်")
    update_job(jid,status="processing",progress=5,error="",output_path="")
    def task():
        try:
            update_job(jid,progress=20)
            out=render(jid,body)
            update_job(jid,status="completed",progress=100,output_path=str(out),error="")
        except Exception as e:
            update_job(jid,status="error",progress=0,error=str(e))
    background.add_task(task)
    return {"ok":True,"status":"processing"}

@app.get("/api/jobs/{jid}/download", dependencies=[Depends(auth)])
def download_video(jid: str):
    j=job(jid); p=Path(j["output_path"]) if j["output_path"] else None
    if not p or not p.exists(): raise HTTPException(409,"ဗီဒီယို အဆင်သင့်မဖြစ်သေးပါ")
    return FileResponse(p,media_type="video/mp4",filename="ICE-MINI-RECAP.mp4")
