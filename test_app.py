import os, tempfile

os.environ["DATA"] = tempfile.mkdtemp()
from app import sermon_bounds

segs = [[0, 5, "Welkom"], [5, 600, "Gemeente,"], [600, 1800, "Amen."], [1800, 1900, "Zegen"]]
assert sermon_bounds(segs, {"eerste_regel": 1, "laatste_regel": "2"}) == (5, 1800, "Gemeente, Amen.")
for bad in ({"eerste_regel": 2, "laatste_regel": 1}, {"eerste_regel": 0, "laatste_regel": 4}):
    try:
        sermon_bounds(segs, bad)
        raise AssertionError(bad)
    except ValueError:
        pass
print("ok")
