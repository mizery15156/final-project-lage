"""Tests for the "Add to calendar" feature (the .ics file on the booking confirmation page).

Part 1 checks the small functions that build the calendar text.
Part 2 checks the web page: who may download the file and what it contains.
Part 2 uses its own empty database, so it never touches the data used by test_playcourt.py.

Run:  python -m unittest test_calendar
"""
import os, sqlite3, tempfile, unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

# app.py creates its database when it is imported; same defaults as the other test files.
os.environ.setdefault("PLAYCOURT_DB", os.path.join(tempfile.mkdtemp(), "calendar-first.db"))
os.environ.setdefault("PLAYCOURT_ADMIN_PASSWORD", "AdminPass!1")
import app as A

PH = timezone(timedelta(hours=8))   # the Philippines is UTC+8, the app's default


class IcsTextTests(unittest.TestCase):
    def test_escape_special_characters(self):
        self.assertEqual(A.ics_escape("a,b;c"), "a\\,b\\;c")
        self.assertEqual(A.ics_escape("back\\slash"), "back\\\\slash")
        self.assertEqual(A.ics_escape("line1\nline2"), "line1\\nline2")
        self.assertEqual(A.ics_escape(None), "")

    def test_short_lines_are_not_folded(self):
        self.assertEqual(A.ics_fold("SUMMARY:Short"), "SUMMARY:Short")

    def test_long_lines_are_folded_to_75_bytes_and_can_be_unfolded(self):
        line = "DESCRIPTION:" + "word " * 60
        folded = A.ics_fold(line)
        for part in folded.split("\r\n"):
            self.assertLessEqual(len(part.encode()), 75)
        self.assertEqual(folded.replace("\r\n ", ""), line)   # joining the pieces gives back the original

    def test_folding_never_cuts_a_multibyte_character(self):
        line = "SUMMARY:" + "\u00e9" * 100          # each e-acute takes 2 bytes
        folded = A.ics_fold(line)
        for part in folded.split("\r\n"):
            self.assertLessEqual(len(part.encode()), 75)
        self.assertEqual(folded.replace("\r\n ", ""), line)

    def test_make_ics_converts_philippine_time_to_utc(self):
        stamp = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        with mock.patch.object(A, "TZ", PH):
            ics = A.make_ics("PC-ABC12345", "Hoops, Court A", "Tagum Hoops", "Apokon Road", "2026-12-10", 8, stamp)
        self.assertTrue(ics.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(ics.endswith("END:VCALENDAR\r\n"))
        self.assertIn("DTSTART:20261210T000000Z\r\n", ics)    # 8:00 AM in Tagum = 00:00 UTC
        self.assertIn("DTEND:20261210T010000Z\r\n", ics)      # one hour long
        self.assertIn("DTSTAMP:20261209T120000Z\r\n", ics)
        self.assertIn("UID:PC-ABC12345@playcourt\r\n", ics)
        self.assertIn("TRIGGER:-PT1H\r\n", ics)               # reminder one hour before
        self.assertIn("SUMMARY:Hoops\\, Court A\r\n", ics)    # the comma is escaped

    def test_early_morning_game_lands_on_the_previous_utc_day(self):
        with mock.patch.object(A, "TZ", PH):
            ics = A.make_ics("PC-ABC12345", "Early", "V", "Addr", "2026-12-10", 5)
        self.assertIn("DTSTART:20261209T210000Z\r\n", ics)    # 5:00 AM on the 10th = 9:00 PM UTC on the 9th

    def test_every_line_ends_with_crlf_and_stays_within_75_bytes(self):
        ics = A.make_ics("PC-ABC12345", "x" * 300, "V" * 100, "A" * 100, "2026-12-10", 8)
        self.assertNotIn("\n", ics.replace("\r\n", ""))
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode()), 75)


class CalendarPageTests(unittest.TestCase):
    """The web page: only the captain who paid can download the file, and only for court bookings."""

    @classmethod
    def setUpClass(cls):
        cls.db_path = os.path.join(tempfile.mkdtemp(), "calendar.db")
        cls.patcher = mock.patch.object(A, "DB", cls.db_path)   # use a fresh database just for these tests
        cls.patcher.start()
        A.init()
        A.app.config["TESTING"] = True
        db = sqlite3.connect(cls.db_path)
        pw = A.generate_password_hash("password1")
        add_user = lambda name, email, role: db.execute("INSERT INTO users(name,email,pw,role) VALUES(?,?,?,?)", (name, email, pw, role)).lastrowid
        owner, cap1, cap2 = add_user("Owner", "cal-o@x.ph", "owner"), add_user("Cap One", "cal-1@x.ph", "captain"), add_user("Cap Two", "cal-2@x.ph", "captain")
        venue = db.execute("INSERT INTO venues(owner_id,name,address,open_h,close_h) VALUES(?,?,?,8,22)", (owner, "Cal Hall", "Tagum City")).lastrowid
        court = db.execute("INSERT INTO courts(venue_id,name,sport,rate) VALUES(?,?,?,60000)", (venue, "Court A", "Basketball")).lastrowid
        def book(ref, user, hour, status):
            slot = db.execute("INSERT INTO slots(court_id,day,hour,status) VALUES(?,?,?,?)", (court, "2030-01-15", hour, "booked" if status == "paid" else "pending")).lastrowid
            db.execute("INSERT INTO bookings(ref,user_id,owner_id,venue_id,kind,slot_id,label,deposit,fee,status,created) VALUES(?,?,?,?,?,?,?,30000,1200,?,?)",
                       (ref, user, owner, venue, "court", slot, "Cal Hall, Court A on 2030-01-15 at %s" % A.hl(hour), status, A.now()))
        book("PC-CAL00001", cap1, 9, "paid")
        book("PC-CAL00003", cap1, 10, "pending")
        db.execute("INSERT INTO bookings(ref,user_id,owner_id,venue_id,kind,label,deposit,fee,status,created) VALUES(?,?,?,?,?,?,30000,1200,'paid',?)",
                   ("PC-CAL00004", cap1, owner, venue, "liga", "Cal Summer Liga", A.now()))   # a liga entry has no date/time slot
        db.commit(); db.close()
        cls.cap1, cls.cap2 = cls.login("cal-1@x.ph"), cls.login("cal-2@x.ph")

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop()

    @staticmethod
    def login(email):
        c = A.app.test_client(); c.get("/")
        with c.session_transaction() as s: t = s.setdefault("t", "x")
        c.post("/login", data={"t": t, "email": email, "password": "password1"})
        return c

    def test_captain_downloads_the_calendar_file(self):
        r = self.cap1.get("/booked/PC-CAL00001/calendar.ics")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "text/calendar")
        self.assertIn('filename="playcourt-PC-CAL00001.ics"', r.headers["Content-Disposition"])
        body = r.get_data(as_text=True)
        self.assertIn("BEGIN:VEVENT", body)
        self.assertIn("UID:PC-CAL00001@playcourt", body)
        self.assertIn("SUMMARY:Cal Hall\\, Court A on 2030-01-15 at 9:00 AM", body)
        self.assertIn("LOCATION:Cal Hall\\, Tagum City", body)

    def test_another_captain_cannot_download_it(self):
        self.assertEqual(self.cap2.get("/booked/PC-CAL00001/calendar.ics").status_code, 404)

    def test_logged_out_visitor_is_sent_to_login(self):
        r = A.app.test_client().get("/booked/PC-CAL00001/calendar.ics")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

    def test_unpaid_liga_and_unknown_bookings_have_no_calendar_file(self):
        for ref in ("PC-CAL00003", "PC-CAL00004", "PC-NOPE0000"):   # pending, liga entry, does not exist
            with self.subTest(ref=ref):
                self.assertEqual(self.cap1.get("/booked/%s/calendar.ics" % ref).status_code, 404)

    def test_confirmation_page_shows_the_button_for_court_bookings_only(self):
        court = self.cap1.get("/booked/PC-CAL00001").get_data(as_text=True)
        self.assertIn("Add to calendar", court)
        self.assertIn("/booked/PC-CAL00001/calendar.ics", court)
        liga = self.cap1.get("/booked/PC-CAL00004").get_data(as_text=True)
        self.assertIn("You're booked", liga)
        self.assertNotIn("Add to calendar", liga)


if __name__ == "__main__":
    unittest.main(verbosity=2)
