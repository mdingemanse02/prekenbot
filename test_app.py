import json, os, tempfile, threading, time, urllib.error, urllib.request
from urllib.parse import quote

os.environ["DATA"] = tempfile.mkdtemp()
import app

for titel, verwacht in [
    ("Zondag 8 februari 10:00 uur - ds. C.M. van Loon", "ds. C.M. van Loon 2026-02-08 10.00"),
    ("Zondag 27 september 2026 17:00  uur - ds. J. Scheele-Goedhart, Amsterdam", "ds. J. Scheele-Goedhart 2026-02-08 17.00"),
    ("Woensdag 4 november 2026 20:00 uur - Dankdag - ds. C.M. van Loon en ds. W.J. Ester", "ds. C.M. van Loon en ds. W.J. Ester 2026-02-08 20.00"),
    ("LaurensLive zondag 14 juni 17:00 uur - ds. J. Woller, Rotterdam & gastspreker Clement van Engel", "ds. J. Woller 2026-02-08 17.00"),
    ("Zondag 6 september 2026 10:00  uur - prop. H.L van Dam, Leusden", "prop. H.L van Dam 2026-02-08 10.00"),
    ("Zondag 2 augustus 2026 10:00  uur - kerkenraadsdienst", "onbekend 2026-02-08 10.00"),
    ("Kerstnachtdienst 24 december 2026 21:30 uur - 'God leeft zich in'", "onbekend 2026-02-08 21.30"),
]:
    assert app.bestandsnaam(titel, "2026-02-08", None) == verwacht, (app.bestandsnaam(titel, "2026-02-08", None), verwacht)
assert app.bestandsnaam("Zondag 2 augustus 10:00 uur - kerkenraadsdienst", "2026-08-02", "C. Jansen") == "C. Jansen 2026-08-02 10.00"

segs = [[0, 5, "Welkom"], [5, 600, "Gemeente,"], [600, 1800, "Amen."], [1800, 1900, "Zegen"]]
assert app.sermon_bounds(segs, {"eerste_regel": 1, "laatste_regel": "2"}) == (5, 1800, "Gemeente, Amen.")
for bad in ({"eerste_regel": 2, "laatste_regel": 1}, {"eerste_regel": 0, "laatste_regel": 4}):
    try:
        app.sermon_bounds(segs, bad)
        raise AssertionError(bad)
    except ValueError:
        pass

# upload in twee stukken -> transcriptie (Whisper nagebootst) -> lijst, tekst, verwijderen
app.transcribe = lambda audio, p, taal, pauzeer: [[0, 2, f"{audio.read_bytes().decode()} {taal} {pauzeer}"]]
srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"


def call(path, body=None, method="POST"):
    return urllib.request.urlopen(urllib.request.Request(base + path, body, method=method)).read()


uid = json.loads(call("/api/vergaderingen?offset=0&taal=en&naam=../verg%C3%A9.m4a", b"hal"))["id"]
assert "/" not in uid and uid.endswith("-en ..vergé.m4a"), uid
try:
    call(f"/api/vergaderingen?offset=2&id={quote(uid)}", b"lo")  # verkeerde offset
    raise AssertionError("offset niet gecontroleerd")
except urllib.error.HTTPError as e:
    assert e.code == 400
call(f"/api/vergaderingen?offset=3&klaar=1&id={quote(uid)}", b"lo")
for _ in range(50):
    lijst = json.loads(call("/api/vergaderingen", method="GET"))
    if lijst and lijst[0]["status"] != "bezig":
        break
    time.sleep(0.1)
assert lijst == [{"id": uid, "titel": "..vergé", "status": "klaar"}], lijst
assert call(f"/api/tekst?id={quote(uid)}", method="GET").decode() == "[00:00:00] hallo en False"
assert not (app.UPLOADS / uid).exists()

# titel aanpassen (ook tekens die niet in een bestandsnaam kunnen), leeg = terug naar de bestandsnaam
for nieuw, verwacht in [(" Overleg 12.30: Q1/Q2\n", "Overleg 12.30: Q1/Q2"), ("", "..vergé"), ("é" * 500, "é" * 200)]:
    call(f"/api/titel?id={quote(uid)}", nieuw.encode())
    assert json.loads(call("/api/vergaderingen", method="GET"))[0]["titel"] == verwacht
try:
    call("/api/titel?id=1-nl%20bestaatniet", b"x")
    raise AssertionError("onbekend id geaccepteerd")
except urllib.error.HTTPError as e:
    assert e.code == 404
assert b"<h1>Vergaderingen transcriberen" in call("/", method="GET") and b"<h1>Prekenbot" in call("/prekenbot", method="GET")
call(f"/api/vergaderingen?id={quote(uid)}", method="DELETE")
assert not app.db().execute("SELECT * FROM titels").fetchall()
assert json.loads(call("/api/vergaderingen", method="GET")) == []
print("ok")
