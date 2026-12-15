import os, tempfile

os.environ["DATA"] = tempfile.mkdtemp()
from app import bestandsnaam, sermon_bounds

for titel, verwacht in [
    ("Zondag 8 februari 10:00 uur - ds. C.M. van Loon", "ds. C.M. van Loon 2026-02-08 10.00"),
    ("Zondag 27 september 2026 17:00  uur - ds. J. Scheele-Goedhart, Amsterdam", "ds. J. Scheele-Goedhart 2026-02-08 17.00"),
    ("Woensdag 4 november 2026 20:00 uur - Dankdag - ds. C.M. van Loon en ds. W.J. Ester", "ds. C.M. van Loon en ds. W.J. Ester 2026-02-08 20.00"),
    ("LaurensLive zondag 14 juni 17:00 uur - ds. J. Woller, Rotterdam & gastspreker Clement van Engel", "ds. J. Woller 2026-02-08 17.00"),
    ("Zondag 6 september 2026 10:00  uur - prop. H.L van Dam, Leusden", "prop. H.L van Dam 2026-02-08 10.00"),
    ("Zondag 2 augustus 2026 10:00  uur - kerkenraadsdienst", "onbekend 2026-02-08 10.00"),
    ("Kerstnachtdienst 24 december 2026 21:30 uur - 'God leeft zich in'", "onbekend 2026-02-08 21.30"),
]:
    assert bestandsnaam(titel, "2026-02-08", None) == verwacht, (bestandsnaam(titel, "2026-02-08", None), verwacht)
assert bestandsnaam("Zondag 2 augustus 10:00 uur - kerkenraadsdienst", "2026-08-02", "C. Jansen") == "C. Jansen 2026-08-02 10.00"

segs = [[0, 5, "Welkom"], [5, 600, "Gemeente,"], [600, 1800, "Amen."], [1800, 1900, "Zegen"]]
assert sermon_bounds(segs, {"eerste_regel": 1, "laatste_regel": "2"}) == (5, 1800, "Gemeente, Amen.")
for bad in ({"eerste_regel": 2, "laatste_regel": 1}, {"eerste_regel": 0, "laatste_regel": 4}):
    try:
        sermon_bounds(segs, bad)
        raise AssertionError(bad)
    except ValueError:
        pass
print("ok")
