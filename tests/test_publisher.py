import datetime as dt
import json
import random
import tempfile
from types import SimpleNamespace
from pathlib import Path
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from world import WIDE, CONFIG, GOOD, HOURS, KEY, PRIVATE, TZ, Crash, World, meta
from kite import platforms, core, gates
from kite.core import LATE, PLATFORMS, UTC, Box, Stop, current_slot, iso, slots_between
from kite.net import Resp
from kite.publisher import Publisher

MIN = dt.timedelta(minutes=1)
START = dt.datetime(2026, 6, 1, tzinfo=UTC)
SLOTS = slots_between(CONFIG, START, START + dt.timedelta(days=12))


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(gates, "measure", lambda path: dict(GOOD))
        p.start()
        self.addCleanup(p.stop)
        self.worlds = []

    def world(self, items=0, **kw):
        w = World(iso(SLOTS[0] - 60 * MIN), **kw)
        self.worlds.append(w)
        w.ids = [w.add(i) for i in range(1, items + 1)]
        return w

    def tearDown(self):
        for w in self.worlds:                       # after every test: nothing private in any run log
            for word in PRIVATE:
                self.assertNotIn(word, w.log)

    def settle(self, w, slot=0):
        for m in (20, 41, 71, 101, 131, 161):
            w.cmd(at=SLOTS[slot] + m * MIN)

    def one_each(self, w, numbers):
        self.assertEqual(w.live(), {p: numbers for p in PLATFORMS})


class LostFacebook(unittest.TestCase):
    """The Facebook steps on their own. In a full run a second safeguard hides a fault in the first, so each is tested alone."""

    def one(self, folder, **says):
        class F(platforms.Facebook):
            videos = "v"

            def __init__(self):
                self.clock, self.asked_for, self.sent = SimpleNamespace(sleep=lambda n: None), [], says.get("phase")

            def post_form(self, url, d):
                return {"video_id": "1", "upload_session_id": "s", "start_offset": "0", "end_offset": "4"} if d["upload_phase"] == "start" else {"success": True}

            def part(self, fields, chunk):
                self.asked_for.append(fields["start_offset"])
                x = says["parts"].pop(0)
                if isinstance(x, Exception):
                    raise x
                return {"start_offset": x[0], "end_offset": x[1]}

            def state(self, vid):
                return says["state"]

            def label(self, item, r):
                return {}
        film = Path(folder) / "f.mp4"
        film.write_bytes(b"12345678")
        return F(), SimpleNamespace(video=film, meta={"title": "t", "ai_generated": False}, text=lambda p: "w")

    def test_steps(self):
        with tempfile.TemporaryDirectory() as t:
            f, item = self.one(t, parts=[(4, 8), platforms.Unsure(), (8, 8)], state="published")
            f.post(item, {}, lambda: None)                                          # one lost part is sent again
            self.assertEqual(f.asked_for, [0, 4, 4])
            f, item = self.one(t, parts=[(4, 4)], state="published")
            with self.assertRaises(platforms.Refused):                              # an "ok" for half the film
                f.post(item, r := {}, lambda: None)
            self.assertNotIn("asked", r)
            f, item = self.one(t, parts=[(4, 8), (8, 8)], state="failed")
            with self.assertRaises(platforms.Doubt):                                # "failed" after the finish is not proof
                f.post(item, {}, lambda: None)
            for r, phase, want in (({"asked": True}, "in_progress", platforms.DOUBT), ({}, "in_progress", platforms.NOT), ({}, "complete", platforms.DOUBT), ({}, None, platforms.DOUBT)):
                f, item = self.one(t, state="failed", phase=phase)
                self.assertEqual(f.lookup(item, {"vid": "1", **r}), want, (r, phase))


class Slots(Base):
    def test_clock_changes(self):
        """Every local day of a year has its slots at the set wall-clock hours, across both clock changes."""
        zones = {TZ, "Europe/London", "America/New_York"}
        for name in zones:
            hours = HOURS if name == TZ else [3, 11, 19]
            cfg = {**CONFIG, "timezone": name, "slot_hours": hours}
            z = ZoneInfo(name)
            got = slots_between(cfg, dt.datetime(2026, 1, 1, tzinfo=UTC), dt.datetime(2027, 1, 1, tzinfo=UTC))
            self.assertIn(len(got), range(365 * len(hours) - 1, 365 * len(hours) + 2))
            self.assertEqual({t.astimezone(z).hour for t in got}, set(hours))
            self.assertEqual(len({(t.astimezone(z).date(), t.astimezone(z).hour) for t in got}), len(got))
            gaps = {b - a for a, b in zip(got, got[1:])}
            normal = {dt.timedelta(hours=(b - a) % 24) for a, b in zip(hours, hours[1:] + hours[:1])}
            odd = {g for g in gaps if g not in normal}
            self.assertTrue(odd)                    # the two change nights are there
            self.assertLessEqual(max(gaps) - min(gaps), dt.timedelta(hours=2))
            self.assertGreater(min(gaps), LATE)
            self.assertEqual(len({t.astimezone(z).utcoffset() for t in got}), 2)

    def test_chosen_days_only(self):
        cfg = {**CONFIG, "timezone": "Europe/London", "slot_hours": [20], "slot_days": [2, 5]}
        got = slots_between(cfg, dt.datetime(2026, 1, 1, tzinfo=UTC), dt.datetime(2027, 1, 1, tzinfo=UTC))
        self.assertEqual({(t.astimezone(ZoneInfo("Europe/London")).weekday(), t.astimezone(ZoneInfo("Europe/London")).hour) for t in got}, {(2, 20), (5, 20)})
        self.assertIn(len(got), (104, 105, 106))
        for h in range(24 * 15):                    # there is always a slot before and after, never a day off taken for one
            now = START + dt.timedelta(hours=h)
            a, b = current_slot(cfg, now), core.next_slot(cfg, now)
            self.assertTrue(a <= now < b and a in got and b in got)

    def test_one_film_a_week(self):
        w = self.world(4)
        w.config["slot_days"] = [SLOTS[0].astimezone(ZoneInfo(TZ)).weekday()]
        w.config["slot_hours"] = [HOURS[0]]
        for s in SLOTS[:33:3]:                      # eleven days, one hour a day
            for m in (0, 20, 41):
                w.cmd(at=s + m * MIN)
        self.one_each(w, [1, 2])

    def test_ticks_across_both_changes(self):
        z = ZoneInfo(TZ)
        days = [dt.datetime(2026, 1, 1, 12, tzinfo=UTC) + dt.timedelta(days=i) for i in range(365)]
        changes = [a for a, b in zip(days, days[1:]) if a.astimezone(z).utcoffset() != b.astimezone(z).utcoffset()]
        self.assertEqual(len(changes), 2)
        for c in changes:
            slots = slots_between(CONFIG, c - dt.timedelta(days=1), c + dt.timedelta(days=2))
            w = World(iso(slots[0] - 60 * MIN))
            self.worlds.append(w)
            for i in range(len(slots)):
                w.add(i)
            for s in slots:
                w.cmd(at=s)
                w.cmd(at=s + 20 * MIN)
            self.one_each(w, list(range(len(slots))))

    def test_bad_settings(self):
        for bad in ({"slot_hours": [7, 9, 23]}, {"slot_hours": [23, 7]}, {"timezone": "Nowhere/X"}, {"meta_app_live": "yes"}, {"extra": 1}, {"fb_control_url": "FILL ME"}):
            with self.assertRaises(Stop):
                core.read_config(json.dumps({**CONFIG, **bad}))
        w = self.world()
        w.config = {}
        self.assertEqual(w.cmd(), 1)
        self.assertIn("config_invalid", w.last)


class TwoKinds(Base):
    """Films and Shorts: each slot takes its own kind only."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(gates, "measure", lambda path: {**GOOD, "seconds": 45.0 if b"tiny" in Path(path).read_bytes() else 540.0})
        p.start()
        self.addCleanup(p.stop)

    def two(self, films=(), shorts=()):
        """One film hour and two Short hours a day, films on one weekday only."""
        w = World("2026-06-01T00:00:00Z")           # a Monday
        self.worlds.append(w)
        w.config.update(timezone="Asia/Bangkok", slot_hours=[20], slot_days=[2], short_hours=[7, 12, 16])
        for n in shorts:
            w.add(n, video=b"tiny %d" % n, kind="short")
        for n in films:
            w.add(n)
        return w

    def at(self, w, day, hour, minute=0):
        return w.cmd(at=dt.datetime(2026, 6, day, hour, minute, tzinfo=ZoneInfo("Asia/Bangkok")).astimezone(UTC))

    def test_a_week(self):
        w = self.two(films=[91, 92], shorts=range(1, 25))       # Shorts first in the queue, more than a week of them
        for day in range(2, 9):                     # Tuesday to Monday
            for h in (7, 12, 16, 20):
                for m in (0, 20, 41):
                    self.at(w, day, h, m)
        self.one_each(w, [*range(1, 22), 91])       # one film, on Wednesday, although 21 Shorts were ahead of it

    def test_neither_takes_the_other_slot(self):
        w = self.two(films=[91])
        for h in (7, 12, 16):
            self.at(w, 3, h)
        self.one_each(w, [])
        self.assertTrue(any("No short is ready" in t for t in w.sent))
        self.at(w, 3, 20)
        self.one_each(w, [91])
        w = self.two(shorts=[1])
        self.at(w, 3, 20)
        self.one_each(w, [])
        self.assertTrue(any("No film is ready" in t for t in w.sent))
        self.at(w, 4, 7)
        self.one_each(w, [1])

    def test_stock_is_counted_by_kind(self):
        w = self.two(films=range(90, 99), shorts=[1, 2, 3])
        self.at(w, 2, 7)
        self.assertTrue(any("Short videos still waiting after this one: 2" in t for t in w.sent))
        w.cmd("status")
        self.assertIn("days_left 63", w.last)       # nine films, one a week
        self.assertIn("days_left_short 0", w.last)
        n = len(w.sent)
        self.at(w, 3, 20)
        self.assertFalse(any("Film videos" in t for t in w.sent[n:]))

    def trouble(self, w, item, times):
        """GitHub answers 503 for this item's small file, this many times."""
        rel = next(r for r in w.rel.values() if r["tag_name"] == "q-" + item)
        n, real, left = next(a["id"] for a in rel["assets"] if a["name"] == "item.enc"), w.http, [times]

        def http(method, url, *a, **k):
            if url.endswith(f"/releases/assets/{n}") and left[0]:
                left[0] -= 1
                return Resp(503, {}, b"")
            return real(method, url, *a, **k)
        w.http = http

    def test_github_trouble_never_mixes_them(self):
        for times in (4, 8, 400):
            w = self.two()
            film = w.add(91)
            for n in (1, 2):
                w.add(n, video=b"tiny %d" % n, kind="short")
            self.trouble(w, film, times)
            self.at(w, 2, 7)
            self.one_each(w, [])                    # it waits: the first in the queue may be a Short
            self.at(w, 2, 7, 20)
            self.one_each(w, [1])                   # one item nobody can read does not hold up the rest
            self.assertFalse(any("No short" in t or "No film" in t for t in w.sent))

    def test_last_look(self):
        """Even if the first look was wrong, the full item is compared with the slot before anything is sent."""
        w = self.two(films=[91])                    # the film is first in the queue
        w.add(1, video=b"tiny 1", kind="short")
        with mock.patch.object(Publisher, "kind", lambda self, q: None):
            self.at(w, 2, 7)
        self.one_each(w, [1])

    def test_stock_unknown_is_not_low(self):
        w = self.two(shorts=[1])
        self.trouble(w, w.add(2, video=b"tiny 2", kind="short"), 400)
        self.at(w, 2, 7)
        self.one_each(w, [1])
        self.assertFalse(any("still waiting" in t for t in w.sent))

    def test_length_must_fit_the_kind(self):
        w = self.two()
        with self.assertRaises(SystemExit) as e:
            w.add(1, video=b"tiny")                 # 45 seconds, called a film
        self.assertIn("wrong_kind_for_length", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            w.add(1, kind="short")                  # nine minutes, called a Short
        self.assertIn("wrong_kind_for_length", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            w.add(1, kind="reel")
        self.assertIn("bad_shape", str(e.exception))
        for s, kind, bad in ((89.9, "short", 0), (90.0, "short", 1), (89.9, "film", 1), (90.0, "film", 0)):
            with tempfile.TemporaryDirectory() as t:
                (Path(t) / "v.mp4").write_bytes(b"\0\0\0\x08moov")
                self.assertEqual(gates.file_problems(Path(t) / "v.mp4", measured={**GOOD, "seconds": s}, kind=kind), ["wrong_kind_for_length"] * bad)

    def test_dry_run_shows_both(self):
        w = self.two(films=[91], shorts=[1])
        w.enabled = "no"
        w.cmd("dry-run")
        self.assertEqual(w.last.count("would_post"), 8)
        self.at(w, 3, 20)
        self.assertEqual(w.last.count("would_post"), 4)
        self.one_each(w, [])

    def test_hours(self):
        ok = {**CONFIG, "slot_hours": [20], "short_hours": [7, 12, 16]}
        self.assertEqual(core.read_config(json.dumps(ok))["short_hours"], [7, 12, 16])
        old = {k: v for k, v in ok.items() if k != "short_hours"}
        self.assertEqual(core.read_config(json.dumps(old))["short_hours"], [])
        for bad in ([20], [7, 12, 17], [12, 7], [0], "7", [7.0]):       # same hour, too close, unsorted, too close over midnight, not a list, not whole
            if bad == [0]:
                bad = [23]
            with self.assertRaises(Stop, msg=bad):
                core.read_config(json.dumps({**ok, "short_hours": bad}))


class Ticks(Base):
    def test_late(self):
        w = self.world(2)
        w.cmd(at=SLOTS[0] - 5 * MIN)                # early: the open slot is the one before, long over
        self.one_each(w, [])
        w.cmd(at=SLOTS[0] + 179 * MIN)
        self.one_each(w, [1])
        w.cmd(at=SLOTS[1] + 181 * MIN)              # too late: slot skipped, item kept
        self.one_each(w, [1])
        self.assertIn("slot_missed", w.last)
        self.assertTrue(any("passed without a post" in t for t in w.sent))
        w.cmd(at=SLOTS[2])
        self.one_each(w, [1, 2])

    def test_duplicates(self):
        w = self.world(12)
        for m in (0, 1, 20, 20, 31, 61, 170, 200):
            w.cmd(at=SLOTS[0] + m * MIN)
        self.one_each(w, [1])
        self.assertEqual(w.sent, [])
        self.assertTrue(all(r["verified"] for r in w.S["items"][w.ids[0]]["p"].values()))
        self.assertTrue(all(v.get("cover") for v in (*w.yt.values(), *w.fb.values(), *w.ig.values())))
        self.assertTrue(all(v["cover"] == WIDE for v in w.yt.values()))
        self.assertTrue(all(v["label"] == "true" for v in (*w.fb.values(), *w.ig.values())))
        t = next(iter(w.tt.values()))["platform_configurations"]["tiktok"]
        self.assertTrue(t["is_ai_generated"])

    def test_two_at_once(self):
        """A second run starts in the middle of the first, at every possible moment."""
        probe = self.world(12)
        probe.t = SLOTS[0]
        a = probe.calls
        probe.cmd()
        for k in range(1, probe.calls - a + 1):
            w = self.world(12)
            w.t = SLOTS[0]
            base = w.calls

            def second(n, m, u, w=w, k=k, base=base):
                if n == base + k:
                    w.on_call = None
                    self.assertIn(w.cmd(), (0, 1))
            w.on_call = second
            w.cmd()
            w.on_call = None
            for m in (40, 60, 80):
                w.cmd(at=SLOTS[0] + m * MIN)
            live = w.live()
            for p in PLATFORMS:
                self.assertEqual(live[p], [1], (k, p))
            self.assertEqual(len(w.S["items"]), 1, k)

    def test_switch_off(self):
        for value in ("", "no", "Yes", "yes ", "true", "YES"):
            w = self.world(3)
            w.enabled = value
            before, n = w.state, len(w.commits)
            self.assertEqual(w.cmd(at=SLOTS[0]), 0)
            self.one_each(w, [])
            self.assertEqual((w.state, len(w.commits), w.sent), (before, n, []))
            self.assertEqual(w.last.count("would_post"), 4)
            self.assertFalse(w.yt or w.fb or w.ig or w.tt)

    def test_empty_queue(self):
        w = self.world()
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.assertEqual(sum("No film is ready" in t for t in w.sent), 1)
        w.add(1)                                    # arrives inside the three hours: the slot is still good
        w.cmd(at=SLOTS[0] + 60 * MIN)
        self.one_each(w, [1])
        self.assertTrue(any("after this one: 0" in t for t in w.sent))
        w.cmd(at=SLOTS[1])
        w.cmd(at=SLOTS[1] + 200 * MIN)
        self.assertFalse(any("passed without" in t for t in w.sent))       # the empty queue was already reported

    def test_low_stock_edge(self):
        for n, warn in ((2, True), (3, False)):
            w = self.world(n)
            w.cmd(at=SLOTS[0])
            self.assertEqual(any("still waiting after this one" in t for t in w.sent), warn, n)

    def test_no_telegram_fails_the_run(self):
        w = self.world(telegram=False)
        self.assertEqual(w.cmd(at=SLOTS[0]), 1)
        self.assertIn("alert_not_sent", w.last)
        w = self.world()
        w.bad["telegram"] = 1
        self.assertEqual(w.cmd(at=SLOTS[0]), 1)
        w = self.world()
        self.assertEqual(w.cmd("crashed"), 0)
        self.assertEqual(len(w.sent), 1)

    def test_unexpected_error_keeps_its_text(self):
        w = self.world(1)

        def hook(n, m, u):
            raise RuntimeError("TITLEWORD ptSECRET signedlink")
        w.hook = hook
        self.assertEqual(w.cmd(at=SLOTS[0]), 1)
        self.assertRegex(w.last, r"^run_failed \w+\.py \d+\n$")     # tearDown looks for the words

    def test_record_missing_or_wrong_key(self):
        w = self.world(1, init=True)
        keep = w.state
        w.state = None
        self.assertEqual(w.cmd(at=SLOTS[0]), 1)
        self.assertIn("state_missing", w.last)
        w.state = keep[:-9] + b"AAAAAAAA="
        self.assertEqual(w.cmd(), 1)
        self.assertIn("state_unreadable", w.last)
        w.state = keep
        self.assertEqual(w.cmd("init"), 1)          # never overwrites
        self.assertEqual(w.state, keep)
        self.one_each(w, [])


class Faults(Base):
    def sweep(self, fault):
        """Break call number k of the posting run, for every k, then let the later ticks sort it out."""
        probe = self.world(12)
        probe.t = SLOTS[0]
        a = probe.calls
        probe.cmd()
        total, full = probe.calls - a, 0
        for k in range(1, total + 1):
            w = self.world(12)
            w.t = SLOTS[0]
            base = w.calls
            w.hook = lambda n, m, u: fault if n == base + k else None
            try:
                w.cmd()
            except Crash:
                pass
            w.hook = None
            self.settle(w)
            self.assertEqual(len(w.S["items"]), 1, k)
            for p, got in w.live().items():
                self.assertEqual(got, [1], (fault, k, p))
            self.assertTrue(all(r["tries"] <= 2 for r in w.S["items"][w.ids[0]]["p"].values()))
            full += 1
        return full

    def test_crash_before_every_call(self):
        self.assertGreater(self.sweep("die-before"), 50)

    def test_crash_after_every_call(self):
        """Includes the crash between a post and its save, on all four platforms."""
        self.assertGreater(self.sweep("die-after"), 50)

    def test_answer_lost_on_every_call(self):
        self.assertGreater(self.sweep("lose-after"), 50)

    def test_call_never_arrives(self):
        self.assertGreater(self.sweep("lose-before"), 50)

    def test_unknown_outcome_is_looked_up(self):
        """The answer to each publishing call is lost for good: it is found on the platform and not sent again."""
        for mark, name in (("/social-posts", "tiktok"), ("media_publish", "instagram"), ("777001/videos", "facebook"), ("/session/", "youtube")):
            w = self.world(12)
            seen = []

            def hook(n, m, u, mark=mark, name=name):
                if m != "GET" and u.split("?")[0].endswith(mark) or mark == "/session/" and mark in u and m == "PUT":
                    seen.append(u)
                    if len(seen) == (5 if name == "facebook" else 1):          # start, three parts, finish
                        return "lose-after"
            w.hook = hook
            w.cmd(at=SLOTS[0])
            self.settle(w)
            self.one_each(w, [1])
            self.assertEqual({"tiktok": len(w.tt), "instagram": len(w.ig), "facebook": len(w.fb), "youtube": len(w.yt)}[name], 1)

    def test_nobody_can_tell(self):
        """TikTok took the post but never says how it went: no second post, and a person is asked after a day."""
        w = self.world(12)
        w.hook = lambda n, m, u: Resp(500, {}, b"{}") if "results" in u or "feeds" in u else None
        for s in SLOTS[:4]:
            w.cmd(at=s)
            w.cmd(at=s + 20 * MIN)
        first = w.S["items"][w.ids[0]]["p"]["tiktok"]
        self.assertEqual((first["state"], first["tries"]), ("unsure", 1))
        self.assertEqual(w.live()["tiktok"].count(1), 1)
        self.assertTrue(any("nobody can tell" in t for t in w.sent))
        self.assertEqual(w.live()["youtube"], [1, 2, 3, 4])

    def test_one_platform_down(self):
        for p in PLATFORMS:
            for how in ("down", "refuse"):
                w = self.world(12)
                w.bad[p] = how
                w.cmd(at=SLOTS[0])
                others = {q: [1] for q in PLATFORMS if q != p}
                self.assertEqual({k: v for k, v in w.live().items() if k != p}, others)
                w.bad.clear()
                self.settle(w)
                self.one_each(w, [1])
                self.assertEqual({q: r["tries"] for q, r in w.S["items"][w.ids[0]]["p"].items()}, {q: 2 if q == p else 1 for q in PLATFORMS})

    def test_two_failures_then_stop(self):
        for p in PLATFORMS:
            for how in ("down", "refuse"):
                w = self.world(12)
                w.bad[p] = how
                w.cmd(at=SLOTS[0])
                self.settle(w)
                w.cmd(at=SLOTS[1])
                w.bad.clear()
                self.settle(w, 1)
                r = w.S["items"][w.ids[0]]["p"][p]
                self.assertEqual((r["state"], r["tries"]), ("failed", 2), (p, how))
                self.assertEqual(sum("after 2 tries" in t and "TITLEWORD 1\"" in t for t in w.sent), 1)
                live = w.live()
                self.assertEqual(live.pop(p), [2])
                self.assertEqual(list(live.values()), [[1, 2]] * 3)

    def test_expired_login(self):
        for p in PLATFORMS:
            w = self.world(12)
            w.bad[p] = "login"
            w.cmd(at=SLOTS[0])
            self.assertIn(f"{p} login_bad", w.last)
            self.assertTrue(any(t.startswith("LABELWORD: " + p.title()) and "login" in t for t in w.sent))
            self.assertEqual(w.live()[p], [])
            w.bad.clear()                           # fixed inside the three hours: it still goes out, on its first try
            self.settle(w)
            self.one_each(w, [1])
            self.assertEqual(w.S["items"][w.ids[0]]["p"][p]["tries"], 1)
        w = self.world(12)
        w.bad = dict.fromkeys(PLATFORMS, "login")
        w.cmd(at=SLOTS[0])
        self.assertEqual(w.S["items"], {})          # nothing works: the item is kept for the next slot

    def test_wrong_account(self):
        w = self.world(12)
        w.config = {**CONFIG, "yt_handle": "other", "fb_page_name": "Pageword Two", "ig_username": "igwordx", "tiktok_name": "Tokword"}
        w.cmd(at=SLOTS[0])
        self.assertEqual(w.last.count("wrong_account"), 4)
        self.assertFalse(w.yt or w.fb or w.ig or w.tt)

    def test_half_an_upload_goes_on(self):
        w = self.world(12)
        w.bad["yt_half"] = 1
        w.cmd(at=SLOTS[0])
        self.settle(w)
        self.one_each(w, [1])
        self.assertEqual((len(w.sess), len(w.yt)), (1, 1))

    def test_false_failure_on_tiktok(self):
        w = self.world(12)
        w.bad["tt_false_fail"] = 1
        w.cmd(at=SLOTS[0])
        self.settle(w)
        self.one_each(w, [1])
        self.assertEqual(len(w.tt), 1)

    def test_made_for_kids_stays_private(self):
        w = self.world(12)
        w.bad["kids"] = 1
        w.cmd(at=SLOTS[0])
        self.settle(w)
        self.assertEqual(w.live(), {**{p: [1] for p in PLATFORMS}, "youtube": []})
        self.assertEqual(len(w.yt), 1)

    def test_empty_facebook_upload_is_not_published(self):
        w = self.world(12)
        w.bad["fb_empty"] = 1
        w.cmd(at=SLOTS[0])
        self.settle(w)
        self.assertEqual(w.live()["facebook"], [])

    def test_facebook_goes_on_in_parts(self):
        """All bytes arrive once and in order, also when one part is lost or the old upload is gone."""
        for trouble in ("none", "lost part", "dead run", "old upload gone"):
            w = self.world(12)
            n = [0]

            def hook(i, m, u, trouble=trouble, w=w, n=n):
                if m == "POST" and "graph-video" in u:
                    n[0] += 1
                    if n[0] == 3 and trouble == "lost part":
                        return "lose-before"
                    if n[0] == 3 and trouble in ("dead run", "old upload gone"):
                        w.bad["fb_lost_session"] = trouble == "old upload gone"
                        return "die-before"
            w.hook = hook
            try:
                w.cmd(at=SLOTS[0])
            except Crash:
                pass
            self.settle(w)
            self.one_each(w, [1])
            sent = [v for v in w.fb.values() if v["published"]]
            self.assertEqual([v["data"] for v in sent], [next(d for d in w.asset.values() if b"video 1video 1" in d)], trouble)
            self.assertEqual(sent[0]["title"], "TITLEWORD 1")

    def test_label_refused(self):
        w = self.world(12)
        w.bad["fb_label"] = 1
        w.cmd(at=SLOTS[0])
        self.settle(w)
        self.one_each(w, [1])
        self.assertTrue(any("AI label was refused" in t for t in w.sent))

    def test_hidden_facebook_post(self):
        w = self.world(12)
        w.fb_hidden = True
        w.cmd(at=SLOTS[0])
        for m in (20, 41):
            w.cmd(at=SLOTS[0] + m * MIN)
        self.assertTrue(any("public cannot see" in t for t in w.sent))
        w.cmd(at=SLOTS[1])
        self.assertEqual(w.live(), {**{p: [1, 2] for p in PLATFORMS}, "facebook": [1]})
        w.fb_hidden = False
        w.cmd("resume-facebook")
        w.cmd(at=SLOTS[2])
        self.assertEqual(w.live()["facebook"], [1, 3])
        # hidden control too: the test itself is blind, so it warns and does not stop Facebook
        w = self.world(12)
        w.fb_hidden, w.control_ok = True, False
        for m in (0, 20, 41, 71):
            w.cmd(at=SLOTS[0] + m * MIN)
        self.assertNotIn("fb_halt", w.S)
        self.assertTrue(any("could not be seen" in t for t in w.sent))
        w = self.world(12)
        w.config["meta_app_live"] = False
        w.cmd(at=SLOTS[0])
        self.assertEqual((w.live()["facebook"], w.live()["instagram"]), ([], [1]))

    def test_window_closes(self):
        w = self.world(12)
        w.bad["instagram"] = "refuse"
        w.cmd(at=SLOTS[0])
        w.bad.clear()
        w.cmd(at=SLOTS[0] + 200 * MIN)
        self.assertEqual(w.live()["instagram"], [])
        self.assertTrue(any("not posted in time" in t for t in w.sent))


class Lost(Base):
    """The record is lost, or an older one is put back. No video may go out again."""

    def test_lost_record(self):
        w = self.world(12)
        w.cmd(at=SLOTS[0])
        w.state = w.state_sha = None
        for slot in SLOTS[1:3]:
            self.assertEqual(w.cmd(at=slot), 1)
        self.assertIn("state_missing", w.last)
        self.assertEqual(w.cmd("init"), 1)          # the queue shows that there was a record
        self.assertIn("queue_not_empty", w.last)
        self.assertIsNone(w.state)
        with self.assertRaises(SystemExit) as e:
            w.add(40)
        self.assertNotIn("init", str(e.exception))
        n = len(w.sent)
        self.assertEqual(w.cmd("repair"), 0)
        self.assertEqual(len(w.sent), n + 1)        # says which one it took as posted
        self.assertIn("1 video(s)", w.sent[-1])
        self.assertIn(w.ids[0], w.sent[-1])
        self.assertIn(w.ids[0][:6] + " counted_as_used", w.last)
        w.cmd(at=SLOTS[2] + 30 * MIN)
        self.one_each(w, [1])                       # this slot had begun before the repair, so it stays shut
        w.cmd(at=SLOTS[3])
        self.one_each(w, [1, 2])                    # goes on with the next one

    def test_older_record(self):
        """Put back the record as it was after every single save of the first two slots."""
        probe, kept = self.world(12), []
        probe.on_call = lambda n, m, u: kept.append(probe.state) if probe.state not in kept else None
        probe.cmd(at=SLOTS[0])
        probe.cmd(at=SLOTS[0] + 20 * MIN)
        probe.cmd(at=SLOTS[1])
        self.assertGreater(len(kept), 10)
        stopped = 0
        for old in kept:
            w = self.world(12)
            for s in (SLOTS[0], SLOTS[0] + 20 * MIN, SLOTS[1]):
                w.cmd(at=s)
            self.one_each(w, [1, 2])
            w.state = old
            w.state_sha = "older"
            code = w.cmd(at=SLOTS[1] + 40 * MIN)
            stopped += code == 1 and "record_behind" in w.last
            self.one_each(w, [1, 2])
            self.assertEqual(w.cmd("repair"), 0)
            w.cmd(at=SLOTS[2])
            w.cmd(at=SLOTS[2] + 20 * MIN)
            self.one_each(w, [1, 2, 3])
        self.assertGreater(stopped, 8)

    def test_older_record_while_facebook_still_works_on_it(self):
        """The film was finished, but our record is from before that and Facebook has not put it out yet."""
        w, kept = self.world(12), []
        w.bad["fb_slow"] = 1
        w.on_call = lambda n, m, u: kept.append(w.state) if "graph-video" in u else None
        w.cmd(at=SLOTS[0])
        w.on_call = None
        w.state, w.state_sha = kept[1], "older"
        for m in (20, 41):
            w.cmd(at=SLOTS[0] + m * MIN)
        w.bad.clear()
        self.settle(w)
        self.one_each(w, [1])
        self.assertEqual(len(w.fb), 1)

    def test_facebook_restart_only_when_the_old_upload_is_surely_unfinished(self):
        """Finished, not out yet, its words not readable yet, and our record is older: a person is asked, nothing is sent again."""
        w, kept = self.world(12), []
        w.bad.update(fb_slow=1, fb_no_words=1)
        w.on_call = lambda n, m, u: kept.append(w.state) if "graph-video" in u else None
        w.cmd(at=SLOTS[0])
        w.on_call = None
        w.state, w.state_sha = kept[1], "older"
        w.cmd(at=SLOTS[0] + 20 * MIN)
        w.cmd(at=SLOTS[0] + 41 * MIN)
        w.bad.clear()
        self.settle(w)
        self.assertEqual((len(w.fb), w.live()["facebook"]), (1, []) if not next(iter(w.fb.values()))["published"] else (1, [1]))
        self.assertTrue(any("nobody can tell" in t for t in w.sent) or w.live()["facebook"] == [1])

    def test_false_error_on_facebook(self):
        w = self.world(12)
        w.bad["fb_false_error"] = 1
        w.cmd(at=SLOTS[0])
        self.settle(w)
        self.assertEqual([v["finish"] for v in w.fb.values()], [1])
        self.assertTrue(any("nobody can tell" in t for t in w.sent))

    def test_wrong_no_then_false_error_on_facebook(self):
        """The finish is refused but taken, and then the status says error. One film, and a person is told."""
        for lost in (False, True):                  # also with the newest record gone
            w, kept = self.world(12), []
            w.bad.update(fb_wrong_no=1, fb_false_error=1, fb_slow=1)
            w.on_call = lambda n, m, u: kept.append(w.state) if "graph-video" in u else None
            w.cmd(at=SLOTS[0])
            w.on_call = None
            if lost:
                w.state, w.state_sha = kept[1], "older"
            for k in (20, 41, 62):
                w.cmd(at=SLOTS[0] + k * MIN)
            self.settle(w)
            self.assertEqual([v["finish"] > 0 for v in w.fb.values()], [True], lost)
            self.assertTrue(any("nobody can tell" in t for t in w.sent), lost)

    def test_catch_up_gets_its_second_try(self):
        w = self.world(12)
        w.config["slot_hours"] = [HOURS[0]]
        w.bad["instagram"] = "login"
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[0] + 190 * MIN)
        w.bad["instagram"] = "refuse"
        w.cmd("catch-up", at=SLOTS[0] + 600 * MIN)
        w.bad.clear()
        w.cmd(at=SLOTS[3] + 11 * MIN)               # the next day's first run
        self.assertEqual(w.live()["instagram"][:1], [1])

    def test_marks_too(self):
        """Even with the marks gone as well, the accounts themselves are searched first."""
        w = self.world(12)
        fresh = w.state, w.state_sha
        w.cmd(at=SLOTS[0])
        w.state, w.state_sha = fresh
        for r in w.rel.values():
            r["name"] = "ready"
        w.cmd(at=SLOTS[0] + 30 * MIN)
        self.one_each(w, [1])
        self.assertEqual(w.last.count("found_already_posted"), 4)

    def test_marked_before_sending(self):
        w = self.world(12)
        w.bad["mark"] = 1
        self.assertEqual(w.cmd(at=SLOTS[0]), 1)
        self.assertFalse(w.yt or w.fb or w.ig or w.tt or w.sess)
        w.bad.clear()
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.one_each(w, [1])
        self.assertEqual([r["name"] for r in w.rel.values()], ["used"] + ["ready"] * 11)

    def test_used_item_is_not_queued_again(self):
        w = self.world(12)
        w.cmd(at=SLOTS[0])
        w.state = Box(KEY).seal({**w.S, "items": {}})
        with self.assertRaises(SystemExit):
            w.add(1, replace=True)
        self.assertEqual(next(iter(w.rel.values()))["name"], "used")

    def test_same_moment(self):
        """Another run's write is never taken for ours, even with the same words in the same second."""
        w = self.world(12)
        from kite.store import Store
        a, b = (Store(w.http, "someone/some-repo", "x", Box(KEY), w) for _ in "ab")
        s = a.load()
        b.load()
        s["n"] = {"x": 1}
        a.save(s)
        with self.assertRaises(Stop):
            b.save(s)


class Rules(Base):
    """One test per rule a later edit could quietly remove."""

    def settle(self, w, slot=0):
        for m in (20, 41, 71, 101, 131, 161):
            w.cmd(at=SLOTS[slot] + m * MIN)

    def test_late_claim_gets_its_time(self):
        w = self.world(12)
        w.bad.update(instagram="refuse")
        w.cmd(at=SLOTS[0] + 175 * MIN)
        w.bad.clear()
        w.cmd(at=SLOTS[0] + 200 * MIN)
        self.one_each(w, [1])
        self.assertFalse(any("not posted in time" in t for t in w.sent))

    def test_failed_but_live_on_tiktok_with_a_slow_list(self):
        w = self.world(12)
        w.bad.update(tt_false_fail=1, tt_lag=1)
        w.cmd(at=SLOTS[0])
        self.assertEqual(w.S["items"][w.ids[0]]["p"]["tiktok"]["state"], "unsure")     # a person is told at once
        self.settle(w)
        self.assertEqual((len(w.tt), w.live()["tiktok"]), (1, [1]))
        r = w.S["items"][w.ids[0]]["p"]["tiktok"]
        self.assertEqual((r["state"], r["tries"]), ("unsure", 1))
        self.assertEqual(sum("Tiktok: nobody can tell" in t for t in w.sent), 1)
        # the same when the run dies right after the post was made
        w = self.world(12)
        w.bad.update(tt_false_fail=1, tt_lag=1)
        w.hook = lambda n, m, u: "die-after" if m == "POST" and u.endswith("/social-posts") else None
        with self.assertRaises(Crash):
            w.cmd(at=SLOTS[0])
        w.hook = None
        self.settle(w)
        self.assertEqual(len(w.tt), 1)
        self.assertEqual(w.S["items"][w.ids[0]]["p"]["tiktok"]["state"], "unsure")

    def test_tiktok_list_is_asked(self):
        """Reported as failed, seen on the account: it counts as posted, now and on a later look."""
        w = self.world(12)
        w.bad["tt_false_fail"] = 1
        w.cmd(at=SLOTS[0])
        r = w.S["items"][w.ids[0]]["p"]["tiktok"]
        self.assertEqual((r["state"], r["tries"]), ("posted", 1))
        w = self.world(12)
        w.bad["tt_false_fail"] = 1
        w.hook = lambda n, m, u: "die-after" if m == "POST" and u.endswith("/social-posts") else None
        with self.assertRaises(Crash):
            w.cmd(at=SLOTS[0])
        w.hook = None
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.assertEqual(w.S["items"][w.ids[0]]["p"]["tiktok"]["state"], "posted")

    def test_same_opening(self):
        """Two captions that open the same way are two videos. The missed one is not taken for the other."""
        w = self.world()
        same = "The same calm opening line that every video of this series starts with. "
        for i in range(1, 13):
            m = meta(i)["captions"]
            w.add(i, captions={p: same + m[p] for p in m})
        w.bad["facebook"] = "login"
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[0] + 190 * MIN)
        w.bad.clear()
        w.cmd(at=SLOTS[1])
        self.assertEqual(w.live()["facebook"], [2])
        w.cmd("catch-up")
        self.one_each(w, [1, 2])
        w = self.world(1)                           # but the very same Facebook words are refused
        w.add(2, captions={**meta(2)["captions"], "facebook": meta(1)["captions"]["facebook"]})
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[1])
        self.assertIn("item_rejected", w.last)

    def test_broken_youtube_upload_is_replaced(self):
        w = self.world(12)
        w.bad["yt_broken"] = 1
        w.cmd(at=SLOTS[0])
        self.assertEqual(w.live()["youtube"], [])
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.one_each(w, [1])
        self.assertEqual(len(w.yt), 2)
        # the same when the run dies before it could note the failure
        w = self.world(12)
        w.bad["yt_broken"] = 1

        def look(n, m, u):
            if any(v.get("broken") for v in w.yt.values()):
                raise Crash
        w.on_call = look
        with self.assertRaises(Crash):
            w.cmd(at=SLOTS[0])
        w.on_call = None
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.one_each(w, [1])

    def test_broken_youtube_upload_hides_nothing(self):
        """A broken upload next to the good one, and no saved ids: the good one is found."""
        w = self.world(12)
        for k, more in (("good", {"public_times": 1}), ("bad", {"public_times": 0, "broken": True})):
            w.yt[k] = {"title": meta(1)["title"], "at": iso(SLOTS[0]), "status": {"privacyStatus": "public" if k == "good" else "private"}, "polls": 5, **more}
        w.cmd(at=SLOTS[0])
        self.one_each(w, [1])
        self.assertEqual(len(w.yt), 2)

    def test_no_answer_no_first_try(self):
        """An item that waited is only sent once the account has said that it is not there."""
        w = self.world(12)
        w.bad["instagram"] = "login"
        w.cmd(at=SLOTS[0])
        w.bad.clear()
        w.hook = lambda n, m, u: Resp(500, {}, b"{}") if m == "GET" and "777002/media" in u else None
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.assertEqual((w.ig, w.S["items"][w.ids[0]]["p"]["instagram"]["tries"]), ({}, 0))
        w.hook = None
        w.cmd(at=SLOTS[0] + 41 * MIN)
        self.one_each(w, [1])

    def test_old_posts_do_not_count(self):
        """The same words from long before the slot are another post."""
        w = self.world(12)
        old, m = iso(SLOTS[0] - dt.timedelta(days=30)), meta(1)
        w.yt["ytold"] = {"title": m["title"], "at": old, "status": {"privacyStatus": "public"}, "public_times": 0, "polls": 5}
        w.fb["551"] = {"text": gates.final_text(m, "facebook"), "at": old, "published": 1, "bytes": 1, "finish": 1, "polls": 0}
        w.igm["igmold"] = {"caption": gates.final_text(m, "instagram"), "at": old}
        w.ttm["old"] = {"caption": gates.final_text(m, "tiktok"), "at": old}
        w.cmd(at=SLOTS[0])
        self.assertNotIn("found_already_posted", w.last)
        self.assertEqual(w.live(), {"youtube": [1], "facebook": [1, 1], "instagram": [1, 1], "tiktok": [1, 1]})

    def test_item_taken_while_it_changes(self):
        w = self.world(12)
        real, r = w.gh, next(iter(w.rel.values()))

        def gh(a, data=None):
            out = real(a, data)
            if a[1:3] == ["release", "upload"]:
                r["name"] = "used"                  # a run takes it right now
            return out
        w.gh = gh
        with self.assertRaises(SystemExit):
            w.add(1, replace=True)
        self.assertEqual(r["name"], "used")

    def test_tiktok_is_public(self):
        w = self.world(12)
        w.cmd(at=SLOTS[0])
        t = next(iter(w.tt.values()))["platform_configurations"]["tiktok"]
        self.assertEqual((t["privacy_status"], t["is_ai_generated"]), ("public", True))

    def test_facebook_page_tells_nothing(self):
        """A page with no video and no clear words is not a hidden reel: warn, keep posting."""
        w = self.world(12)
        w.fb_hidden = True
        w.bad["fb_page"] = 1
        for m in (0, 20, 41, 71):
            w.cmd(at=SLOTS[0] + m * MIN)
        self.assertNotIn("fb_halt", w.S)
        self.assertTrue(any("could not be seen" in t for t in w.sent))
        self.assertFalse(any("public cannot see" in t for t in w.sent))
        w.cmd(at=SLOTS[1])
        self.assertEqual(w.live()["facebook"], [1, 2])

    def test_facebook_blink(self):
        """Hidden once, then there on the second look: no stop."""
        w = self.world(12)
        w.cmd(at=SLOTS[0])
        w.fb_hidden = True

        def look(n, m, u):
            if "reel%2F999" in u:
                w.fb_hidden = False
        w.on_call = look
        for m in (20, 41, 71):
            w.fb_hidden = True
            w.cmd(at=SLOTS[0] + m * MIN)
        self.assertNotIn("fb_halt", w.S)

    def test_slow_facebook_is_not_finished_twice(self):
        w = self.world(12)
        w.bad["fb_slow"] = 1
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[0] + 20 * MIN)
        w.cmd(at=SLOTS[0] + 41 * MIN)
        self.assertEqual([v["finish"] for v in w.fb.values()], [1])
        w.bad.clear()
        w.cmd(at=SLOTS[0] + 71 * MIN)
        w.cmd(at=SLOTS[0] + 101 * MIN)
        self.one_each(w, [1])
        self.assertEqual([v["finish"] for v in w.fb.values()], [1])

    def test_youtube_flags(self):
        for wanted in (True, False):
            w = self.world()
            w.add(1, youtube_altered_content=wanted)
            w.cmd(at=SLOTS[0])
            v = next(iter(w.yt.values()))
            self.assertEqual({s["containsSyntheticMedia"] for s in v["puts"]}, {wanted})
            self.assertEqual({s["selfDeclaredMadeForKids"] for s in v["puts"]}, {False})
            self.assertEqual([s["privacyStatus"] for s in v["puts"]], ["private", "public"])
        w = self.world()                            # YouTube does not confirm the label: the video stays private
        w.add(1, youtube_altered_content=True)
        w.bad["yt_label"] = 1
        w.cmd(at=SLOTS[0])
        self.settle(w)
        self.assertEqual(w.live(), {**{p: [1] for p in PLATFORMS}, "youtube": []})

    def test_approval_is_for_these_words(self):
        """The words were changed after the approval, before the claim and after it."""
        def change(w, i):
            r = next(r for r in w.rel.values() if r["tag_name"] == "q-" + i)
            a = next(x["id"] for x in r["assets"] if x["name"] == "item.enc")
            b = Box(KEY).open(w.asset[a])
            b["meta"]["captions"]["instagram"] = "CAPWORD number 77 changed"
            return w.asset, a, b
        w = self.world(1)
        store, a, b = change(w, w.ids[0])
        store[a] = Box(KEY).seal(b)
        w.cmd(at=SLOTS[0])
        self.one_each(w, [])
        self.assertTrue(any("approval_mismatch" in t for t in w.sent))
        w = self.world(12)
        w.bad["instagram"] = "refuse"
        w.cmd(at=SLOTS[0])
        w.bad.clear()
        store, a, b = change(w, w.ids[0])
        b["digest"] = gates.digest(b["meta"], b["video_sha"], b["cover_sha"], b["wide_sha"])      # sealed again, but not what was claimed
        store[a] = Box(KEY).seal(b)
        self.settle(w)
        self.assertEqual(w.live()["instagram"], [])
        self.assertIn("item_unreadable", w.last)

    def test_outside_timer_dead(self):
        w = self.world(12)
        for i, (trigger, told) in enumerate((("schedule", 0), ("workflow_dispatch", 0), ("schedule", 0), ("schedule", 1), ("schedule", 1))):
            w.trigger = trigger
            w.cmd(at=SLOTS[i])
            w.trigger = "schedule"                  # later runs of the same slot do not count
            w.cmd(at=SLOTS[i] + 20 * MIN)
            self.assertEqual(sum("outside timer looks dead" in t for t in w.sent), told, i)
        self.assertEqual(w.names.count("slot"), 5)

    def test_quiet_repo_stays_awake(self):
        """GitHub stops schedules after 60 days without a commit."""
        w = self.world()
        w.enabled = "no"
        n = len(w.commits)
        for d in range(100):
            w.cmd(at=SLOTS[0] + dt.timedelta(days=d))
        self.assertEqual(len(w.commits) - n, 3)

    def test_alert_survives_a_dead_run(self):
        w = self.world(12)
        w.bad["tiktok"] = "login"
        w.hook = lambda n, m, u: "die-before" if "telegram" in u else None
        with self.assertRaises(Crash):
            w.cmd(at=SLOTS[0])
        self.assertEqual(w.sent, [])
        w.hook = None
        w.bad.clear()
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.assertEqual(sum(t.startswith("LABELWORD: Tiktok") for t in w.sent), 1)
        w = self.world(12)                          # dies long before the end of the run
        w.config["meta_app_live"] = False
        w.hook = lambda n, m, u: "die-before" if "channels" in u else None
        with self.assertRaises(Crash):
            w.cmd(at=SLOTS[0])
        w.config["meta_app_live"] = True
        w.hook = None
        w.cmd(at=SLOTS[0] + 20 * MIN)
        self.assertTrue(any("Meta app is Live" in t for t in w.sent))
        w = self.world(1)                           # a bot that is down gets it later
        w.bad["telegram"] = 1
        self.assertEqual(w.cmd(at=SLOTS[0]), 1)
        w.bad.clear()
        self.assertEqual(w.cmd(at=SLOTS[0] + 20 * MIN), 0)
        self.assertTrue(any("after this one: 0" in t for t in w.sent))

    def test_catch_up(self):
        w = self.world(12)
        w.bad.update(instagram="login", tt_false_fail=1, tt_lag=1)
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[0] + 190 * MIN)              # never tried, and now out of time
        r = w.S["items"][w.ids[0]]["p"]
        self.assertEqual((r["instagram"]["state"], r["instagram"]["tries"], r["tiktok"]["state"]), ("failed", 0, "unsure"))
        w.bad.clear()
        w.enabled = "no"
        w.cmd("catch-up")
        self.assertEqual(w.live()["instagram"], [])
        w.enabled, w.platform = "yes", "youtube"
        w.cmd("catch-up")
        self.assertIn("nothing_to_catch_up", w.last)
        w.platform = "tiktok"                       # uncertain: never
        w.cmd("catch-up")
        self.assertIn("nothing_to_catch_up", w.last)
        w.platform = "all"
        w.cmd("catch-up")
        self.one_each(w, [1])
        self.assertEqual(len(w.tt), 1)
        w.cmd("catch-up")
        self.assertIn("nothing_to_catch_up", w.last)
        # posted by hand in the meantime: found, not posted again
        w = self.world(12)
        w.bad["instagram"] = "login"
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[0] + 190 * MIN)
        w.bad.clear()
        w.igm["byhand"] = {"caption": gates.final_text(meta(1), "instagram"), "at": iso(w.t)}
        w.cmd("catch-up")
        self.one_each(w, [1])


class Items(Base):
    def raw(self, w, n, m=None, spoil=None):
        """Put an item in the queue past the PC checks, as a broken maker might."""
        i = w.add(n)
        r = next(r for r in w.rel.values() if r["tag_name"] == "q-" + i)
        a = {x["name"]: x["id"] for x in r["assets"]}
        if m is not None:
            b = Box(KEY).open(w.asset[a["item.enc"]])
            b["meta"] = m
            b["digest"] = gates.digest(m, b["video_sha"], b["cover_sha"], b["wide_sha"])
            w.asset[a["item.enc"]] = Box(KEY).seal(b)
        if spoil:
            w.asset[a[spoil]] = b"spoiled"
        return i

    def test_bad_items_do_not_block(self):
        cap = meta(1)["captions"]
        bad = [meta(1, hashtags=[f"#t{i}" for i in range(6)]), meta(2, captions={**cap, "tiktok": "#a #b #c #d"}), meta(3, title="a \u2014 b"), meta(4, title="x" * 101),
               {**meta(5), "source": "x"}, {**meta(6), "author": "x"}, meta(7, captions={**cap, "facebook": "Famous writer says"}),
               meta(9, captions={**cap, "tiktok": "no such line"}), meta(10, hashtags=[], captions={**cap, "facebook": "CAPWORD #a #b #c #d #e #f"})]
        words = ["too_many", "too_many", "dash", "title_length", "source_field", "source_field", "names_a_source", "words_missing", "too_many"]
        for m, word in zip(bad, words):
            self.assertTrue(any(word in x for x in gates.text_problems(m, ["Famous Writer"], ["CAPWORD"])), word)
            w = self.world()
            self.raw(w, 1, m)
            w.add(8)
            w.cmd(at=SLOTS[0])
            self.one_each(w, [8])
            self.assertTrue(any("was refused" in t for t in w.sent))
        for spoil in ("video.mp4", "item.enc", "cover.jpg", "wide.jpg"):
            w = self.world()
            self.raw(w, 1, spoil=spoil)
            w.add(8)
            w.cmd(at=SLOTS[0])
            self.one_each(w, [8])

    def test_not_approved_waits(self):
        w = self.world()
        w.add(1, approved=False)
        w.add(2)
        i = self.raw(w, 3, meta(3, approved=False))     # marked ready by mistake: the sealed flag decides
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[1])
        self.one_each(w, [2])
        self.assertNotIn(i, w.S["items"])

    def test_same_words_twice(self):
        w = self.world(1)
        w.add(1, video=b"another file")
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[1])
        self.one_each(w, [1])
        self.assertIn("item_rejected", w.last)

    def test_public_release_is_reported_and_not_used(self):
        w = self.world(1)
        next(iter(w.rel.values()))["draft"] = False
        w.cmd(at=SLOTS[0])
        self.one_each(w, [])
        self.assertTrue(any("made public" in t for t in w.sent))

    def test_enqueue(self):
        w = self.world(1)
        with self.assertRaises(SystemExit):
            w.add(2, hashtags=["#a"] * 6)
        self.assertEqual(w.add(1), w.ids[0])         # same file twice: one item
        self.assertEqual(len(w.rel), 1)
        self.assertNotIn(b"TITLEWORD", b"".join(v for k, v in w.asset.items()))
        w.cmd(at=SLOTS[0])
        with self.assertRaises(SystemExit):
            w.add(1)                                # already posted

    def test_queue_label_survives_every_rename(self):
        w = self.world(1)
        w.add(2, approved=False)
        w.add(2, replace=True)
        w.cmd(at=SLOTS[0])
        self.assertEqual(sorted((r["tag_name"][:2], r["name"]) for r in w.rel.values()), [("q-", "ready"), ("q-", "used")])

    def test_new_draft_shows_late(self):
        w = self.world(1)
        w.slow_list = 3
        w.add(2)
        self.assertEqual(sorted(r["name"] for r in w.rel.values()), ["ready", "ready"])
        w.slow_list = 99                             # never shows: stop, nothing uploaded
        with self.assertRaises(SystemExit):
            w.add(3)
        self.assertEqual([len(r["assets"]) for r in w.rel.values()][-1], 0)

    def test_encryption(self):
        w = self.world(1)
        w.cmd(at=SLOTS[0])
        for word in PRIVATE + ["youtube", "posted"]:
            self.assertNotIn(word.encode(), w.state)
        with self.assertRaises(Stop):
            Box("A" * 43 + "=").open(w.state)

    def test_old_items_shrink_but_never_return(self):
        w = self.world(1)
        w.cmd(at=SLOTS[0])
        w.cmd(at=SLOTS[0] + 20 * MIN)
        w.cmd(at=SLOTS[0] + dt.timedelta(days=70))
        self.assertEqual(w.S["items"], {})
        for i in range(3):
            w.cmd(at=current_slot(CONFIG, w.t) + dt.timedelta(days=1, hours=1))
        self.one_each(w, [1])

    def test_read_only_commands(self):
        w = self.world(12)
        w.cmd(at=SLOTS[0])
        n, s = len(w.commits), w.state
        posts = []
        w.on_call = lambda i, m, u: posts.append(u) if m != "GET" and "oauth2" not in u else None
        for c in ("check", "status", "dry-run"):
            self.assertEqual(w.cmd(c), 0, c)
        self.assertEqual((len(w.commits), w.state, posts), (n, s, []))
        self.assertIn("ready 11", w.log)
        w.bad["tiktok"] = "login"
        self.assertEqual(w.cmd("check"), 1)


class Comments(Base):
    """One comment under each film, never two, only behind its own switch."""

    def go(self, items=1, on="on", first=True):
        w = self.world(items)
        w.comment = on
        if first:
            w.cmd(at=SLOTS[0] - 30 * MIN)           # the switch is seen before anything is posted
        return w

    def said(self, w):
        return [[m["message"] for m in rows] for rows in w.said.values()]

    def pins(self, w):
        return sum("pin it by hand" in s for s in w.sent)

    def test_one_each_in_turn(self):
        w = self.go(3)
        for n in range(3):
            w.cmd(at=SLOTS[n] + MIN)
            self.assertEqual(len(self.said(w)), n)          # not before the public has been seen to get the film
            self.settle(w, n)
        self.assertEqual(self.said(w), [["SAYWORD one"], ["SAYWORD two"], ["SAYWORD one"]])
        self.assertEqual(self.pins(w), 3)
        self.one_each(w, [1, 2, 3])

    def test_switch(self):
        for on in ("", "off", "ON", "yes"):
            w = self.go(on=on)
            self.settle(w)
            self.assertEqual(self.said(w), [], on)
            self.one_each(w, [1])
        w = self.go(on="on")
        w.config["fb_comments"] = []
        self.settle(w)
        self.assertEqual(self.said(w), [])
        w = self.go(2, on="", first=False)
        w.cmd(at=SLOTS[0] + MIN)
        w.comment = "on"                                    # film 1 went out before the switch: left alone
        self.settle(w)
        self.assertEqual(self.said(w), [])
        self.settle(w, 1)
        self.assertEqual(self.said(w), [["SAYWORD one"]])
        w = self.go(2)
        w.comment = ""
        self.settle(w)                                      # off while film 1 goes out
        w.comment = "on"
        self.settle(w, 1)
        self.assertEqual(len(self.said(w)), 1)
        w = self.go()
        w.enabled = ""
        self.settle(w)
        self.assertEqual(self.said(w), [])

    def is_comment(self, method, url):
        return method == "POST" and url.endswith("/comments")

    def test_lost_answers(self):
        for fault, lag, there in (("lose-after", False, 1), ("lose-after", True, 1), ("lose-before", False, 0), ("die-after", False, 1), ("die-before", False, 0)):
            w = self.go()
            tries = []
            w.bad["fb_lag"] = lag

            def hook(n, method, url):
                if self.is_comment(method, url):
                    tries.append(1)
                    return fault
            w.hook = hook
            for m in (1, 20, 41, 71, 101, 131):
                try:
                    w.cmd(at=SLOTS[0] + m * MIN)
                except Crash:
                    pass
            self.assertEqual(len(tries), 1, (fault, lag))    # sent once, whatever became of it
            self.assertEqual(sum(map(len, self.said(w))), there)
            self.assertEqual(self.pins(w), int(there and not lag))
            self.assertEqual(sum("nobody can tell if the comment" in s for s in w.sent), int(not there or lag))
            self.one_each(w, [1])

    def test_refused(self):
        for keeps in (False, True):                         # Facebook says no, and may keep the comment anyway
            w = self.go()
            tries = []

            def hook(n, method, url):
                if self.is_comment(method, url):
                    tries.append(1)
                    if keeps:
                        w.said[next(iter(w.fb))] = [{"id": "c1", "message": "SAYWORD one"}]     # no name given
                    return Resp(400, {}, b'{"error": {"code": 368, "message": "SAYWORD"}}')
            w.hook = hook
            self.settle(w)
            self.assertEqual(len(tries), 1)
            self.assertEqual((self.pins(w), sum("refused the comment" in s for s in w.sent)), (int(keeps), int(not keeps)))
            self.one_each(w, [1])

    def test_owner_reply_is_not_ours(self):
        w = self.go()

        def hook(n, method, url):
            if self.is_comment(method, url):
                w.said[next(iter(w.fb))] = [{"id": "c1", "from": {"id": "777001"}, "message": "thank you"}]
                return "lose-before"
        w.hook = hook
        self.settle(w)
        self.assertEqual(self.pins(w), 0)
        self.assertEqual(sum("nobody can tell if the comment" in s for s in w.sent), 1)

    def test_switch_off_after_a_lost_answer(self):
        w = self.go()
        w.bad["fb_lag"] = True
        w.hook = lambda n, method, url: "lose-after" if self.is_comment(method, url) else None
        w.cmd(at=SLOTS[0] + MIN)
        w.cmd(at=SLOTS[0] + 20 * MIN)
        w.comment = ""
        self.settle(w)
        self.assertEqual(sum("nobody can tell if the comment" in s for s in w.sent), 1)

    def test_film_sent_before_the_switch_but_found_later(self):
        w = self.go(on="", first=False)
        w.bad["fb_slow"] = True
        w.cmd(at=SLOTS[0] + MIN)
        w.comment = "on"
        w.bad.clear()
        self.settle(w)
        self.assertEqual(w.live()["facebook"], [1])
        self.assertEqual(self.said(w), [])

    def test_bad_wordings_never_stop_the_posts(self):
        for bad in ([""], ["  "], [5], ["a", "A "], ["#one"], ["x" * 501], "text", None, {}):
            w = self.go(first=False)
            w.config["fb_comments"] = bad
            self.settle(w)
            self.one_each(w, [1])
            self.assertEqual(self.said(w), [])
            self.assertEqual(sum("wordings" in s for s in w.sent), 1, bad)
        w = self.go(first=False)
        del w.config["fb_comments"]                         # an older CONFIG
        self.settle(w)
        self.one_each(w, [1])

    def test_unread_is_not_empty(self):
        w = self.go(2)
        w.bad["fb_no_read"] = True                          # the comments cannot be read, so none is sent
        self.settle(w)
        self.assertEqual(sum(map(len, self.said(w))), 0)
        self.settle(w, 1)                                   # and the next film still goes out
        self.one_each(w, [1, 2])
        w.cmd(at=SLOTS[0] + dt.timedelta(hours=30))
        self.assertEqual(sum("refused the comment" in s for s in w.sent), 1)

    def test_already_there(self):
        w = self.go()
        w.cmd(at=SLOTS[0] + MIN)
        vid = next(iter(w.fb))
        w.said[vid] = [{"id": "c1", "from": {"id": "777001"}, "message": " sayword   ONE"}]
        self.settle(w)
        self.assertEqual(len(w.said[vid]), 1)
        w = self.go()
        w.cmd(at=SLOTS[0] + MIN)
        vid = next(iter(w.fb))
        w.said[vid] = [{"id": "c2", "from": {"id": "5"}, "message": "SAYWORD one"},
                       {"id": "c3", "from": {"id": "777001"}, "message": "thank you"}]
        self.settle(w)                                      # a viewer's copy and the owner's reply are not our comment
        self.assertEqual([m["message"] for m in w.said[vid]].count("SAYWORD one"), 2)

    def test_hidden_film_gets_none(self):
        w = self.go()
        w.fb_hidden = True
        self.settle(w)
        self.assertEqual(self.said(w), [])

    def test_odd_answer_never_stops_the_posts(self):
        for said in (b"[]", b'{"data": [null]}', b'{"data": null}', b"{}"):
            w = self.go(2)
            w.hook = lambda n, method, url: Resp(200, {}, said) if "/comments" in url else None
            self.settle(w)
            self.settle(w, 1)
            self.one_each(w, [1, 2])
            self.assertNotIn("run_failed", w.log)


class Week(Base):
    def run_week(self, w):
        for s in SLOTS[:21]:
            ticks = [0, 20, *range(41, 480, 30)]    # outside timer, catch-up, then the half-hourly backup
            for m in ticks:
                w.t = max(w.t, s + m * MIN)
                try:
                    w.cmd()
                except Crash:
                    pass

    def test_full_week(self):
        w = self.world(30)
        self.run_week(w)
        self.one_each(w, list(range(1, 22)))
        self.assertEqual((len(w.yt), len(w.fb), len(w.ig), len(w.tt)), (21, 21, 21, 21))
        S = w.S
        self.assertEqual(S["n"]["posted"] + sum(r["state"] == "posted" and r["tries"] == 1 for x in S["items"].values() for r in x["p"].values()), 84)
        self.assertEqual(sorted([*S["items"], *S["done"]]), sorted(w.ids[:21]))
        self.assertEqual(w.names.count("slot"), 21)                 # the sign of life a watcher elsewhere reads
        self.assertTrue(all("still waiting after this one" in t for t in w.sent))
        self.assertLess(len(w.commits), 21 * 13)
        self.assertLess(len(w.state), 9000)
        print(f"\nweek: 21 slots, {sum(map(len, w.live().values()))} posts, {len(w.commits)} saves, record {len(w.state)} bytes")

    def test_rough_weeks(self):
        """One call in 40 dies, vanishes or errors, at random. Never two posts of one item on one platform."""
        done = 0
        for seed in range(12):
            rnd = random.Random(seed)
            w = self.world(30)

            def hook(n, m, u, rnd=rnd):
                if rnd.random() < 1 / 40:
                    return rnd.choice(["die-before", "die-after", "lose-before", "lose-after", Resp(500, {}, b"{}"), Resp(400, {}, b"{}")])
            w.hook = hook
            self.run_week(w)
            for p, got in w.live().items():
                self.assertEqual(len(got), len(set(got)), (seed, p))
                done += len(got)
            started = [r for r in w.rel.values() if r["name"] == "used"]
            self.assertEqual(len(started), len(w.S["items"]) + len(w.S["done"]))
            slots = [x["slot"] for x in w.S["items"].values()]
            self.assertEqual(len(slots), len(set(slots)))
        self.assertGreater(done, 12 * 84 * 0.9)
        print(f"\nrough weeks: 12 weeks, {done} of {12 * 84} posts out, none twice")


if __name__ == "__main__":
    unittest.main()
