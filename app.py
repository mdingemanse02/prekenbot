import io, json, os, queue, re, signal, sqlite3, subprocess, threading, time, traceback, urllib.request, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yt_dlp

PLAYLIST = os.environ.get("PLAYLIST", "https://www.youtube.com/playlist?list=PLdwFs-_0GKSG6Yxw0eGpluUo7-wUpsqKR")
YEAR = os.environ.get("YEAR", "2026")
DATA = Path(os.environ.get("DATA", "/data"))
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "https://ollama.com")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "deepseek-v4.1-flash")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
# Naast de GPU transcribeert een tweede whisper op de processor (0 = uit); 4 threads blijven over voor de GPU-whisper.
CPU_THREADS = int(os.environ.get("CPU_THREADS") or max((os.cpu_count() or 4) - 4, 0))
STEPS = ["Downloaden", "Transcriberen", "Analyseren", "Knippen", "Opslaan"]

UPLOADS, VERG = DATA / "uploads", DATA / "vergaderingen"  # geüploade audio (tot hij getranscribeerd is) en de teksten
for d in ("audio", "transcripts", "preken", "models", "uploads", "vergaderingen"):
    (DATA / d).mkdir(parents=True, exist_ok=True)

running = threading.Event()  # start = set, pauze = clear
status = "Gepauzeerd, druk op Start"
live = {}  # video_id -> {"dl": %, "step": index in STEPS, "proc": %, "dev": "GPU"|"CPU"}
todo = queue.Queue()  # video_ids voor de verwerkers
model_lock = threading.Lock()
apparaat = {"GPU": threading.Lock(), "CPU": threading.Lock()}  # één whisper per apparaat; uploads gebruiken de GPU
uploads = {}  # upload-id -> {"status": "bezig" | "fout", "proc": %, "wacht": bool, "fout": tekst}; klaar = .txt in VERG
ID = re.compile(r"\d+-(nl|en|auto) [\w .,()-]+")  # upload-id: <ms>-<taal> <bestandsnaam>


def db():
    c = sqlite3.connect(DATA / "preken.db")
    c.row_factory = sqlite3.Row
    return c


with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS preken(
        video_id TEXT PRIMARY KEY, titel TEXT, datum TEXT, dominee TEXT, preektekst TEXT,
        lengte_min REAL, start_s REAL, eind_s REAL, audio_pad TEXT,
        status TEXT, fout TEXT)""")  # status: nieuw | fout | klaar | skip (niet uit YEAR)
    c.execute("CREATE TABLE IF NOT EXISTS titels(id TEXT PRIMARY KEY, titel TEXT)")  # eigen titels van uploads; geen rij = bestandsnaam


def whisper_model():
    global status
    path = DATA / "models" / f"ggml-{WHISPER_MODEL}.bin"
    with model_lock:  # beide verwerkers willen het tegelijk
        if not path.exists():
            status = f"Whisper-model {WHISPER_MODEL} downloaden (eenmalig, 1,6 à 3 GB)"
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{path.name}", tmp)
            tmp.rename(path)
            status = "Bezig met verwerken"
    return path


SEGMENT = re.compile(r"\[(\d+):(\d+):([\d.]+) --> (\d+):(\d+):([\d.]+)\]\s*(.*)")


def transcribe(audio, p, taal="nl", pauzeer=True):
    """whisper.cpp (Vulkan: AMD/Intel/NVIDIA, anders CPU) -> [[start_s, eind_s, tekst], ...]
    pauzeer: volgt de Start/Pauze-knop van de prekenbot (uploads niet)."""
    model = whisper_model()
    wav = audio.with_name(audio.name + ".16k.wav")  # nooit gelijk aan de input, ook niet bij een .wav-upload
    # -mc 0: geen eerdere tekst als context. Anders herhaalt Whisper na een lied of stilte één zin tot het eind van de dienst.
    # (VAD zou muziek overslaan, maar verschuift dan begintijden soms minuten; slecht voor het knippen.)
    cmd = ["whisper-cli", "-m", str(model), "-f", str(wav), "-l", taal, "-mc", "0"]
    if p["dev"] == "CPU":  # lagere prioriteit, zodat de GPU-whisper niet op de processor hoeft te wachten
        cmd = ["nice", "-n", "10", *cmd, "-ng", "-t", str(CPU_THREADS)]
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(audio), "-ar", "16000", "-ac", "1", str(wav)], check=True)
        duur = (wav.stat().st_size - 44) / 32000  # 16 kHz, 16 bit, mono
        p["wacht"] = True
        with apparaat[p["dev"]]:
            p["wacht"] = False
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
            segs = []
            for line in proc.stdout:  # whisper-cli print elk segment zodra het klaar is
                if pauzeer and not running.is_set():
                    proc.send_signal(signal.SIGSTOP)
                    running.wait()
                    proc.send_signal(signal.SIGCONT)
                if m := SEGMENT.match(line.strip()):
                    h1, m1, s1, h2, m2, s2, tekst = m.groups()
                    eind = int(h2) * 3600 + int(m2) * 60 + float(s2)
                    segs.append([int(h1) * 3600 + int(m1) * 60 + float(s1), eind, tekst.strip()])
                    p["proc"] = 100 * eind / duur
            if proc.wait():
                raise RuntimeError(f"whisper-cli stopte met code {proc.returncode}, zie containerlog")
    finally:
        wav.unlink(missing_ok=True)
    return segs


def transcribe_upload(id):
    """Draait in een eigen thread. Resultaat: VERG/<id>.txt, daarna gaat de geüploade audio weg."""
    p = uploads[id] = {"status": "bezig", "proc": 0, "dev": "GPU"}
    try:
        segs = transcribe(UPLOADS / id, p, ID.fullmatch(id)[1], pauzeer=False)
        (VERG / f"{id}.txt").write_text("\n".join(f"[{hms(s)}] {t}" for s, e, t in segs), encoding="utf-8")
        (UPLOADS / id).unlink()
        uploads.pop(id, None)
    except Exception as e:
        traceback.print_exc()
        p.update(status="fout", fout=str(e))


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


def bestandsnaam(titel, datum, dominee):
    """'ds. C.M. van Loon 2026-02-08 10.00' uit titels als 'Zondag 8 februari 10:00 uur - ds. C.M. van Loon, Leiden'.
    De livestream start een paar minuten te vroeg, dus de tijd komt uit de titel."""
    ds = re.search(r"\b((?:ds|dr|prop|prof)\.\s*.+?)(?=\s*(?:,|&| - |$))", titel or "")
    tijd = re.search(r"(\d{1,2})[:.](\d{2})\s*uur", titel or "")
    naam = " ".join(filter(None, [ds[1] if ds else dominee or "onbekend", datum, tijd and f"{int(tijd[1]):02d}.{tijd[2]}"]))
    return re.sub(r"[^\w .,-]", "", naam)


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


def process(vid, dev):
    p = live[vid] = {"dl": 0, "step": 0, "proc": 0, "dev": dev}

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
        tfile.write_text(json.dumps(transcribe(audio, p), ensure_ascii=False), encoding="utf-8")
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
    """Scant de playlist, zet wat nog moet in de wachtrij en wacht tot de verwerkers klaar zijn."""
    global status
    while True:
        running.wait()
        try:
            scan()
        except Exception as e:
            traceback.print_exc()
            status = f"Scan mislukt: {e}"
        with db() as c:
            for (vid,) in c.execute("SELECT video_id FROM preken WHERE status IN ('nieuw','fout') ORDER BY datum"):
                todo.put(vid)
        status = "Bezig met verwerken"
        todo.join()
        status = "Alles verwerkt, over een uur opnieuw scannen"
        time.sleep(3600)


def verwerker(dev):
    # ponytail: de CPU is trager; aan het eind wacht de GPU soms op de laatste CPU-preek
    while True:
        vid = todo.get()
        running.wait()
        try:
            process(vid, dev)
        except Exception as e:
            traceback.print_exc()
            live.pop(vid, None)
            with db() as c:
                c.execute("UPDATE preken SET status='fout', fout=? WHERE video_id=?", (str(e), vid))
        finally:
            todo.task_done()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/state":
            with db() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT video_id, titel, datum, dominee, lengte_min, status, fout FROM preken "
                    "WHERE status != 'skip' ORDER BY datum DESC")]
            for r in rows:
                r.update(live.get(r["video_id"], {}))
            self.reply(json.dumps({"running": running.is_set(), "status": status, "steps": STEPS, "preken": rows}),
                       "application/json")
        elif u.path == "/api/vergaderingen":
            rows = dict(uploads)
            rows.update((f.stem, {"status": "klaar"}) for f in VERG.glob("*.txt"))
            with db() as c:
                titels = dict(c.execute("SELECT id, titel FROM titels").fetchall())
            self.reply(json.dumps([{"id": k, "titel": titels.get(k) or Path(k.split(" ", 1)[1]).stem, **v}
                                   for k, v in sorted(rows.items(), reverse=True)]), "application/json")
        elif u.path == "/api/tekst":
            id = parse_qs(u.query).get("id", [""])[0]
            f = VERG / f"{id}.txt"
            if not ID.fullmatch(id) or not f.exists():
                return self.send_error(404)
            self.reply(f.read_bytes(), "text/plain; charset=utf-8")
        elif u.path == "/prekenbot":
            self.reply(Path(__file__).with_name("prekenbot.html").read_bytes(), "text/html; charset=utf-8")
        elif u.path == "/transcripten.zip":
            buf = io.BytesIO()
            namen = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z, db() as c:
                for vid, datum, titel, dominee in c.execute(
                        "SELECT video_id, datum, titel, dominee FROM preken WHERE status != 'skip'"):
                    f = DATA / "transcripts" / f"{vid}.json"
                    if f.exists():
                        naam = bestandsnaam(titel, datum, dominee)
                        naam += f" {vid}" if naam in namen else ""  # zelfde titel twee keer (herstarte stream)
                        namen.add(naam)
                        regels = [f"[{hms(s)}] {t}" for s, e, t in json.loads(f.read_text(encoding="utf-8"))]
                        z.writestr(f"{naam}.txt", titel + "\n\n" + "\n".join(regels))
            self.reply(buf.getvalue(), "application/zip")
        else:
            self.reply(Path(__file__).with_name("vergaderingen.html").read_bytes(), "text/html; charset=utf-8")

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/vergaderingen":
            return self.upload(parse_qs(u.query))
        if u.path == "/api/titel":
            return self.hernoem(parse_qs(u.query).get("id", [""])[0])
        action = {"/api/start": running.set, "/api/pause": running.clear}.get(u.path)
        if not action:
            return self.send_error(404)
        action()
        self.reply("{}", "application/json")

    def upload(self, q):
        """Audio komt in stukken binnen (Cloudflare laat max 100 MB per request door).
        Eerste stuk: offset=0, naam, taal -> id. Volgende: id, offset. Laatste ook: klaar=1."""
        offset = int(q.get("offset", ["0"])[0])
        if offset == 0:
            naam = re.sub(r"[^\w .,()-]", "", q.get("naam", [""])[0])[-120:].strip() or "audio"
            id = f"{int(time.time() * 1000)}-{q.get('taal', ['nl'])[0]} {naam}"
        else:
            id = q.get("id", [""])[0]
        part = UPLOADS / f"{id}.part"
        if not ID.fullmatch(id) or offset != (part.stat().st_size if part.exists() else 0):
            return self.send_error(400)
        n = int(self.headers.get("Content-Length", 0))
        with open(part, "ab") as f:
            while n > 0 and (chunk := self.rfile.read(min(n, 1 << 20))):
                f.write(chunk)
                n -= len(chunk)
        if n:
            return self.send_error(400)  # verbinding halverwege weggevallen
        if q.get("klaar"):
            part.rename(UPLOADS / id)
            threading.Thread(target=transcribe_upload, args=(id,), daemon=True).start()
        self.reply(json.dumps({"id": id}), "application/json")

    def hernoem(self, id):
        """Body = de nieuwe titel; leeg = terug naar de bestandsnaam."""
        body = self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 800))
        titel = " ".join(body.decode("utf-8", "ignore").split())[:200]
        if not ID.fullmatch(id) or not (id in uploads or (VERG / f"{id}.txt").exists()):
            return self.send_error(404)
        with db() as c:
            c.execute("INSERT OR REPLACE INTO titels VALUES(?,?)", (id, titel))
        self.reply("{}", "application/json")

    def do_DELETE(self):
        u = urlparse(self.path)
        id = parse_qs(u.query).get("id", [""])[0]
        if u.path != "/api/vergaderingen" or not ID.fullmatch(id) or uploads.get(id, {}).get("status") == "bezig":
            return self.send_error(400)
        uploads.pop(id, None)
        for f in (VERG / f"{id}.txt", UPLOADS / id):
            f.unlink(missing_ok=True)
        with db() as c:
            c.execute("DELETE FROM titels WHERE id=?", (id,))
        self.reply("{}", "application/json")

    def reply(self, body, ctype):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")  # anders serveert Cloudflare/de browser een oude zip
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=worker, daemon=True).start()
    for dev in ["GPU", "CPU"] if CPU_THREADS else ["GPU"]:
        threading.Thread(target=verwerker, args=(dev,), daemon=True).start()
    for f in list(UPLOADS.iterdir()):  # na een herstart: halve uploads weg, onafgemaakte transcripties opnieuw
        if f.name.endswith((".part", ".16k.wav")):
            f.unlink()
        else:
            threading.Thread(target=transcribe_upload, args=(f.name,), daemon=True).start()
    print("Voortgang op http://localhost:8080", flush=True)
    ThreadingHTTPServer(("", 8080), Handler).serve_forever()
