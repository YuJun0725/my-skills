import json
import sqlite3
from contextlib import closing

from .core import DATA, Resource, stamp


class Store:
    def __init__(self):
        DATA.mkdir(exist_ok=True, parents=True)
        self.db = sqlite3.connect(DATA / "index.db", timeout=10)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS courses(
          id INTEGER PRIMARY KEY, identity TEXT UNIQUE, title TEXT, kind TEXT);
        CREATE TABLE IF NOT EXISTS lessons(
          course INTEGER, pos INTEGER, uid TEXT, title TEXT, source TEXT, duration INTEGER,
          cid INTEGER, section TEXT, state TEXT, progress TEXT, PRIMARY KEY(course,pos));
        CREATE TABLE IF NOT EXISTS sent(
          session TEXT, item TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(session,item));
        CREATE TABLE IF NOT EXISTS resources(
          id INTEGER PRIMARY KEY, uid TEXT UNIQUE, info TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS cues(
          uid TEXT, version TEXT, start INTEGER, end INTEGER, text TEXT);
        CREATE INDEX IF NOT EXISTS cue_time ON cues(uid,version,start);
        CREATE TABLE IF NOT EXISTS recognition(
          uid TEXT, version TEXT, method TEXT, start INTEGER, end INTEGER, body TEXT, confidence REAL,
          PRIMARY KEY(uid,version,method,start,body));
        CREATE INDEX IF NOT EXISTS rec_time ON recognition(uid,version,method,start);
        CREATE TABLE IF NOT EXISTS passes(
          uid TEXT,version TEXT,method TEXT, start INTEGER,end INTEGER, signature TEXT, details TEXT,
          PRIMARY KEY(uid,version,method,start,end));
        CREATE TABLE IF NOT EXISTS runs(
          id INTEGER PRIMARY KEY, uid TEXT, version TEXT, command TEXT,
          created TEXT DEFAULT CURRENT_TIMESTAMP, details TEXT);
        """)

    def get(self, ref):
        if ref.startswith("v") and ref[1:].isdigit():
            row = self.db.execute("SELECT info FROM resources WHERE id=?", (ref[1:],)).fetchone()
        else:
            row = self.db.execute("SELECT info FROM resources WHERE uid=?", (ref,)).fetchone()
        return Resource.model_validate_json(row[0]) if row else None

    def save(self, v, cues=None):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO resources(uid,info) VALUES (?,?)",
                (v.uid, v.model_dump_json()),
            )
            i = self.db.execute("SELECT id FROM resources WHERE uid=?", (v.uid,)).fetchone()[0]
            v.alias = f"v{i}"
            self.db.execute("UPDATE resources SET info=? WHERE uid=?", (v.model_dump_json(), v.uid))
            if cues is not None:
                self.db.execute("DELETE FROM cues WHERE uid=? AND version=?", (v.uid, v.version))
                self.db.executemany(
                    "INSERT INTO cues VALUES (?,?,?,?,?)", ((v.uid, v.version, *c) for c in cues)
                )

    def save_recognition(self, v, method, a, b, signature, rows, details):
        key = (v.uid, v.version, method)
        with self.db:
            # Clip existing cues straddling a replacement window, keeping both outside pieces.
            right = self.db.execute(
                "SELECT end,body,confidence FROM recognition WHERE uid=? AND version=? AND method=? AND start<? AND end>?",
                (*key, b, b),
            ).fetchall()
            self.db.execute(
                "UPDATE recognition SET end=? WHERE uid=? AND version=? AND method=? AND start<? AND end>?",
                (a, *key, a, a),
            )
            self.db.execute(
                "DELETE FROM recognition WHERE uid=? AND version=? AND method=? AND start>=? AND start<?",
                (*key, a, b),
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO recognition VALUES (?,?,?,?,?,?,?)",
                ((*key, b, *r) for r in right),
            )
            self.db.execute(
                "DELETE FROM passes WHERE uid=? AND version=? AND method=? AND start<? AND end>?",
                (*key, b, a),
            )
            self.db.executemany(
                "INSERT OR REPLACE INTO recognition VALUES (?,?,?,?,?,?,?)",
                ((*key, *r) for r in rows),
            )
            self.db.execute(
                "INSERT INTO passes VALUES (?,?,?,?,?,?,?)",
                (*key, a, b, signature, json.dumps(details)),
            )

    def recognized(self, v, method, a, b, sig):
        rec = self.db.execute(
            "SELECT details FROM passes WHERE uid=? AND version=? AND method=? AND start=? AND end=? AND signature=?",
            (v.uid, v.version, method, a, b, sig),
        ).fetchone()
        return json.loads(rec[0]) if rec else None

    def track_summary(self, v):
        return {
            m: {"lines": n, "first": stamp(start), "last": stamp(end)}
            for m, n, start, end in self.db.execute(
                "SELECT method,count(*),min(start),max(end) FROM recognition WHERE uid=? AND version=? GROUP BY method",
                (v.uid, v.version),
            )
        }

    def method(self, v, a, b, choice):
        if choice != "auto":
            return choice
        if v.caption_state == "ready":
            return "native"
        found = self.db.execute(
            "SELECT method FROM recognition WHERE uid=? AND version=? AND start<? AND end>? AND method IN ('ocr','asr','cached') GROUP BY method ORDER BY SUM(min(end,?)-max(start,?)) DESC LIMIT 1",
            (v.uid, v.version, b, a, b, a),
        ).fetchone()
        return found[0] if found else "native"

    def lines(self, v, a, b, query, offset, limit, budget, method="native"):

        terms = query.casefold().split()
        if method == "native":
            rows = self.db.execute(
                "SELECT start,end,text,NULL FROM cues WHERE uid=? AND version=? AND start<? AND end>? ORDER BY start",
                (v.uid, v.version, b, a),
            )
        else:
            rows = self.db.execute(
                "SELECT start,end,body,confidence FROM recognition WHERE uid=? AND version=? AND method=? AND start<? AND end>? ORDER BY start",
                (v.uid, v.version, method, b, a),
            )
        out = []
        matched = 0
        with closing(rows):
            for start, end, body, confidence in rows:
                if not all(word in body.casefold() for word in terms):
                    continue
                matched += 1
                if matched <= offset:
                    continue
                if len(out) >= limit or (out and len(body) > budget):
                    return out, offset + len(out)
                excerpt = body if len(body) <= budget else body[: budget - 1] + "…"
                out.append({"start": stamp(start), "end": stamp(end), "text": excerpt})
                if confidence is not None:
                    out[-1]["confidence"] = confidence
                budget -= len(excerpt)
        return out, None

    def log(self, v, cmd, details):
        with self.db:
            self.db.execute(
                "INSERT INTO runs(uid,version,command,details) VALUES(?,?,?,?)",
                (v.uid, v.version, cmd, json.dumps(details)),
            )

    def info(self, v):
        runs = self.db.execute(
            "SELECT created,command,details FROM runs WHERE uid=? AND version=? ORDER BY id DESC LIMIT 5",
            (v.uid, v.version),
        )
        files = [f for f in v.folder.glob("*.jpg") if f.is_file()]
        return {
            "local_tracks": self.track_summary(v),
            "image_count": len(files),
            "image_bytes": sum(f.stat().st_size for f in files),
            "recent": [dict(utc=t, command=c, **json.loads(d)) for t, c, d in runs],
        }
