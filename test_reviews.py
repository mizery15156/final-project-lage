"""Tests for venue reviews and star ratings.

Rules being checked:
  * only a captain who has PLAYED at a venue (paid court booking whose time has started) can review it
  * one review per captain per venue; posting again updates it
  * the venue owner is notified about a new review (not about edits)
  * the author can delete their review, the admin can delete any review, nobody else can
  * the average shows on the venue page and on the venue cards
  * review text is escaped, so nobody can inject HTML into the page

These tests use their own empty database, so they never touch the data used by test_playcourt.py.

Run:  python -m unittest test_reviews
"""
import os, sqlite3, tempfile, unittest
from unittest import mock

os.environ.setdefault("PLAYCOURT_DB", os.path.join(tempfile.mkdtemp(), "reviews-first.db"))
os.environ.setdefault("PLAYCOURT_ADMIN_PASSWORD", "AdminPass!1")
import app as A


class StarBarTests(unittest.TestCase):
    FULL, EMPTY = "\u2605", "\u2606"

    def test_star_bar_rounds_to_the_nearest_star(self):
        cases = {0: 0, None: 0, 1: 1, 2.4: 2, 2.5: 3, 4.4: 4, 4.5: 5, 5: 5}
        for rating, filled in cases.items():
            with self.subTest(rating=rating):
                self.assertEqual(A.star_bar(rating), self.FULL * filled + self.EMPTY * (5 - filled))

    def test_star_bar_is_always_five_characters(self):
        for rating in (-3, 0, 1.7, 5, 9):
            self.assertEqual(len(A.star_bar(rating)), 5)


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patcher = mock.patch.object(A, "DB", os.path.join(tempfile.mkdtemp(), "reviews.db"))   # fresh database just for these tests
        cls.patcher.start()
        A.init()
        A.app.config["TESTING"] = True
        db = sqlite3.connect(A.DB)
        pw = A.generate_password_hash("password1")
        user = lambda name, email, role: db.execute("INSERT INTO users(name,email,pw,role) VALUES(?,?,?,?)", (name, email, pw, role)).lastrowid
        cls.owner_id = user("Olive Owner", "rv-owner@x.ph", "owner")
        cls.ana, cls.ben = user("Ana Player", "rv-ana@x.ph", "captain"), user("Ben Player", "rv-ben@x.ph", "captain")
        cls.cy, cls.dee = user("Cy Newbie", "rv-cy@x.ph", "captain"), user("Dee Pending", "rv-dee@x.ph", "captain")
        user("Ada Admin", "rv-admin@x.ph", "admin")
        cls.venue = db.execute("INSERT INTO venues(owner_id,name,address,open_h,close_h) VALUES(?,?,?,8,22)", (cls.owner_id, "Review Hall", "Tagum City")).lastrowid
        cls.other_venue = db.execute("INSERT INTO venues(owner_id,name,address,open_h,close_h) VALUES(?,?,?,8,22)", (cls.owner_id, "Empty Hall", "Tagum City")).lastrowid
        court = db.execute("INSERT INTO courts(venue_id,name,sport,rate) VALUES(?,?,?,60000)", (cls.venue, "Court A", "Basketball")).lastrowid
        db.execute("INSERT INTO courts(venue_id,name,sport,rate) VALUES(?,?,?,60000)", (cls.other_venue, "Court B", "Futsal"))
        n = [0]
        def booking(user_id, day, status):
            n[0] += 1
            slot = db.execute("INSERT INTO slots(court_id,day,hour,status) VALUES(?,?,?,?)", (court, day, 9, "booked" if status == "paid" else "pending")).lastrowid
            db.execute("INSERT INTO bookings(ref,user_id,owner_id,venue_id,kind,slot_id,label,deposit,fee,status,created) VALUES(?,?,?,?,?,?,?,30000,1200,?,?)",
                       ("PC-RV%06d" % n[0], user_id, cls.owner_id, cls.venue, "court", slot, "x", status, A.now()))
        booking(cls.ana, "2020-01-15", "paid")      # played in the past  -> may review
        booking(cls.ben, "2020-01-16", "paid")      # played in the past  -> may review
        booking(cls.cy, "2030-01-15", "paid")       # game is in the future -> may not review yet
        booking(cls.dee, "2020-01-17", "pending")   # never paid          -> may not review
        db.commit(); db.close()
        cls.c = {k: cls.login(e) for k, e in dict(ana="rv-ana", ben="rv-ben", cy="rv-cy", dee="rv-dee", owner="rv-owner", admin="rv-admin").items()}

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop()

    @staticmethod
    def login(name):
        c = A.app.test_client(); c.get("/")
        with c.session_transaction() as s: t = s.setdefault("t", "x")
        c.post("/login", data={"t": t, "email": name + "@x.ph", "password": "password1"})
        return c

    @staticmethod
    def post(client, url, **data):
        with client.session_transaction() as s: t = s.setdefault("t", "x")
        return client.post(url, data=dict(data, t=t))

    def rows(self, venue=None):
        db = sqlite3.connect(A.DB); db.row_factory = sqlite3.Row
        out = db.execute("SELECT * FROM reviews WHERE venue_id=? ORDER BY id", (venue or self.venue,)).fetchall(); db.close()
        return out

    def notes(self, user_id):
        db = sqlite3.connect(A.DB)
        out = [r[0] for r in db.execute("SELECT msg FROM notes WHERE user_id=?", (user_id,))]; db.close()
        return out

    def review(self, who, stars="5", body="", venue=None):
        return self.post(self.c[who], "/venue/%d/review" % (venue or self.venue), stars=stars, body=body)

    def clear(self):
        db = sqlite3.connect(A.DB); db.execute("DELETE FROM reviews"); db.execute("DELETE FROM notes"); db.commit(); db.close()

    def setUp(self):
        self.clear()

    # ------------------------------------------------------------ who may review
    def test_player_can_post_a_review_and_owner_is_notified(self):
        r = self.review("ana", "4", "Great lights")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/venue/%d#reviews" % self.venue))
        rows = self.rows()
        self.assertEqual((len(rows), rows[0]["stars"], rows[0]["body"], rows[0]["user_id"]), (1, 4, "Great lights", self.ana))
        self.assertEqual(self.notes(self.owner_id), ["New review for Review Hall: 4 out of 5 stars."])

    def test_comment_is_optional(self):
        self.review("ana", "3")
        self.assertIsNone(self.rows()[0]["body"])

    def test_captain_who_has_not_played_cannot_review(self):
        for who in ("cy", "dee"):     # future booking / unpaid booking
            with self.subTest(who=who):
                self.review(who, "5", "never played")
                self.assertEqual(self.rows(), [])

    def test_captain_cannot_review_a_venue_they_never_booked(self):
        self.review("ana", "5", venue=self.other_venue)
        self.assertEqual(self.rows(self.other_venue), [])

    def test_owner_and_logged_out_visitor_cannot_review(self):
        self.assertEqual(self.review("owner", "5").status_code, 403)
        r = A.app.test_client().post("/venue/%d/review" % self.venue, data={"stars": "5"})
        self.assertIn(r.status_code, (302, 400))
        self.assertEqual(self.rows(), [])

    def test_bad_input_is_rejected(self):
        for stars, body in (("0", ""), ("6", ""), ("abc", ""), ("", ""), ("5", "x" * (A.REVIEW_MAX + 1))):
            with self.subTest(stars=stars, body_len=len(body)):
                self.review("ana", stars, body)
                self.assertEqual(self.rows(), [])

    def test_unknown_venue_is_404(self):
        self.assertEqual(self.review("ana", "5", venue=9999).status_code, 404)

    def test_review_needs_the_csrf_token(self):
        r = self.c["ana"].post("/venue/%d/review" % self.venue, data={"stars": "5"})   # no token
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.rows(), [])

    # ------------------------------------------------------------ one review each, editing
    def test_posting_again_updates_instead_of_adding_a_second_review(self):
        self.review("ana", "2", "meh")
        self.review("ana", "5", "much better now")
        rows = self.rows()
        self.assertEqual((len(rows), rows[0]["stars"], rows[0]["body"]), (1, 5, "much better now"))
        self.assertEqual(len(self.notes(self.owner_id)), 1)     # the owner is told about the new review only, not the edit

    def test_each_player_gets_their_own_review_and_the_average_is_right(self):
        self.review("ana", "5"); self.review("ben", "4")
        self.assertEqual(A.app.test_client().get("/venue/%d" % self.venue).get_data(as_text=True).count('class="box rv"'), 2)
        with A.app.test_request_context():
            self.assertEqual(A.rating_of(self.venue), {"n": 2, "avg": 4.5})
            self.assertEqual(A.rating_of(self.other_venue), {"n": 0, "avg": 0})

    # ------------------------------------------------------------ deleting
    def test_author_can_delete_their_own_review(self):
        self.review("ana", "5"); rid = self.rows()[0]["id"]
        r = self.post(self.c["ana"], "/review/%d/delete" % rid)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.rows(), [])

    def test_other_captain_and_owner_cannot_delete_it(self):
        self.review("ana", "5"); rid = self.rows()[0]["id"]
        for who in ("ben", "owner"):
            with self.subTest(who=who):
                self.assertEqual(self.post(self.c[who], "/review/%d/delete" % rid).status_code, 403)
        self.assertEqual(len(self.rows()), 1)

    def test_admin_can_delete_any_review(self):
        self.review("ana", "1", "rude"); rid = self.rows()[0]["id"]
        self.assertEqual(self.post(self.c["admin"], "/review/%d/delete" % rid).status_code, 302)
        self.assertEqual(self.rows(), [])

    def test_deleting_a_missing_review_is_404(self):
        self.assertEqual(self.post(self.c["admin"], "/review/9999/delete").status_code, 404)

    # ------------------------------------------------------------ what people see
    def page(self, who=None, venue=None):
        client = self.c[who] if who else A.app.test_client()
        return client.get("/venue/%d" % (venue or self.venue)).get_data(as_text=True)

    def test_venue_page_shows_average_text_and_author(self):
        self.review("ana", "4", "Great lights")
        html = self.page()
        self.assertIn("4.0 out of 5 stars", html)
        self.assertIn("1 review", html)
        self.assertIn("Great lights", html)
        self.assertIn("Ana Player", html)

    def test_venue_without_reviews_says_so(self):
        html = self.page(venue=self.other_venue)
        self.assertIn("No reviews yet", html)

    def test_review_form_is_only_offered_to_captains_who_played(self):
        self.assertIn("Rate this venue", self.page("ana"))
        self.assertNotIn("Rate this venue", self.page("cy"))
        self.assertIn("after you have played here", self.page("cy"))
        self.assertNotIn("Rate this venue", self.page("owner"))
        self.assertNotIn("Rate this venue", self.page())
        self.assertIn("Log in", self.page())

    def test_form_is_prefilled_when_editing(self):
        self.review("ana", "2", "needs work")
        html = self.page("ana")
        self.assertIn("Update your review", html)
        self.assertIn("needs work", html)
        self.assertRegex(html, r'<option value="2" selected>')

    def test_delete_button_only_for_author_and_admin(self):
        self.review("ana", "5", "nice")
        self.assertIn("Delete review", self.page("ana"))
        self.assertIn("Delete review", self.page("admin"))
        self.assertNotIn("Delete review", self.page("ben"))
        self.assertNotIn("Delete review", self.page())

    def test_review_text_is_escaped(self):
        self.review("ana", "5", "<script>alert(1)</script><b>bold</b>")
        html = self.page()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_rating_shows_on_venue_cards(self):
        self.review("ana", "5"); self.review("ben", "4")
        for url in ("/", "/discover", "/search?q=Review"):
            with self.subTest(url=url):
                html = A.app.test_client().get(url).get_data(as_text=True)
                self.assertIn("4.5 out of 5 stars", html)
                self.assertIn("(2)", html)
        self.assertNotIn("out of 5 stars", A.app.test_client().get("/search?q=Empty").get_data(as_text=True))   # no reviews, no stars


if __name__ == "__main__":
    unittest.main(verbosity=2)
