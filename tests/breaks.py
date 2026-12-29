"""Break one rule at a time in a copy of this repo and check that the tests notice.   python tests/breaks.py [word [part parts]]

A break only counts as caught when a test fails. A run that takes too long, or a break that no longer fits the code, does not.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUB, PLAT, STORE, YML = "kite/publisher.py", "kite/platforms.py", "kite/store.py", ".github/workflows/publish.yml"
INTENT = "        self.save()                                 # the intent is on record before anything is sent\n"
BREAKS = [
    ("a second try without asking", PUB, "        if r[\"tries\"] and seen != NOT:", "        if False:"),
    ("no search before the first try", PUB, "        if seen == LIVE:", "        if seen == LIVE and r[\"tries\"]:"),
    ("first try without a search answer", PUB, "or (seen != NOT and not fresh)", ""),
    ("old posts count", PLAT, ">= when(r[\"first_at\"]) - dt.timedelta(minutes=minutes)", "> when(\"2000-01-01T00:00:00Z\")"),
    ("only the opening is compared", "kite/core.py", ".strip().lower()", ".strip().lower()[:60]"),
    ("same Facebook words allowed", PUB, ',\n                short_hash("f" + norm(c["facebook"]))]', "]"),
    ("slot open again after a repair", PUB, ' and iso(slot) > self.S.get("repaired", "")', ""),
    ("repair tells nobody", PUB, "        if new:\n", "        if False:\n"),
    ("broken upload found again", PLAT, 'if (self.listed(vid) or {}).get("uploadStatus") not in self.BROKEN:', "if True:"),
    ("broken upload kept", PLAT, '        if s and s.get("uploadStatus") in self.BROKEN:\n            for k in ("vid", "session"):            #', '        if False:\n            for k in ("vid", "session"):            #'),
    ("new draft shows late", "enqueue.py", "for wait in (0, 2, 4, 8, 16):", "for wait in (0,):"),
    ("rename loses the queue label", "enqueue.py", '"-f", f"tag_name={tag}", ', ""),
    ("used mark loses the queue label", STORE, '"tag_name": tag, ', ""),
    ("item taken while it changes", "enqueue.py", 'if self.on_hold(tag).get("name") != "hold":', "if False:"),
    ("intent not saved first", PUB, INTENT, '        r["tries"] -= 1; self.save(); r["tries"] += 1\n'),
    ("sent before the release is marked", PUB, "        self.mark(x)\n        log(\"trying\"", "        log(\"trying\""),
    ("older record accepted", PUB, 'if q["used"] - known(self.S):', "if False:"),
    ("new record beside an old queue", STORE, 'if self.queue()["all"]:', "if False:"),
    ("missing record starts empty", STORE, 'raise Stop("state_missing")', "s = self.empty([])"),
    ("another run's write taken for ours", STORE, "if sha == mine:", "if sha != self.sha:"),
    ("clash ignored", STORE, '            if sha != self.sha:\n                raise Stop("another_run_active")', '            body["sha"] = self.sha = sha'),
    ("late limit ignored", PUB, "in_time = now - slot <= LATE", "in_time = True"),
    ("late claim has no time of its own", PUB, '"until": iso(now + POST_FOR)', '"until": iso(slot + LATE)'),
    ("switch accepts anything", "kite/__main__.py", '== "yes"', '!= "no"'),
    ("three tries", "kite/core.py", "MAX_TRIES = 2", "MAX_TRIES = 3"),
    ("approval not checked at the claim", PUB, 'if box["digest"] != gates.digest(item.meta, box["video_sha"], box["cover_sha"], box.get("wide_sha")) or box["video_sha"][:12] != item.id:', "if False:"),
    ("approval not checked later", PUB, 'ok = box["digest"] == x["digest"] and', "ok ="),
    ("catch-up takes uncertain ones", PUB, 'r["state"] in ("failed", "halted") and not r["tries"]', 'r["state"] in ("failed", "halted", "unsure")'),
    ("catch-up ignores the switch", PUB, '        queue = self.open()["items"]\n        if not self.enabled:', '        queue = self.open()["items"]\n        if False:'),
    ("alerts kept in memory only", PUB, "        self.S[\"outbox\"][key] = WORDS[word].format(**kw)\n        self.save()", "        self.S[\"outbox\"][key] = WORDS[word].format(**kw)"),
    ("dead timer not noticed", PUB, 'if self.S["backup"] >= 2:', "if False:"),
    ("no sign of life", PUB, 'iso(slot), iso(now), "slot"', 'iso(slot), iso(now), "state"'),
    ("quiet repo falls asleep", PUB, "        if not self.enabled:\n            if now", "        if not self.enabled:\n            if False and now"),
    ("YouTube public at once", PLAT, '"status": self.status_body(item, "private")}\n            a =', '"status": self.status_body(item, "public")}\n            a ='),
    ("made for kids", PLAT, '"selfDeclaredMadeForKids": False, "embeddable"', '"selfDeclaredMadeForKids": True, "embeddable"'),
    ("altered-content label always off", PLAT, '"containsSyntheticMedia": item.meta["youtube_altered_content"]', '"containsSyntheticMedia": False'),
    ("altered-content label not confirmed", PLAT, 'if item.meta["youtube_altered_content"] and got', "if False and got"),
    ("any Facebook page reads as hidden", PLAT, 'if re.search(r"video unavailable|this video may no longer exist|this content isn\'t available", seen)', 'if "unavailable" in t.lower()'),
    ("hidden reel ignored", PLAT, 'return "hidden"                         #', "return True  #"),
    ("TikTok failure believed", PLAT, 'raise Doubt                         # "failed" is not proof, and', 'raise Refused  # "failed" is not proof, and'),
    ("TikTok failure believed later", PLAT, "in seen.values()) else DOUBT", "in seen.values()) else NOT"),
    ("TikTok list not asked after a failure", PLAT, "                if self.on_feed(item, r):\n", "                if False:\n"),
    ("TikTok list not asked later", PLAT, "        if self.on_feed(item, r):\n            return LIVE", "        if False:\n            return LIVE"),
    ("TikTok private", PLAT, '"privacy_status": "public"', '"privacy_status": "private"'),
    ("index at the end allowed", "kite/gates.py", "if not streamable(video):", "if False:"),
    ("any frame rate allowed", "kite/gates.py", "m[\"fps\"] not in FPS", "not 24 <= m[\"fps\"] <= 60"),
    ("eleven minutes allowed", "kite/gates.py", "595.0, 3.0", "660.0, 3.0"),
    ("words that must be there", "kite/gates.py", "if any(w.casefold() not in t.casefold() for w in required for t in texts.values()):", "if False:"),
    ("any day is a slot", "kite/core.py", 'if day.weekday() in cfg["slot_days"] else ()', ""),
    ("no last look at the kind", PUB, "return k in gates.KINDS and k != kind", "return False"),
    ("GitHub trouble taken for an answer", PUB, "raise NetError(e.code) from None", "k = None"),
    ("low stock said without having looked", PUB, "                return None\n", "                pass\n"),
    ("stock of both kinds together", PUB, 'q["ready"] and self.kind(q) == kind', 'q["ready"]'),
    ("length not held to the kind", "kite/gates.py", "elif kind and", "elif False and"),
    ("Shorts too close to films", "kite/core.py", 'h = sorted(c["slot_hours"] + c["short_hours"])', 'h = c["slot_hours"]'),
    ("Facebook finish before all parts", PLAT, "if r[\"at_byte\"] != size:", "if False:"),
    ("Facebook words not looked at", PLAT, "            r[\"accepted\"] = True                    #", "            pass  #"),
    ("one hidden look is enough", PLAT, ' and self.stranger(link) == "hidden":', ":"),
    ("Facebook failure believed", PLAT, 'raise Doubt                         # "failed" is not proof once', 'raise Refused  # "failed" is not proof once'),
    ("Facebook failure believed later", PLAT, 'if st == "failed" and (r.get("asked") or r.get("accepted") or self.sent not in UNFINISHED):', "if False:"),
    ("Facebook starts over whatever the old upload is", PLAT, 'r.get("asked") or self.sent not in UNFINISHED:', "False:"),
    ("a refused finish forgotten", PLAT, '(r.get("asked") or r.get("accepted") or', '(r.get("accepted") or'),
    ("Facebook's own place not used", PLAT, "if not e.place or", "if True or"),
    ("catch-up without a second run", PUB, "BY_HAND = dt.timedelta(hours=30)", "BY_HAND = POST_FOR"),
    ("tall picture on YouTube", PLAT, "(item.wide or item.cover)", "item.cover"),
    ("Facebook part lost for good", PLAT, "for left in (2, 1, 0):", "for left in (0,):"),
    ("Facebook upload never started over", PLAT, "                if not again:\n", "                if True:\n"),
    ("error text printed", "kite/__main__.py", 'print("run_failed", os', 'print("run_failed", e, os'),
    ("repo key replaced", "push_secrets.py", '    if there:\n', "    if False:\n"),
    ("new key when this PC has none", "push_secrets.py", "if there and not key:", "if False:"),
    ("secrets to another repo", "push_secrets.py", "if code or not m or m[1].casefold() != repo.casefold():", "if False:"),
    ("used video queued again", "enqueue.py", ' or (rel and rel.get("name") == "used")', ""),
    ("crash report always", YML, "if: failure()", "if: always()"),
    ("crash report never", YML, "if: failure()", "if: cancelled()"),
    ("runs on forks", YML, "    if: github.ref == 'refs/heads/main' && github.event.repository.fork == false\n    runs-on: ubuntu-24.04\n    timeout-minutes: 90", "    if: github.ref == 'refs/heads/main'\n    runs-on: ubuntu-24.04\n    timeout-minutes: 90"),
    ("runs on any branch", YML, "    if: github.ref == 'refs/heads/main' && github.event.repository.fork == false\n    runs-on: ubuntu-24.04\n    timeout-minutes: 90", "    if: github.event.repository.fork == false\n    runs-on: ubuntu-24.04\n    timeout-minutes: 90"),
    ("runs overlap", YML, "group: publish\n", "group: publish-${{ github.run_id }}\n"),
    ("comment without its switch", PUB, 'if self.comment and self.cfg["fb_comments"]:', 'if self.cfg["fb_comments"]:'),
    ("comment on old films", PUB, 'and when(r["sent_at"]) >= when(since)', ""),
    ("comment judged by when it was found", PUB, 'when(r["sent_at"]) >= when(since)', 'when(r["live_at"]) >= when(since)'),
    ("comment before the public sees it", PUB, 'or r.get("verified") is not True or not r.get("vid") or c.get("end")', 'or not r.get("vid") or c.get("end")'),
    ("comment intent not saved", PUB, '            self.save()                             # on record before it is sent\n', ''),
    ("refused comment sent again", PUB, '                c["no"] = True\n', '                del c["asked"]\n'),
    ("lost comment sent again", PUB, '            if c.get("asked"):\n                c["looks"] += 1', '            if False:\n                c["looks"] += 1'),
    ("lost comment forgotten when switched off", PUB, 'or not (fresh or c.get("asked"))', "or not fresh"),
    ("nameless comment not ours", PUB, '(m.get("from") or {"id": page})', '(m.get("from") or {})'),
    ("viewer's comment taken for ours", PUB, ' if (m.get("from") or {"id": page}).get("id") == page}', "}"),
    ("owner's comment taken for ours", PUB, 'if c["words"] in there:', "if there:"),
    ("same comment every time", PUB, '[self.S.get("talk_n", 0) % len(self.cfg["fb_comments"])]', "[0]"),
    ("comment error stops the run", PUB, "except (Unsure, Refused, LoginBad, AttributeError, KeyError, TypeError, ValueError):\n                if now", "except (Unsure, Refused, LoginBad):\n                if now"),
    ("bad comment wordings stop the posts", "kite/core.py", '            c["fb_comments"] = None', '            raise ValueError'),
    ("hung run never reported", YML, "        timeout-minutes: 80 ", "        # "),
]


def one(b):
    name, file, old, new = b
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        d = Path(t) / "r"
        shutil.copytree(ROOT, d, ignore=shutil.ignore_patterns(".venv", ".git", "private", "__pycache__"))
        text = (d / file).read_text(encoding="utf-8")
        if text.count(old) != 1:
            return name, "DOES NOT FIT"
        (d / file).write_text(text.replace(old, new), encoding="utf-8", newline="\n")
        # the slow tests with real video files only matter for the file gates
        parts = [("test_parts.py", ["Media"]), ("test_publisher.py", ["Items", "TwoKinds"])] if file == "kite/gates.py" else [
            ("test_parts.py", ["Privacy", "Workflow"]), ("test_publisher.py", ["TwoKinds", "Slots", "Lost", "Comments", "Rules", "Items"]), ("test_publisher.py", [])]        # quick ones first
        for part, names in parts:
            only = [x for n in names for x in ("-k", n)]
            try:
                r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-f", "-s", "tests", "-p", part, *only], cwd=d, capture_output=True, text=True, timeout=900)
            except subprocess.TimeoutExpired:
                return name, "TOO SLOW"
            if r.returncode:
                hit = [x for x in r.stderr.splitlines() if x.startswith(("FAIL:", "ERROR:"))]
                return name, "caught by " + hit[0].split()[1] if hit else "NOT RUN"
        return name, "MISSED"


if __name__ == "__main__":
    chosen = [b for b in BREAKS if not sys.argv[1:] or sys.argv[1] in ("all", b[0]) or sys.argv[1] in b[0]]
    if len(sys.argv) == 4:
        chosen = chosen[int(sys.argv[2])::int(sys.argv[3])]
        assert chosen, "no such part"
    bad = 0
    with ThreadPoolExecutor(min(3, os.cpu_count() or 1)) as pool:
        for name, said in (f.result() for f in as_completed([pool.submit(one, b) for b in chosen])):
            bad += not said.startswith("caught")
            print(f"{name}: {said}", flush=True)
    print(f"{len(chosen) - bad} of {len(chosen)} breaks caught")
    sys.exit(bool(bad))
