"""MySQL connection and tables. app.py writes its SQL with ? placeholders; this file translates them."""
import os, re
import pymysql
from pymysql.constants import CLIENT, FIELD_TYPE
from pymysql.converters import conversions

IntegrityError, OperationalError = pymysql.err.IntegrityError, pymysql.err.OperationalError

def name():
    n = os.environ.get("MYSQL_DATABASE", "playcourt")
    if not re.fullmatch(r"\w+", n): raise ValueError("MYSQL_DATABASE may only use letters, numbers and _")
    return n

class Row(dict):
    """A result row readable by column name or by position."""
    def __getitem__(self, k): return list(self.values())[k] if isinstance(k, int) else super().__getitem__(k)
    def __iter__(self): return iter(self.values())

class Result:
    def __init__(self, cur):
        self.rowcount, self.lastrowid = cur.rowcount, cur.lastrowid
        cols = [d[0] for d in cur.description or []]
        self.rows = []
        for values in (cur.fetchall() if cols else []):
            row = Row()
            for c, v in zip(cols, values): row.setdefault(c, v)   # first column wins on duplicate names
            self.rows.append(row)
    def fetchall(self): return self.rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def __iter__(self): return iter(self.rows)

def _number(s): return float(s) if "." in s else int(s)   # SUM()/AVG() would otherwise return Decimal

class Connection:
    def __init__(self, database=True):
        env = os.environ.get
        conv = dict(conversions); conv[FIELD_TYPE.DECIMAL] = conv[FIELD_TYPE.NEWDECIMAL] = _number
        self.raw = pymysql.connect(
            host=env("MYSQL_HOST", "127.0.0.1"), port=int(env("MYSQL_PORT", "3306")),
            user=env("MYSQL_USER", "root"), password=env("MYSQL_PASSWORD", ""),
            database=name() if database else None, charset="utf8mb4", autocommit=True, conv=conv,
            client_flag=CLIENT.FOUND_ROWS,   # rowcount = rows matched, even if unchanged
            ssl={"ssl": {}} if env("MYSQL_SSL") == "1" else None,
            init_command="SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
    def execute(self, sql, args=()):
        sql = sql.replace("%", "%%").replace("?", "%s").replace("INSERT OR IGNORE", "INSERT IGNORE")
        with self.raw.cursor() as cur:
            cur.execute(sql, tuple(args))
            return Result(cur)
    def begin(self):
        # one writer at a time, so two people cannot take the same slot or the last liga place
        if self.execute("SELECT GET_LOCK(?, 15)", (name() + "_write",)).fetchone()[0] != 1:
            raise OperationalError("database busy")
        self.raw.begin()
    def end(self, ok):
        try: self.raw.commit() if ok else self.raw.rollback()
        finally: self.execute("SELECT RELEASE_LOCK(?)", (name() + "_write",))
    def close(self): self.raw.close()

