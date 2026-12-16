"""Every table, and first-run creation."""
from .connection import Connection, OperationalError, name

ID = "id INT AUTO_INCREMENT PRIMARY KEY"
def fk(col, table): return "FOREIGN KEY (%s) REFERENCES %s(id)" % (col, table)
TABLES = {
 "users": [ID, "name VARCHAR(100) NOT NULL", "email VARCHAR(190) NOT NULL UNIQUE", "pw VARCHAR(255) NOT NULL",
   "role VARCHAR(10) NOT NULL CHECK(role IN('captain','owner','admin'))", "active INT NOT NULL DEFAULT 1", "phone VARCHAR(30)",
   "recovery VARCHAR(255)", "ver INT NOT NULL DEFAULT 0", "verified INT NOT NULL DEFAULT 1", "bio TEXT", "photo LONGBLOB", "photo_v INT NOT NULL DEFAULT 0"],
 "venues": [ID, "owner_id INT NOT NULL", "name VARCHAR(255) NOT NULL", "address VARCHAR(500) NOT NULL", "open_h INT NOT NULL", "close_h INT NOT NULL",
   "lat DOUBLE", "lng DOUBLE", fk("owner_id", "users")],
 "courts": [ID, "venue_id INT NOT NULL", "name VARCHAR(255) NOT NULL", "sport VARCHAR(30) NOT NULL", "rate INT NOT NULL", fk("venue_id", "venues")],
 "court_photos": [ID, "court_id INT NOT NULL", "file VARCHAR(255) NOT NULL", "data LONGBLOB", fk("court_id", "courts")],
 "slots": [ID, "court_id INT NOT NULL", "day VARCHAR(10) NOT NULL", "hour INT NOT NULL",
   "status VARCHAR(10) NOT NULL DEFAULT 'open' CHECK(status IN('open','pending','booked','closed'))",
   "UNIQUE(court_id,day,hour)", "INDEX sl_day(day)", fk("court_id", "courts")],
 "ligas": [ID, "owner_id INT NOT NULL", "venue_id INT NOT NULL", "name VARCHAR(255) NOT NULL", "sport VARCHAR(30) NOT NULL",
   "starts VARCHAR(10) NOT NULL", "fee INT NOT NULL", "max_teams INT NOT NULL", fk("owner_id", "users"), fk("venue_id", "venues")],
 "bookings": [ID, "ref VARCHAR(40) NOT NULL UNIQUE", "user_id INT NOT NULL", "owner_id INT NOT NULL", "venue_id INT NOT NULL",
   "kind VARCHAR(10) NOT NULL CHECK(kind IN('court','liga'))", "slot_id INT", "liga_id INT", "team VARCHAR(255)", "label VARCHAR(700) NOT NULL",
   "deposit INT NOT NULL", "fee INT NOT NULL",
   "status VARCHAR(10) NOT NULL DEFAULT 'pending' CHECK(status IN('pending','paid','failed','expired'))",
   "created VARCHAR(19) NOT NULL", "paid_at VARCHAR(19)", "payout_at VARCHAR(19)",
   # only one pending or paid booking per slot
   "active_slot INT GENERATED ALWAYS AS (IF(status IN('pending','paid'), slot_id, NULL)) VIRTUAL", "UNIQUE one_active_slot(active_slot)",
   "INDEX bk_liga(liga_id,status)", "INDEX bk_hold(status,created)",
   fk("user_id", "users"), fk("owner_id", "users"), fk("venue_id", "venues"), fk("slot_id", "slots"), fk("liga_id", "ligas")],
 "notes": [ID, "user_id INT NOT NULL", "msg TEXT NOT NULL", "created VARCHAR(19) NOT NULL", "INDEX nt_user(user_id,id)"],
 "email_tokens": [ID, "user_id INT NOT NULL", "kind VARCHAR(10) NOT NULL CHECK(kind IN('verify','reset'))", "token VARCHAR(64) NOT NULL UNIQUE",
   "created VARCHAR(19) NOT NULL", "expires VARCHAR(19) NOT NULL", "INDEX et_user(user_id,kind)", fk("user_id", "users")],
 "reviews": [ID, "venue_id INT NOT NULL", "user_id INT NOT NULL", "stars INT NOT NULL CHECK(stars BETWEEN 1 AND 5)", "body TEXT",
   "created VARCHAR(19) NOT NULL", "UNIQUE(venue_id,user_id)", fk("venue_id", "venues"), fk("user_id", "users")],
 "activity_log": [ID, "user_id INT", "method VARCHAR(8) NOT NULL", "path VARCHAR(300) NOT NULL", "data TEXT", "status INT NOT NULL",
   "created VARCHAR(19) NOT NULL", "INDEX al_user(user_id,id)"],
}

def create():
    """Create the database and any missing tables."""
    try:
        c = Connection(database=False)
        c.execute("CREATE DATABASE IF NOT EXISTS `%s` CHARACTER SET utf8mb4" % name()); c.close()
    except OperationalError as e:
        if e.args[0] not in (1044, 1045): raise   # hosted MySQL: the database already exists, no CREATE right
    c = Connection()
    for table, cols in TABLES.items():
        c.execute("CREATE TABLE IF NOT EXISTS %s(%s) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4" % (table, ", ".join(cols)))
    return c
