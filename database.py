"""PlayCourt database: file location, table definitions, connection and upgrades (SQLite)."""
import os, sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("PLAYCOURT_DB", os.path.join(HERE, "playcourt.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
  pw TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN('captain','owner','admin')), active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS venues(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
  name TEXT NOT NULL, address TEXT NOT NULL, open_h INTEGER NOT NULL, close_h INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS courts(id INTEGER PRIMARY KEY, venue_id INTEGER NOT NULL REFERENCES venues(id),
  name TEXT NOT NULL, sport TEXT NOT NULL, rate INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS court_photos(id INTEGER PRIMARY KEY, court_id INTEGER NOT NULL REFERENCES courts(id),
  file TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS slots(id INTEGER PRIMARY KEY, court_id INTEGER NOT NULL REFERENCES courts(id),
  day TEXT NOT NULL, hour INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK(status IN('open','pending','booked','closed')), UNIQUE(court_id,day,hour));
CREATE TABLE IF NOT EXISTS ligas(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
  venue_id INTEGER NOT NULL REFERENCES venues(id), name TEXT NOT NULL, sport TEXT NOT NULL,
  starts TEXT NOT NULL, fee INTEGER NOT NULL, max_teams INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS bookings(id INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE,
  user_id INTEGER NOT NULL REFERENCES users(id), owner_id INTEGER NOT NULL REFERENCES users(id),
  venue_id INTEGER NOT NULL REFERENCES venues(id), kind TEXT NOT NULL CHECK(kind IN('court','liga')),
  slot_id INTEGER REFERENCES slots(id), liga_id INTEGER REFERENCES ligas(id), team TEXT, label TEXT NOT NULL,
  deposit INTEGER NOT NULL, fee INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
  CHECK(status IN('pending','paid','failed','expired')), created TEXT NOT NULL, paid_at TEXT, payout_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_slot ON bookings(slot_id)
  WHERE slot_id IS NOT NULL AND status IN('pending','paid');
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, msg TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS email_tokens(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL CHECK(kind IN('verify','reset')), token TEXT NOT NULL UNIQUE, created TEXT NOT NULL, expires TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS et_user ON email_tokens(user_id, kind);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, venue_id INTEGER NOT NULL REFERENCES venues(id),
  user_id INTEGER NOT NULL REFERENCES users(id), stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
  body TEXT, created TEXT NOT NULL, UNIQUE(venue_id,user_id));
CREATE INDEX IF NOT EXISTS rv_venue ON reviews(venue_id);
CREATE INDEX IF NOT EXISTS bk_user ON bookings(user_id);
CREATE INDEX IF NOT EXISTS bk_owner ON bookings(owner_id);
CREATE INDEX IF NOT EXISTS bk_liga ON bookings(liga_id, status);
CREATE INDEX IF NOT EXISTS bk_hold ON bookings(status, created);
CREATE INDEX IF NOT EXISTS sl_day ON slots(day);
CREATE INDEX IF NOT EXISTS nt_user ON notes(user_id, id);
"""

def connect(path):
    c = sqlite3.connect(path, timeout=15, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c

def setup(path):
    """Create or upgrade the tables. Returns the open connection; the caller commits and closes it."""
    c = sqlite3.connect(path); c.execute("PRAGMA journal_mode=WAL"); c.executescript(SCHEMA)
    for tbl, cols in (("users", (("phone", "TEXT"), ("recovery", "TEXT"), ("ver", "INTEGER NOT NULL DEFAULT 0"), ("verified", "INTEGER NOT NULL DEFAULT 1"),   # existing accounts count as confirmed
                                 ("bio", "TEXT"), ("photo", "BLOB"), ("photo_v", "INTEGER NOT NULL DEFAULT 0"))),
                      ("venues", (("lat", "REAL"), ("lng", "REAL")))):
        have = {r[1] for r in c.execute("PRAGMA table_info(%s)" % tbl)}   # upgrade databases made before these columns existed
        for col, ddl in cols:
            if col not in have: c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (tbl, col, ddl))
    return c
