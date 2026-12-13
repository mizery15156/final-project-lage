import os, re, sqlite3, tempfile, unittest
from datetime import date, datetime, timedelta
os.environ["PLAYCOURT_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["PLAYCOURT_ADMIN_PASSWORD"] = "AdminPass!1"
import app as A

def tok(c):
    with c.session_transaction() as s: return s.setdefault("t", "x")
class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        A.app.config["TESTING"] = True
        cls.owner, cls.cap, cls.cap2, cls.adm = [A.app.test_client() for _ in range(4)]
    def post(self, c, url, **d):
        c.get("/"); d["t"] = tok(c); return c.post(url, data=d, follow_redirects=True)
    def reg(self, c, name, email, role):
        r = self.post(c, "/register", name=name, email=email, password="password1", confirm="password1", role=role)
        r = self.post(c, "/login", email=email, password="password1"); return r
    def test_flow(self):
        r = self.reg(self.owner, "Olive Owner", "o@x.ph", "owner"); self.assertIn("Venue owner dashboard", r.get_data(as_text=True))
        self.reg(self.cap, "Cap One", "c1@x.ph", "captain"); self.reg(self.cap2, "Cap Two", "c2@x.ph", "captain")
        self.assertIn("Administrator dashboard", self.post(self.adm, "/login", email="admin@playcourt.ph", password="AdminPass!1").get_data(as_text=True))
        # bad inputs / roles
        self.assertIn("already registered", self.post(A.app.test_client(), "/register", name="Zed Z", email="o@x.ph", password="password1", confirm="password1", role="owner").get_data(as_text=True))
        self.assertIn("Choose Team Captain", self.post(A.app.test_client(), "/register", name="Zed Z", email="z@x.ph", password="password1", confirm="password1", role="admin").get_data(as_text=True))
        self.assertIn("wrong password", self.post(A.app.test_client(), "/login", email="o@x.ph", password="nope").get_data(as_text=True))
        self.assertIn("do not match", self.post(A.app.test_client(), "/register", name="Zed Z", email="z@x.ph", password="password1", confirm="password2", role="owner").get_data(as_text=True))
        # CSRF
        self.assertEqual(self.owner.post("/owner/venue", data={"name": "x"}).status_code, 400)
        # owner setup
        self.post(self.owner, "/owner/venue", name="<b>Hoops</b>", address="Tagum", open_h="8", close_h="10")
        self.post(self.owner, "/owner/venue", name="Bad", address="Tagum", open_h="10", close_h="8")
        self.assertEqual(len(A.sqlite3.connect(A.DB).execute("select * from venues").fetchall()), 1)
        r = self.post(self.owner, "/owner/court", venue_id="1", name="Court 1", sport="Basketball", rate="600")
        self.post(self.owner, "/owner/court", venue_id="1", name="Bad", sport="Golf", rate="600")
        self.post(self.owner, "/owner/court", venue_id="1", name="Bad", sport="Futsal", rate="abc")
        self.post(self.owner, "/owner/court", venue_id="1", name="Bad", sport="Futsal", rate="NaN")
        self.assertEqual(A.sqlite3.connect(A.DB).execute("select count(*) from courts").fetchone()[0], 1)
        # XSS escaped, public calendar, home
        self.assertNotIn("<b>Hoops</b>", A.app.test_client().get("/").get_data(as_text=True))
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        pub = A.app.test_client().get("/venue/1?day=" + tomorrow).get_data(as_text=True)
        self.assertIn("Log in to book", pub); self.assertEqual(self.owner.get("/venue/1").status_code, 200)
        db = sqlite3.connect(A.DB); db.row_factory = sqlite3.Row
        slot = db.execute("select id from slots where day=? and hour=8", (tomorrow,)).fetchone()["id"]
        # captain 1 locks slot (pending), captain 2 cannot (no double booking)
        r = self.post(self.cap, "/book", slot_id=slot); self.assertIn("Pay your deposit", r.get_data(as_text=True)); self.assertIn("\u20b1300.00", r.get_data(as_text=True))
        self.assertEqual(db.execute("select status from slots where id=?", (slot,)).fetchone()[0], "pending")
        self.assertIn("no longer available", self.post(self.cap2, "/book", slot_id=slot).get_data(as_text=True))
        self.assertEqual(self.post(A.app.test_client(), "/book", slot_id=slot).status_code, 200)  # login redirect
        # failed payment releases slot
        ref = db.execute("select ref from bookings").fetchone()[0]
        self.assertIn("slot was released", self.post(self.cap, "/pay/" + ref, action="fail").get_data(as_text=True))
        self.assertEqual(db.execute("select status from slots where id=?", (slot,)).fetchone()[0], "open")
        # retry and pay; fee = 4% of 300 = 12
        self.post(self.cap2, "/book", slot_id=slot)
        ref2 = db.execute("select ref from bookings where status='pending'").fetchone()[0]
        self.assertEqual(self.cap.get("/pay/" + ref2).status_code, 404)  # not owner's booking
        self.assertIn("Booking confirmed", self.post(self.cap2, "/pay/" + ref2, action="pay").get_data(as_text=True))
        self.assertEqual(db.execute("select status from slots where id=?", (slot,)).fetchone()[0], "booked")
        b = db.execute("select * from bookings where ref=?", (ref2,)).fetchone(); self.assertEqual((b["deposit"], b["fee"]), (30000, 1200))
        self.assertIn("Confirmed", self.cap2.get("/dashboard").get_data(as_text=True)); self.assertIn("New booking", self.owner.get("/dashboard").get_data(as_text=True))
        self.assertIn("Booked", A.app.test_client().get("/venue/1?day=" + tomorrow).get_data(as_text=True))
        self.assertIn("no longer pending", self.post(self.cap2, "/pay/" + ref2, action="pay").get_data(as_text=True))  # no double charge
        # owner cannot toggle booked; can close open; others cannot touch it
        self.assertIn("cannot be changed", self.post(self.owner, f"/owner/slot/{slot}/toggle").get_data(as_text=True))
        s9 = db.execute("select id from slots where day=? and hour=9", (tomorrow,)).fetchone()["id"]
        self.assertEqual(self.cap.post(f"/owner/slot/{s9}/toggle", data={"t": tok(self.cap)}).status_code, 403)
        self.post(self.owner, f"/owner/slot/{s9}/toggle"); self.assertEqual(db.execute("select status from slots where id=?", (s9,)).fetchone()[0], "closed")
        self.assertIn("no longer available", self.post(self.cap, "/book", slot_id=s9).get_data(as_text=True))
        # hold expiry
        self.post(self.owner, f"/owner/slot/{s9}/toggle"); self.post(self.cap, "/book", slot_id=s9)
        db.execute("update bookings set created='2000-01-01 00:00:00' where status='pending'"); db.commit(); self.cap.get("/")
        self.assertEqual(db.execute("select status from slots where id=?", (s9,)).fetchone()[0], "open")
        self.assertEqual(db.execute("select status from bookings order by id desc limit 1").fetchone()[0], "expired")
        # liga: capacity 2, duplicates, full
        st = (date.today() + timedelta(days=5)).isoformat()
        self.post(self.owner, "/owner/liga", venue_id="1", name="Summer", sport="Basketball", starts=st, fee="1000", max_teams="2")
        self.post(self.owner, "/owner/liga", venue_id="1", name="Old", sport="Basketball", starts="2001-01-01", fee="1000", max_teams="2")
        self.assertEqual(db.execute("select count(*) from ligas").fetchone()[0], 1)
        self.assertIn("Pay your deposit", self.post(self.cap, "/liga/1/join", team="Ballers").get_data(as_text=True))
        self.assertIn("already registered", self.post(self.cap2, "/liga/1/join", team="BALLERS").get_data(as_text=True))
        lref = db.execute("select ref from bookings where kind='liga'").fetchone()[0]
        self.post(self.cap, "/pay/" + lref, action="pay")
        self.post(self.cap2, "/liga/1/join", team="Hawks")
        self.assertIn("Liga is full", self.post(self.cap, "/liga/1/join", team="Third").get_data(as_text=True))
        self.assertIn("Teams 2/2", self.cap.get("/ligas").get_data(as_text=True).replace("&middot;", "").replace("  ", " ") .replace("Teams 2/2", "Teams 2/2"))
        # admin: totals, payout, roles guard
        a = self.adm.get("/dashboard").get_data(as_text=True); self.assertIn("\u20b152.00", a); self.assertIn("\u20b11,248.00", a); self.assertIn("(4%)", a)
        self.assertEqual(self.cap.get("/dashboard").status_code, 200); self.assertEqual(self.owner.post("/admin/payout/1", data={"t": tok(self.owner)}).status_code, 403)
        self.assertIn("released", self.post(self.adm, f"/admin/payout/{b['id']}").get_data(as_text=True).lower())
        self.assertIn("Nothing to release", self.post(self.adm, f"/admin/payout/{b['id']}").get_data(as_text=True))
        # disable account blocks login
        uid = db.execute("select id from users where email='c1@x.ph'").fetchone()[0]; self.post(self.adm, f"/admin/user/{uid}/toggle")
        self.assertEqual(self.cap.get("/dashboard", follow_redirects=False).status_code, 302)
        self.assertIn("disabled", self.post(A.app.test_client(), "/login", email="c1@x.ph", password="password1").get_data(as_text=True))
        self.assertEqual(self.adm.get("/venue/999").status_code, 404)

    def test_z_hardening(self):
        # non-ASCII CSRF token must be a clean 400, not a crash
        c = A.app.test_client(); c.get("/")
        self.assertEqual(c.post("/login", data={"t": "\u00e9"}).status_code, 400)
        # wrong method gets a friendly page
        r = c.get("/logout"); self.assertEqual(r.status_code, 405); self.assertIn("405", r.get_data(as_text=True))
        # open redirect via backslash is blocked
        c2 = A.app.test_client(); self.reg(c2, "Cap Three", "c3@x.ph", "captain")
        c3 = A.app.test_client(); c3.get("/")
        r = c3.post("/login?next=/%5Cevil.com", data={"t": tok(c3), "email": "c3@x.ph", "password": "password1"})
        self.assertNotIn("evil", r.headers["Location"])
        # absurd ids are 404, not 500
        self.assertEqual(c2.post("/book", data={"t": tok(c2), "slot_id": "9" * 30}).status_code, 404)
        # logged-in non-captains are not told to "log in"
        o2 = A.app.test_client(); self.reg(o2, "Other Owner", "o2@x.ph", "owner")
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertNotIn("Log in to book", o2.get("/venue/1?day=" + tomorrow).get_data(as_text=True))
        # slot hoarding is capped at 3 unpaid holds
        db = sqlite3.connect(A.DB)
        days = [(date.today() + timedelta(days=n)).isoformat() for n in (2, 3)]
        for d_ in days: o2.get("/venue/1?day=" + d_)
        ids = [r[0] for r in db.execute("select id from slots where day in (?,?) and status='open' order by day, hour", days)]
        for i in ids[:3]: self.assertIn("Pay your deposit", self.post(c2, "/book", slot_id=i).get_data(as_text=True))
        self.assertIn("unpaid reservations", self.post(c2, "/book", slot_id=ids[3]).get_data(as_text=True))
        # cancelling frees the slot
        ref = db.execute("select ref from bookings where status='pending' and user_id=(select id from users where email='c3@x.ph') limit 1").fetchone()[0]
        self.assertIn("cancelled", self.post(c2, "/pay/" + ref, action="cancel").get_data(as_text=True))
        # guided booking: sport picker -> day/time list
        r = c2.get("/play").get_data(as_text=True); self.assertIn("What do you want to play", r); self.assertIn("Basketball", r)
        r = c2.get("/play/Basketball?day=" + tomorrow).get_data(as_text=True); self.assertIn("Court 1", r); self.assertIn("Hoops", r)
        self.assertEqual(c2.get("/play/Golf").status_code, 404)
        self.assertIn("Log in", A.app.test_client().get("/play/Basketball?day=" + tomorrow).get_data(as_text=True))

    def test_z_showcase(self):
        c = A.app.test_client(); r = c.get("/showcase"); body = r.get_data(as_text=True); self.assertEqual(r.status_code, 200)
        has = os.path.isfile(os.path.join(A.app.static_folder, "models", "tickleballs.glb"))
        if has:
            self.assertIn("<model-viewer", body); self.assertIn("ajax.googleapis.com", r.headers["Content-Security-Policy"]); self.assertIn('nonce="' + re.search(r"nonce-([\w-]+)", r.headers["Content-Security-Policy"]).group(1) + '"', body)
            g = c.get("/static/models/tickleballs.glb", headers={"Range": "bytes=0-3"}); self.assertEqual((g.status_code, g.get_data()), (206, b"glTF")); g.close()
            self.assertIn("3D court tour", c.get("/").get_data(as_text=True))
        else: self.assertIn("not installed", body)
        home = A.app.test_client().get("/"); self.assertNotIn("ajax.googleapis.com", home.headers["Content-Security-Policy"])  # strict CSP everywhere else
        self.assertEqual(c.get("/static/nope.glb").status_code, 404)

    def test_z_features(self):
        c = A.app.test_client(); day = (date.today() + timedelta(days=1)).isoformat()
        # venue search by name/barangay and by max hourly price (Hoops = P600 basketball)
        self.assertIn("Hoops", c.get("/?q=Tagum").get_data(as_text=True).replace("&lt;b&gt;", "").replace("&lt;/b&gt;", ""))
        self.assertIn("No venues match", c.get("/?q=zzzz-none").get_data(as_text=True)); self.assertIn("No venues match", c.get("/?max=100").get_data(as_text=True))
        self.assertNotIn("No venues match", c.get("/?max=700").get_data(as_text=True)); self.assertEqual(c.get("/?max=abc&q=%25").status_code, 200)
        # calendar has previous/next day links inside the 30-day window
        v = c.get("/venue/1?day=" + day).get_data(as_text=True); self.assertIn("Previous day", v); self.assertIn("Next day", v)
        # venue hours: open must be before close and inside 0-24 (a broken check once let these through)
        o = A.app.test_client(); self.reg(o, "Hours Owner", "hours@x.ph", "owner"); n = lambda: A.sqlite3.connect(A.DB).execute("select count(*) from venues").fetchone()[0]; before = n()
        for oh, ch in (("10", "8"), ("8", "99999"), ("0", "0"), ("-3", "5")): self.post(o, "/owner/venue", name="Hours Hall", address="Tagum", open_h=oh, close_h=ch)
        self.assertEqual(n(), before); self.post(o, "/owner/venue", name="Hours Hall", address="Tagum", open_h="0", close_h="24"); self.assertEqual(n(), before + 1)
        # AM/PM dropdowns, and a 12 AM to 12 AM venue is shown as open 24 hours
        d = o.get("/dashboard").get_data(as_text=True)
        for x in ("12:00 AM (midnight)", "1:00 AM", "11:00 AM", "12:00 PM (noon)", "11:00 PM", "12:00 AM (midnight, end of day)", 'value="24"'): self.assertIn(x, d)
        self.assertNotIn('type="number" name="open_h"', d)
        hid = A.sqlite3.connect(A.DB).execute("select id from venues where name='Hours Hall'").fetchone()[0]
        self.assertIn("Open 24 hours", o.get("/venue/%d" % hid).get_data(as_text=True))
        self.post(o, "/owner/venue", name="Day Hall", address="Tagum", open_h="13", close_h="23")
        self.assertIn("Open 1:00 PM to 11:00 PM", o.get("/venue/%d" % (hid + 1)).get_data(as_text=True))
        # book -> pay -> confirmation page with receipt, dashboard shows it under upcoming games
        k = A.app.test_client(); self.reg(k, "Cap Four", "c4@x.ph", "captain"); db = sqlite3.connect(A.DB)
        sid = db.execute("select id from slots where day=? and status='open' and hour=9", (day,)).fetchone()
        sid = sid[0] if sid else db.execute("select id from slots where day=? and status='open' limit 1", (day,)).fetchone()[0]
        self.assertIn("min left", self.post(k, "/book", slot_id=sid).get_data(as_text=True))
        ref = db.execute("select ref from bookings where user_id=(select id from users where email='c4@x.ph')").fetchone()[0]
        r = self.post(k, "/pay/" + ref, action="pay"); self.assertIn("You're booked", r.get_data(as_text=True))
        self.assertEqual(k.get("/booked/" + ref).status_code, 200); self.assertEqual(A.app.test_client().get("/booked/" + ref).status_code, 302)
        self.assertIn(ref, k.get("/dashboard").get_data(as_text=True))
        # owner and admin income reports can be filtered by month; junk months are ignored
        month = date.today().strftime("%Y-%m"); self.assertEqual(self.adm.get("/dashboard?month=" + month).status_code, 200); self.assertEqual(self.adm.get("/dashboard?month=junk").status_code, 200)
        self.assertEqual(self.owner.get("/dashboard?month=" + month).status_code, 200)
        # liga page lists registered teams
        self.assertIn("Registered teams", self.cap.get("/ligas").get_data(as_text=True))
        # password show/hide script runs only through the per-request nonce
        r = A.app.test_client().get("/login"); nonce = re.search(r'<script nonce="([^"]+)"', r.get_data(as_text=True)).group(1); self.assertIn("'nonce-%s'" % nonce, r.headers["Content-Security-Policy"])

    def test_z_email(self):
        import json, urllib.error
        from unittest import mock
        outbox = []
        def fake(to, subject, text, html): outbox.append({"to": to, "subject": subject, "text": text, "html": html}); return True
        link = lambda m, kind: re.search(r"https://play\.example/%s/([\w-]+)" % kind, m["text"]).group(1)
        db = lambda: A.sqlite3.connect(A.DB)
        def sql(q, *a):
            d = db(); d.execute(q, a); d.commit(); d.close()
        reg = lambda c, name, email, pw="password1", role="captain": self.post(c, "/register", name=name, email=email, password=pw, confirm=pw, role=role)
        with mock.patch.multiple(A, MAIL_FROM="noreply@play.example", BREVO_KEY="key", BASE_URL="https://play.example", send_mail=fake):
            # 1. sign-up emails a confirmation link (no recovery code on screen) and the account starts unconfirmed
            c = A.app.test_client(); t = reg(c, "Vera Verify", "vera@x.ph").get_data(as_text=True)
            self.assertIn("Check your email", t); self.assertIn("vera@x.ph", t); self.assertNotIn("Save your recovery code", t)
            self.assertEqual((len(outbox), outbox[0]["to"]), (1, "vera@x.ph")); tok = link(outbox[0], "verify")
            self.assertEqual(db().execute("select verified, recovery from users where email='vera@x.ph'").fetchone(), (0, None))
            self.assertEqual(db().execute("select count(*) from email_tokens where token=?", (tok,)).fetchone()[0], 0)   # stored hashed, never raw
            # 2. right password but unconfirmed: no login
            self.assertIn("confirm your email", self.post(c, "/login", email="vera@x.ph", password="password1").get_data(as_text=True)); self.assertEqual(c.get("/dashboard").status_code, 302)
            # 3. junk link rejected, real link works, opening it twice is harmless, then login works
            self.assertEqual(c.get("/verify/not-a-real-token").status_code, 400)
            self.assertIn("Email confirmed", c.get("/verify/" + tok, follow_redirects=True).get_data(as_text=True))
            self.assertIn("Email confirmed", c.get("/verify/" + tok, follow_redirects=True).get_data(as_text=True))
            self.assertIn("dashboard", self.post(c, "/login", email="vera@x.ph", password="password1").get_data(as_text=True).lower())
            # 4. a confirmed address cannot be claimed again
            self.assertIn("already registered", reg(A.app.test_client(), "Imposter", "vera@x.ph", role="owner").get_data(as_text=True))
            # 5. nobody can pre-register someone else's email: the real owner's sign-up replaces it and kills the older link
            reg(A.app.test_client(), "Attacker", "victim@x.ph", pw="attackerpw1", role="owner"); old = link(outbox[-1], "verify"); n = len(outbox)
            sql("update email_tokens set created='2000-01-01 00:00:00'")
            reg(A.app.test_client(), "Real Victim", "victim@x.ph", pw="victimpw12"); new = link(outbox[-1], "verify")
            self.assertEqual(len(outbox), n + 1); self.assertNotEqual(old, new); self.assertEqual(A.app.test_client().get("/verify/" + old).status_code, 400)
            A.app.test_client().get("/verify/" + new)
            self.assertEqual(db().execute("select name, role, verified from users where email='victim@x.ph'").fetchone(), ("Real Victim", "captain", 1))
            self.assertIn("dashboard", self.post(A.app.test_client(), "/login", email="victim@x.ph", password="victimpw12").get_data(as_text=True).lower())
            self.assertIn("wrong password", self.post(A.app.test_client(), "/login", email="victim@x.ph", password="attackerpw1").get_data(as_text=True))
            # 6. no mail-bombing: a second sign-up within a minute sends nothing; Resend works after the cooldown and kills the older link
            reg(A.app.test_client(), "Spam Target", "spam@x.ph"); first = link(outbox[-1], "verify"); n = len(outbox)
            self.assertIn("just emailed", reg(A.app.test_client(), "Spam Target", "spam@x.ph").get_data(as_text=True)); self.assertEqual(len(outbox), n)
            r = A.app.test_client(); self.post(r, "/resend", email="spam@x.ph"); self.assertEqual(len(outbox), n)   # still inside the cooldown
            sql("update email_tokens set created='2000-01-01 00:00:00'")
            self.assertIn("Check your email", self.post(r, "/resend", email="spam@x.ph").get_data(as_text=True)); self.assertEqual(len(outbox), n + 1)
            second = link(outbox[-1], "verify"); self.assertEqual(A.app.test_client().get("/verify/" + first).status_code, 400)
            # unknown and already-confirmed addresses get the same page and no email
            n = len(outbox); self.post(r, "/resend", email="nobody@x.ph"); self.post(r, "/resend", email="vera@x.ph"); self.assertEqual(len(outbox), n)
            # 7. expired link
            sql("update email_tokens set expires='2000-01-01 00:00:00'"); self.assertEqual(A.app.test_client().get("/verify/" + second).status_code, 400)
            # 8. forgot password by email: unknown address silent, unconfirmed address gets a confirmation link, confirmed gets a reset link
            f = A.app.test_client(); n = len(outbox)
            self.assertIn("we sent a link", self.post(f, "/forgot", mode="link", email="nobody@x.ph").get_data(as_text=True)); self.assertEqual(len(outbox), n)
            sql("update email_tokens set created='2000-01-01 00:00:00'"); self.post(f, "/forgot", mode="link", email="spam@x.ph")
            self.assertEqual(len(outbox), n + 1); self.assertIn("/verify/", outbox[-1]["text"])
            self.post(f, "/forgot", mode="link", email="vera@x.ph"); self.assertEqual(len(outbox), n + 2); rt = link(outbox[-1], "reset")
            self.post(f, "/forgot", mode="link", email="vera@x.ph"); self.assertEqual(len(outbox), n + 2)   # cooldown
            self.assertIn("Choose a new password", f.get("/reset/" + rt).get_data(as_text=True))
            self.assertIn("recovery code", self.post(f, "/reset/" + rt, password="brandnewpw1", confirm="brandnewpw1").get_data(as_text=True).lower())
            self.assertIn("Link expired", f.get("/reset/" + rt).get_data(as_text=True))   # one use only
            self.assertIn("dashboard", self.post(A.app.test_client(), "/login", email="vera@x.ph", password="brandnewpw1").get_data(as_text=True).lower())
            # 9. admin can confirm an email by hand and sees who is unconfirmed
            self.assertIn("Unconfirmed", self.adm.get("/dashboard").get_data(as_text=True))
            uid = db().execute("select id from users where email='spam@x.ph'").fetchone()[0]; self.post(self.adm, "/admin/user/%d/verify" % uid)
            self.assertEqual(db().execute("select verified from users where id=?", (uid,)).fetchone()[0], 1)
            self.assertNotIn("Email is not set up", self.adm.get("/dashboard").get_data(as_text=True))
            # 10. links come from PLAYCOURT_BASE_URL, never from the Host header
            with A.app.test_request_context("/", base_url="http://evil.example"): self.assertEqual(A.site_url("/x"), "https://play.example/x")
        with A.app.test_request_context("/", base_url="http://evil.example"): self.assertIsNone(A.site_url("/x")); self.assertFalse(A.mail_ready())
        with A.app.test_request_context("/", base_url="http://localhost:5000"): self.assertEqual(A.site_url("/x"), "http://localhost:5000/x")
        self.assertIn("Email is not set up", self.adm.get("/dashboard").get_data(as_text=True))
        # 11. the email service call: Brevo's HTTPS API (works on Render's free plan), and a failure never crashes sign-up
        class R:
            status = 201
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch.multiple(A, MAIL_FROM="a@b.co", BREVO_KEY="secret-key"), mock.patch("urllib.request.urlopen", return_value=R()) as uo:
            self.assertTrue(A.send_mail("to@x.ph", "Subj", "Text", "<b>H</b>")); rq = uo.call_args[0][0]; body = json.loads(rq.data)
            self.assertEqual((rq.full_url, rq.get_header("Api-key")), ("https://api.brevo.com/v3/smtp/email", "secret-key"))
            self.assertEqual((body["sender"]["email"], body["to"], body["subject"]), ("a@b.co", [{"email": "to@x.ph"}], "Subj"))
        with mock.patch.multiple(A, MAIL_FROM="a@b.co", BREVO_KEY="secret-key"), mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            self.assertFalse(A.send_mail("to@x.ph", "Subj", "Text", "<b>H</b>"))
        with mock.patch.multiple(A, MAIL_FROM="a@b.co", BREVO_KEY="", SMTP_HOST="smtp.example", SMTP_PORT=587, SMTP_USER="u", SMTP_PASS="p"), mock.patch("smtplib.SMTP") as S:
            self.assertTrue(A.send_mail("to@x.ph", "Subj", "Text", "<b>H</b>")); srv = S.return_value.__enter__.return_value
            self.assertTrue(srv.starttls.called and srv.login.called and srv.send_message.called)
        with mock.patch.multiple(A, MAIL_FROM="noreply@play.example", BREVO_KEY="key", BASE_URL="https://play.example", send_mail=lambda *a: False):   # service down at sign-up
            self.assertIn("could not be sent", reg(A.app.test_client(), "Down Dora", "dora@x.ph").get_data(as_text=True))
if __name__ == "__main__": unittest.main(verbosity=2)
