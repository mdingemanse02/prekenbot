import functools, json, os, re, sqlite3, subprocess, threading, time, traceback, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yt_dlp

PLAYLIST = os.environ.get("PLAYLIST", "https://www.youtube.com/playlist?list=PLdwFs-_0GKSG6Yxw0eGpluUo7-wUpsqKR")
YEAR = os.environ.get("YEAR", "2026")
DATA = Path(os.environ.get("DATA", "/data"))
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "https://ollama.com")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "deepseek-v4.1-flash")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "large-v3")
STEPS = ["Downloaden", "Transcriberen", "Analyseren", "Knippen", "Opslaan"]

for d in ("audio", "transcripts", "preken", "models"):
    (DATA / d).mkdir(parents=True, exist_ok=True)

running = threading.Event()  # start = set, pauze = clear
status = "Gepauzeerd, druk op Start"
live = {}  # video_id -> {"dl": %, "step": index in STEPS, "proc": %}


def db():
    c = sqlite3.connect(DATA / "preken.db")
    c.row_factory = sqlite3.Row
    return c


with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS preken(
        video_id TEXT PRIMARY KEY, titel TEXT, datum TEXT, dominee TEXT, preektekst TEXT,
        lengte_min REAL, start_s REAL, eind_s REAL, audio_pad TEXT,
        status TEXT, fout TEXT)""")  # status: nieuw | fout | klaar | skip (niet uit YEAR)


@functools.cache
def model():
    from faster_whisper import WhisperModel
    # "default" = float16 op GPU, float32 op CPU: geen kwantisatie, dus maximale nauwkeurigheid
    return WhisperModel(WHISPER_MODEL, device=os.environ.get("WHISPER_DEVICE", "auto"),
                        compute_type="default", download_root=str(DATA / "models"))


def scan():
    global status
    status = "Playlist ophalen"
    with yt_dlp.YoutubeDL({"extract_flat": "in_playlist", "quiet": True}) as y:
        entries = list(y.extract_info(PLAYLIST, download=False)["entries"])
    with db() as c:
        known = {r[0] for r in c.execute("SELECT video_id FROM preken")}
    new = [e for e in entries if e["id"] not in known]
    # ponytail: ~2 s per nieuwe video (eenmalig, daarna gecachet in de db)
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as y:
        for i, e in enumerate(new, 1):
            running.wait()
            status = f"Playlist scannen {i}/{len(new)}"
            try:
                datum = video_date(y, e)
            except yt_dlp.utils.DownloadError:
                datum = None  # privé/verwijderd
            if datum:  # None = nog live/gepland/privé: volgende scan opnieuw
                with db() as c:
                    c.execute("INSERT OR IGNORE INTO preken(video_id, titel, datum, status) VALUES(?,?,?,?)",
                              (e["id"], e["title"], datum, "nieuw" if datum.startswith(YEAR) else "skip"))


def video_date(y, e):
    """Datum van de dienst (YYYY-MM-DD) of None als die nog niet vaststaat."""
    jaar = re.search(r"\b(20\d\d)\b", e.get("title") or "")
    if jaar and abs(int(jaar[1]) - int(YEAR)) > 1:
        return jaar[1]  # ruim buiten YEAR, dan is opvragen overbodig (titels hebben soms een jaar-typo, nooit 2 jaar)
    info = y.extract_info(e["id"], download=False, process=False)
    if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        return None
    # start van de livestream; upload_date valt bij avonddiensten vaak een dag later
    ts = info.get("release_timestamp") or info.get("timestamp")
    return ts and time.strftime("%Y-%m-%d", time.gmtime(ts))


def hms(s):
    return time.strftime("%H:%M:%S", time.gmtime(s))


def ask_llm(info, segs):
    key = os.environ.get("OLLAMA_API_KEY")
    if not key:
        raise RuntimeError("OLLAMA_API_KEY ontbreekt")
    transcript = "\n".join(f"{i} [{hms(s)}] {t}" for i, (s, e, t) in enumerate(segs))
    prompt = f"""Hieronder staat de transcriptie van een volledige kerkdienst: één genummerde regel per fragment, met tijdstempel.
Bepaal waar de preek (de verkondiging door de voorganger) begint en eindigt. Votum, gebeden, Schriftlezingen, liederen, mededelingen, collecte en zegen horen er niet bij.
Antwoord alleen met JSON: {{"eerste_regel": <nummer>, "laatste_regel": <nummer>, "dominee": "<naam van de voorganger of null>"}}

Videotitel: {info.get("title")}
Videobeschrijving: {info.get("description")}

Transcriptie:
{transcript}"""
    req = urllib.request.Request(
        f"{OLLAMA_HOST}/api/chat",
        data=json.dumps({"model": OLLAMA_MODEL, "stream": False, "format": "json",
                         "messages": [{"role": "user", "content": prompt}]}).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(json.load(r)["message"]["content"])


def sermon_bounds(segs, answer):
    a, b = int(answer["eerste_regel"]), int(answer["laatste_regel"])
    if not 0 <= a <= b < len(segs):
        raise ValueError(f"LLM gaf ongeldige regels {a}-{b} (transcriptie heeft {len(segs)} regels)")
    return segs[a][0], segs[b][1], " ".join(t for _, _, t in segs[a:b + 1])


def process(vid):
    p = live[vid] = {"dl": 0, "step": 0, "proc": 0}

    def hook(d):
        running.wait()  # pauze midden in een download
        if d["status"] == "downloading":
            p["dl"] = 100 * d.get("downloaded_bytes", 0) / (d.get("total_bytes") or d.get("total_bytes_estimate") or 1)

    opts = {"format": "bestaudio[ext=m4a]/bestaudio", "outtmpl": str(DATA / "audio" / "%(id)s.%(ext)s"),
            "progress_hooks": [hook], "quiet": True, "no_warnings": True, "noprogress": True}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(vid)  # slaat over als het bestand er al is
    audio = Path(info["requested_downloads"][0]["filepath"])
    p.update(dl=100, step=1)

    tfile = DATA / "transcripts" / f"{vid}.json"
    if not tfile.exists():  # transcriptie is het dure deel: nooit opnieuw doen
        it, meta = model().transcribe(str(audio), language="nl", vad_filter=True)
        segs = []
        for s in it:
            running.wait()  # pauze tussen segmenten
            segs.append([round(s.start, 2), round(s.end, 2), s.text.strip()])
            p["proc"] = 100 * s.end / meta.duration
        tfile.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    segs = json.loads(tfile.read_text(encoding="utf-8"))
    p.update(proc=100, step=2)

    running.wait()
    answer = ask_llm(info, segs)
    start, eind, tekst = sermon_bounds(segs, answer)
    p["step"] = 3

    with db() as c:
        datum = c.execute("SELECT datum FROM preken WHERE video_id=?", (vid,)).fetchone()[0]
    out = DATA / "preken" / f"{datum}_{vid}{audio.suffix}"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(start), "-i", str(audio),
                    "-t", str(eind - start), "-c", "copy", str(out)], check=True)
    p["step"] = 4

    with db() as c:
        c.execute("""UPDATE preken SET dominee=?, preektekst=?, lengte_min=?, start_s=?, eind_s=?,
                     audio_pad=?, status='klaar', fout=NULL WHERE video_id=?""",
                  (answer.get("dominee"), tekst, round((eind - start) / 60, 1), start, eind, str(out), vid))
    p["step"] = 5


def worker():
    global status
    while True:
        running.wait()
        try:
            scan()
        except Exception as e:
            traceback.print_exc()
            status = f"Scan mislukt: {e}"
        with db() as c:
            todo = c.execute("SELECT video_id, titel FROM preken WHERE status IN ('nieuw','fout') ORDER BY datum").fetchall()
        # ponytail: één video tegelijk; download van de volgende parallel aan transcriptie als het te traag wordt
        for vid, titel in todo:
            running.wait()
            status = f"Bezig met {titel}"
            try:
                process(vid)
            except Exception as e:
                traceback.print_exc()
                live.pop(vid, None)
                with db() as c:
                    c.execute("UPDATE preken SET status='fout', fout=? WHERE video_id=?", (str(e), vid))
        status = "Alles verwerkt, over een uur opnieuw scannen"
        time.sleep(3600)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/state":
            with db() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT video_id, titel, datum, dominee, lengte_min, status, fout FROM preken "
                    "WHERE status != 'skip' ORDER BY datum DESC")]
            for r in rows:
                r.update(live.get(r["video_id"], {}))
            self.reply(json.dumps({"running": running.is_set(), "status": status, "steps": STEPS, "preken": rows}),
                       "application/json")
        else:
            self.reply(Path(__file__).with_name("index.html").read_bytes(), "text/html; charset=utf-8")

    def do_POST(self):
        action = {"/api/start": running.set, "/api/pause": running.clear}.get(self.path)
        if not action:
            return self.send_error(404)
        action()
        self.reply("{}", "application/json")

    def reply(self, body, ctype):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=worker, daemon=True).start()
    print("Voortgang op http://localhost:8080", flush=True)
    ThreadingHTTPServer(("", 8080), Handler).serve_forever()
