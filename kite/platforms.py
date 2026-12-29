"""The four platforms. Each has login(), post(), lookup(), verify() and cover().

post() ends in one of three ways: it returns (live), raises Refused (certainly not live) or raises Unsure (nobody
knows). Every id is saved the moment it exists, and a second try goes on with that id wherever the platform allows it:
  YouTube    uploads a private video, then makes that same video public
  Facebook   goes on with that same upload
  Instagram  publishes that same container
  TikTok     has no such step, so the post carries our item id, is looked up by it, and is never sent again once it has an id
`r` is this platform's saved record for the item; `save` writes it, and is called right before each step that cannot be
undone. lookup() also searches the account by our own words, in case the record itself was lost.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import urllib.parse

from .core import norm, when
from .gates import final_text
from .net import NetError

GRAPH = "https://graph.facebook.com/v24.0"
GRAPH_VIDEO = "https://graph-video.facebook.com/v24.0"
YT = "https://www.googleapis.com/youtube/v3"
YT_UP = "https://www.googleapis.com/upload/youtube/v3"
PFM = "https://api.postforme.dev/v1"
LIVE, NOT, UNKNOWN, DOUBT = "live", "not", "unknown", "doubt"


class Refused(Exception):
    place = None                                    # where Facebook wants a refused part from: (start, end)


class Unsure(Exception):
    pass


class Doubt(Exception):
    """A person has to look. Never tried again by itself."""


class LoginBad(Exception):
    """code: login_bad, wrong_account or missing_secret."""


class Item:
    def __init__(self, id, meta, video, cover, links, wide=None):
        self.id, self.meta, self.video, self.cover, self.links, self.wide = id, meta, video, cover, links, wide

    def text(self, platform):
        return final_text(self.meta, platform)


class Platform:
    name = ""

    def __init__(self, http, secrets: dict, cfg: dict, clock):
        self.http, self.s, self.cfg, self.clock = http, secrets, cfg, clock

    def secret(self, k: str) -> str:
        if not self.s.get(k):
            raise LoginBad("missing_secret")
        return self.s[k]

    def headers(self) -> dict:
        return {}

    def judge(self, r) -> dict:
        raise NotImplementedError

    def send(self, method, url, body=None, headers=None, timeout=120):
        """One try. A lost answer is Unsure."""
        try:
            return self.http(method, url, {**self.headers(), **(headers or {})}, body, timeout)
        except NetError:
            raise Unsure from None

    def post_form(self, url, data: dict) -> dict:
        return self.judge(self.send("POST", url, urllib.parse.urlencode(data).encode(),
                                    {"Content-Type": "application/x-www-form-urlencoded"}))

    def post_json(self, method, url, data: dict) -> dict:
        return self.judge(self.send(method, url, json.dumps(data).encode(), {"Content-Type": "application/json"}))

    def get(self, url, **q) -> dict:
        """Reading is safe to repeat. A refused read says nothing about whether a post is live, so it is Unsure."""
        if q:
            url += "?" + urllib.parse.urlencode(q)
        for i in range(3):
            try:
                return self.judge(self.send("GET", url))
            except (Refused, Unsure):
                self.clock.sleep(4 * (i + 1))
        raise Unsure

    def page(self, url):
        """A public page as a stranger sees it: no login is sent."""
        try:
            return self.http("GET", url, {"Accept-Language": "en-US,en;q=0.9"}, None, 60)
        except NetError:
            return None

    def cover(self, item, r) -> None:
        pass


def recent(stamp: str, r: dict, minutes: int) -> bool:
    return bool(stamp) and when(stamp.replace("+0000", "+00:00")) >= when(r["first_at"]) - dt.timedelta(minutes=minutes)


# ================================================================ YouTube
class YouTube(Platform):
    name = "youtube"
    BROKEN = ("failed", "rejected", "deleted")
    _token = None

    def headers(self):
        if not self._token:
            body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self.secret("YT_REFRESH_TOKEN"),
                                           "client_id": self.secret("YT_CLIENT_ID"), "client_secret": self.secret("YT_CLIENT_SECRET")}).encode()
            for i in range(3):
                try:
                    r = self.http("POST", "https://oauth2.googleapis.com/token", {"Content-Type": "application/x-www-form-urlencoded"}, body, 60)
                    if r.status in (400, 401):
                        raise LoginBad("login_bad")
                    if r.status == 200:
                        self._token = r.json()["access_token"]
                        break
                except NetError:
                    pass
                self.clock.sleep(4 * (i + 1))
            else:
                raise Unsure
        return {"Authorization": "Bearer " + self._token}

    def judge(self, r):
        if r.status in (200, 201):
            try:
                return r.json()
            except NetError:
                raise Unsure from None
        if r.status == 401:
            raise LoginBad("login_bad")
        if r.status >= 500 or r.status in (308, 408):
            raise Unsure
        raise Refused

    def login(self):
        rows = self.get(YT + "/channels", part="snippet,contentDetails", mine="true").get("items", [])
        if len(rows) != 1 or rows[0]["snippet"].get("customUrl", "").lstrip("@").casefold() != self.cfg["yt_handle"].lstrip("@").casefold():
            raise LoginBad("wrong_account")
        self.uploads = rows[0]["contentDetails"]["relatedPlaylists"]["uploads"]

    def status_body(self, item, privacy):
        return {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True, "license": "youtube",
                "containsSyntheticMedia": item.meta["youtube_altered_content"]}

    def session(self, r, size):
        """Ask the saved upload session: a finished upload answers with its video id. Returns id, bytes held, or None if gone."""
        a = self.send("PUT", r["session"], b"", {"Content-Range": f"bytes */{size}"})
        if a.status in (200, 201):
            return self.judge(a)["id"]
        if a.status == 308:
            rng = a.headers.get("range", "")
            return int(rng.rsplit("-", 1)[1]) + 1 if "-" in rng else 0
        if a.status >= 500:
            raise Unsure
        return None

    def find(self, item, r):
        if not getattr(self, "uploads", None):
            self.login()
        for x in self.get(YT + "/playlistItems", part="snippet", playlistId=self.uploads, maxResults=50).get("items", []):
            s = x["snippet"]
            if s.get("title") == item.meta["title"] and recent(s.get("publishedAt"), r, 10):
                vid = s["resourceId"]["videoId"]
                if (self.listed(vid) or {}).get("uploadStatus") not in self.BROKEN:
                    return vid                      # a broken upload is still in the list, but it can never go out
        return None

    def upload(self, item, r, save) -> str:
        data, start = item.video.read_bytes(), 0
        if r.get("session"):
            got = self.session(r, len(data))
            if isinstance(got, str):
                return got
            if got is None:
                r.pop("session")
                hit = self.find(item, r)
                if hit:
                    return hit
            else:
                start = got
        if not r.get("session"):
            body = {"snippet": {"title": item.meta["title"], "description": item.text("youtube"),
                                "tags": [t[1:] for t in item.meta["hashtags"]], "categoryId": "24",
                                "defaultLanguage": self.cfg["language"], "defaultAudioLanguage": self.cfg["language"]},
                    "status": self.status_body(item, "private")}
            a = self.send("POST", YT_UP + "/videos?uploadType=resumable&part=snippet,status", json.dumps(body).encode(),
                          {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": "video/mp4",
                           "X-Upload-Content-Length": str(len(data))})
            self.judge(a)
            loc = a.headers.get("location", "")
            if not loc.startswith("https://www.googleapis.com/"):
                raise Refused
            r["session"], start = loc, 0
            save()                                  # nothing exists yet; from here a lost answer can be asked for
        a = self.send("PUT", r["session"], data[start:], {"Content-Type": "video/mp4",
                      "Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"}, 1800)
        return self.judge(a)["id"]

    def listed(self, vid):
        rows = self.get(YT + "/videos", part="status", id=vid).get("items", [])
        return rows[0]["status"] if rows else None

    def post(self, item, r, save):
        if not r.get("vid"):
            r["vid"] = self.upload(item, r, save)   # a crash here costs nothing: the saved session knows the id
        got = self.post_json("PUT", YT + "/videos?part=status", {"id": r["vid"], "status": self.status_body(item, "private")})
        if item.meta["youtube_altered_content"] and got.get("status", {}).get("containsSyntheticMedia") is not True:
            raise Refused                           # the label must be on before anyone can see it
        s = None
        for _ in range(40):                         # flags and processing take a little while to read back
            s = self.listed(r["vid"])
            if s and s.get("uploadStatus") in self.BROKEN:
                for k in ("vid", "session"):
                    r.pop(k, None)
                raise Refused
            if s and s.get("madeForKids") is False and s.get("selfDeclaredMadeForKids") is False and s.get("uploadStatus") == "processed":
                break
            self.clock.sleep(15)
        if not s:
            raise Unsure
        if s.get("madeForKids") is not False or s.get("selfDeclaredMadeForKids") is not False:
            raise Refused                           # stays private
        self.post_json("PUT", YT + "/videos?part=status", {"id": r["vid"], "status": self.status_body(item, "public")})
        for _ in range(4):
            if (self.listed(r["vid"]) or {}).get("privacyStatus") == "public":
                return
            self.clock.sleep(10)
        raise Unsure

    def lookup(self, item, r):
        if not r.get("vid"):
            got = self.session(r, item.video.stat().st_size) if r.get("session") else None
            hit = got if isinstance(got, str) else self.find(item, r) if got is None else None
            if not hit:
                return NOT
            r["vid"] = hit
        s = self.listed(r["vid"])
        if s and s.get("uploadStatus") in self.BROKEN:
            for k in ("vid", "session"):            # start over with a new upload
                r.pop(k, None)
            return NOT
        return UNKNOWN if not s else LIVE if s.get("privacyStatus") == "public" else NOT

    def verify(self, r):
        s = self.listed(r["vid"])
        p = self.page("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(f"https://www.youtube.com/watch?v={r['vid']}", safe=""))
        return bool(s and s.get("privacyStatus") == "public" and s.get("madeForKids") is False and p and p.status == 200)

    def cover(self, item, r):
        """The wide picture. A film over 3 minutes is a normal video there, so this is what people see."""
        self.judge(self.send("POST", YT_UP + f"/thumbnails/set?uploadType=media&videoId={r['vid']}", (item.wide or item.cover).read_bytes(),
                             {"Content-Type": "image/jpeg"}))


# ================================================================ Meta
class Meta(Platform):
    def headers(self):
        return {"Authorization": "Bearer " + self.secret("META_PAGE_ACCESS_TOKEN")}

    def judge(self, r):
        try:
            j = r.json()
        except NetError:
            raise Unsure from None
        e = j.get("error")
        if r.status == 200 and not e:
            return j
        e = e if isinstance(e, dict) else {}
        if r.status == 401 or e.get("code") in (102, 190):
            raise LoginBad("login_bad")
        if r.status >= 500 or e.get("is_transient") or e.get("code") in (1, 2):
            raise Unsure
        no, d = Refused("parameter" if e.get("code") == 100 else ""), e.get("error_data")
        try:
            d = json.loads(d) if isinstance(d, str) else d or {}
            no.place = int(d["start_offset"]), int(d["end_offset"])
        except (ValueError, KeyError, TypeError):
            pass
        raise no

    def label(self, item, r):
        return {"is_ai_generated": "true"} if item.meta["ai_generated"] and not r.get("nolabel") else {}


UNFINISHED = ("not_started", "in_progress")


class Facebook(Meta):
    name = "facebook"

    def login(self):
        p = self.get(f"{GRAPH}/{self.secret('META_PAGE_ID')}", fields="id,name")
        if p.get("id") != self.s["META_PAGE_ID"] or p.get("name", "").strip().casefold() != self.cfg["fb_page_name"].strip().casefold():
            raise LoginBad("wrong_account")

    def state(self, vid):
        """published, failed, busy or idle."""
        j = self.get(f"{GRAPH}/{vid}", fields="status,published")
        s = j.get("status") or {}
        self.sent = (s.get("uploading_phase") or {}).get("status")
        pub = s.get("publishing_phase") or {}
        if pub.get("publish_status") == "published" or (j.get("published") is True and s.get("video_status") == "ready"):
            return "published"
        if s.get("video_status") in ("error", "expired", "upload_failed") or "error" in (pub.get("status"), (s.get("processing_phase") or {}).get("status")):
            return "failed"
        return "busy" if pub.get("status") == "in_progress" else "idle"

    def part(self, fields: dict, chunk: bytes) -> dict:
        edge = "ktktktktktktktktktktktkt"
        while edge.encode() in chunk:
            edge += "q"
        head = "".join(f'--{edge}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
        head += f'--{edge}\r\nContent-Disposition: form-data; name="video_file_chunk"; filename="chunk"\r\nContent-Type: application/octet-stream\r\n\r\n'
        return self.judge(self.send("POST", self.videos, head.encode() + chunk + f"\r\n--{edge}--\r\n".encode(),
                                    {"Content-Type": f"multipart/form-data; boundary={edge}"}, 900))

    @property
    def videos(self):
        """The Page video route. The Reels route stops at 90 seconds, which a film does not fit."""
        return f"{GRAPH_VIDEO}/{self.secret('META_PAGE_ID')}/videos"

    def upload(self, item, r, save):
        """In parts. The saved place lets a later run go on; nothing is visible before the finish."""
        size = item.video.stat().st_size
        if not r.get("session"):
            j = self.post_form(self.videos, {"upload_phase": "start", "file_size": size})
            r.update(vid=str(j["video_id"]), session=j["upload_session_id"], at_byte=int(j["start_offset"]), to_byte=int(j["end_offset"]))
            save()
        with open(item.video, "rb") as f:
            for _ in range(2000):
                if r["at_byte"] >= r["to_byte"]:
                    break
                f.seek(r["at_byte"])
                chunk = f.read(r["to_byte"] - r["at_byte"])
                for left in (2, 1, 0):              # one lost part must not cost a whole film; sending it again shows nobody anything
                    try:
                        j = self.part({"upload_phase": "transfer", "upload_session_id": r["session"], "start_offset": r["at_byte"]}, chunk)
                        break
                    except Refused as e:            # it may have this part already: go on from where it says
                        if not e.place or not r["at_byte"] < e.place[0] <= size:
                            raise
                        j = {"start_offset": e.place[0], "end_offset": e.place[1]}
                        break
                    except Unsure:
                        if not left:
                            raise
                        self.clock.sleep(10)
                if int(j["start_offset"]) <= r["at_byte"]:
                    raise Refused                   # no progress
                r["at_byte"], r["to_byte"] = int(j["start_offset"]), int(j["end_offset"])
        if r["at_byte"] != size:                    # an "ok" for a part of the file gives a broken post
            raise Refused

    def forget(self, r):
        for k in ("vid", "session", "at_byte", "to_byte", "finishing", "accepted"):
            r.pop(k, None)

    def post(self, item, r, save):
        if not r.get("finishing"):
            again, kept = bool(r.get("session")), dict(r)
            try:
                self.upload(item, r, save)
            except Refused:
                self.forget(r)                      # never finished, so nobody can see it
                if not again:
                    raise
                r.update(kept)
                if self.state(r["vid"]) == "published" or r.get("asked") or self.sent not in UNFINISHED:
                    raise Doubt from None           # the old upload may be whole, and even finished: a person has to look
                self.forget(r)
                try:
                    self.upload(item, r, save)      # Facebook would not go on with the old upload: start over once
                except Refused:
                    self.forget(r)
                    raise
        r["asked"] = True                           # never taken back: a "no" to the finish can be wrong too
        r["finishing"] = True                       # from here only Facebook can say whether it is out
        save()
        try:
            done = self.post_form(self.videos, {"upload_phase": "finish", "upload_session_id": r["session"], "title": item.meta["title"],
                                         "description": item.text("facebook"), "published": "true", **self.label(item, r)})
        except Refused as e:
            if self.state(r["vid"]) == "published":
                return
            r.pop("finishing")                      # the next try finishes this same upload
            if e.args == ("parameter",) and item.meta["ai_generated"] and not r.get("nolabel"):
                r["nolabel"] = True                 # the next try goes without the label and the owner is told
            raise
        if done.get("success") is False:
            raise Unsure
        r["accepted"] = True
        for _ in range(60):
            st = self.state(r["vid"])
            if st == "published":
                return
            if st == "failed":
                raise Doubt                         # "failed" is not proof once it had our words
            self.clock.sleep(10)
        raise Unsure

    def lookup(self, item, r):
        if not r.get("vid"):
            for v in self.get(f"{GRAPH}/{self.secret('META_PAGE_ID')}/videos", fields="id,description,created_time", limit=25).get("data", []):
                if norm(v.get("description")) == norm(item.text("facebook")) and recent(v.get("created_time"), r, 10):
                    r["vid"], r["accepted"] = str(v["id"]), True        # it has our words, so it was finished
                    break
            else:
                return NOT
        st = self.state(r["vid"])                   # Facebook is asked even if our record says "not finished": it may be an older one
        if st == "published":
            return LIVE
        if st == "failed" and (r.get("asked") or r.get("accepted") or self.sent not in UNFINISHED):
            return DOUBT                            # it may be out, so it is never sent again without a person looking
        if st == "failed":
            self.forget(r)
            return NOT
        if not r.get("accepted") and norm(self.get(f"{GRAPH}/{r['vid']}", fields="description").get("description")) == norm(item.text("facebook")):
            r["accepted"] = True                    # it only gets our words with the finish
        # accepted: Facebook publishes by itself once processing ends, so it is never "not posted"
        return UNKNOWN if st == "busy" or r.get("accepted") else NOT

    def stranger(self, url) -> str:
        """What the public gets, through the logged-out player page: visible, hidden or unclear."""
        p = self.page("https://www.facebook.com/plugins/video.php?href=" + urllib.parse.quote(url, safe=""))
        if not p or p.status != 200:
            return "unclear"
        t = p.body.decode("utf-8", "replace")
        if ".mp4" in t:
            return "visible"
        # words a person would read: Facebook's own scripts on every page also say "Unavailable"
        seen = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1\s*>|<!--.*?-->|<[^>]*>", " ", t)
        seen = re.sub(r"\s+", " ", html.unescape(seen).replace("\u2019", "'")).lower()
        return "hidden" if re.search(r"video unavailable|this video may no longer exist|this content isn't available", seen) else "unclear"

    def verify(self, r):
        """True, False, or "hidden" when a known public reel loads for a stranger and ours does not."""
        ok = self.state(r["vid"]) == "published"
        link = self.get(f"{GRAPH}/{r['vid']}", fields="permalink_url").get("permalink_url") or ""
        link = "https://www.facebook.com" + link if link.startswith("/") else link
        if not link.startswith("https://www.facebook.com/"):
            return False
        mine = self.stranger(link)
        if ok and mine == "visible":
            return True
        if ok and mine == "hidden" and self.stranger(self.cfg["fb_control_url"]) == "visible" and self.stranger(link) == "hidden":
            return "hidden"                         # hidden, control fine, still hidden
        return False

    def comments(self, r) -> list[dict]:
        return self.get(f"{GRAPH}/{r['vid']}/comments", fields="id,from,message", filter="stream", limit=100)["data"]

    def comment(self, r, text) -> str:
        """One request, never repeated here: a lost answer may mean the comment is there."""
        return self.post_form(f"{GRAPH}/{r['vid']}/comments", {"message": text})["id"]

    def cover(self, item, r):
        edge = "ktktktktktktktktktktktkt"
        body = (f'--{edge}\r\nContent-Disposition: form-data; name="is_preferred"\r\n\r\ntrue\r\n--{edge}\r\nContent-Disposition: '
                f'form-data; name="source"; filename="cover.jpg"\r\nContent-Type: image/jpeg\r\n\r\n').encode() + item.cover.read_bytes() + f"\r\n--{edge}--\r\n".encode()
        self.judge(self.send("POST", f"{GRAPH}/{r['vid']}/thumbnails", body, {"Content-Type": f"multipart/form-data; boundary={edge}"}))


class Instagram(Meta):
    name = "instagram"

    def login(self):
        p = self.get(f"{GRAPH}/{self.secret('META_IG_USER_ID')}", fields="id,username")
        if p.get("username", "").casefold() != self.cfg["ig_username"].lstrip("@").casefold():
            raise LoginBad("wrong_account")

    def state(self, cid):
        return self.get(f"{GRAPH}/{cid}", fields="status_code").get("status_code")

    def find(self, item, r):
        for m in self.get(f"{GRAPH}/{self.secret('META_IG_USER_ID')}/media", fields="id,caption,timestamp", limit=25).get("data", []):
            if norm(m.get("caption")) == norm(item.text("instagram")) and recent(m.get("timestamp"), r, 10):
                return m["id"]
        return None

    def done(self, item, r):
        if not r.get("vid"):
            try:
                r["vid"] = self.find(item, r)
            except (Refused, Unsure, LoginBad):
                pass

    def container(self, item, r):
        def make(**more):
            try:
                link = item.links("video.mp4")
            except NetError:
                raise Refused from None             # nothing was sent to Instagram
            return self.post_form(f"{GRAPH}/{self.secret('META_IG_USER_ID')}/media", {"media_type": "REELS", "video_url": link,
                "caption": item.text("instagram"), "share_to_feed": "true", **self.label(item, r), **more})["id"]
        if item.cover and not r.get("nocover"):
            try:
                cid = make(cover_url=item.links("cover.jpg"))
                r["covered"] = True
                return cid
            except (Refused, NetError):
                r["nocover"] = True                 # a cover never stops a post
        try:
            return make()
        except Refused as e:
            if e.args != ("parameter",) or not self.label(item, r):
                raise
            r["nolabel"] = True
            return make()                           # a container is not a post, so asking again is safe

    def post(self, item, r, save):
        if r.get("cid"):
            st = self.state(r["cid"])
            if st == "PUBLISHED":
                return self.done(item, r)
            if st in ("ERROR", "EXPIRED"):
                if r.get("finishing") and self.find(item, r):
                    return self.done(item, r)
                r.pop("cid")
        if not r.get("cid"):
            r["cid"] = self.container(item, r)      # not a post yet, so a lost id costs nothing
        for _ in range(90):                         # a long film takes Instagram some minutes
            st = self.state(r["cid"])
            if st == "PUBLISHED":
                return self.done(item, r)
            if st == "FINISHED":
                break
            if st in ("ERROR", "EXPIRED"):
                r.pop("cid")
                if r.pop("covered", None):
                    r["nocover"] = True
                raise Refused
            self.clock.sleep(10)
        else:
            r.pop("cid")                            # never published, and its link is dying: a new one next time
            raise Refused
        r["finishing"] = True
        save()
        try:
            r["vid"] = self.post_form(f"{GRAPH}/{self.s['META_IG_USER_ID']}/media_publish", {"creation_id": r["cid"]})["id"]
        except (Refused, Unsure):                   # Meta sometimes reports an error on a publish that went through
            self.clock.sleep(20)
            if self.state(r["cid"]) == "PUBLISHED":
                return self.done(item, r)
            raise

    def lookup(self, item, r):
        if not r.get("cid"):
            r["vid"] = self.find(item, r)
            return LIVE if r["vid"] else NOT
        st = self.state(r["cid"])
        if st == "PUBLISHED" or (r.get("finishing") and self.find(item, r)):
            self.done(item, r)
            return LIVE
        return NOT                                  # the same container is published next time, never a second one

    def verify(self, r):
        if not r.get("vid"):
            return False
        return bool(self.get(f"{GRAPH}/{r['vid']}", fields="id,permalink").get("permalink"))


# ================================================================ TikTok, through Post for Me
class TikTok(Platform):
    name = "tiktok"
    account = None

    def headers(self):
        return {"Authorization": "Bearer " + self.secret("POSTFORME_API_KEY")}

    def judge(self, r):
        if r.status in (200, 201):
            try:
                return r.json()
            except NetError:
                raise Unsure from None
        if r.status in (401, 403):
            raise LoginBad("login_bad")
        if r.status >= 500 or r.status == 408:
            raise Unsure
        raise Refused

    def login(self):
        rows = self.get(PFM + "/social-accounts", platform="tiktok", limit=50).get("data", [])
        want = self.cfg["tiktok_name"].strip().lstrip("@").casefold()
        mine = [a for a in rows if (a.get("username") or "").strip().lstrip("@").casefold() == want]
        if len(rows) != 1 or len(mine) != 1:
            raise LoginBad("wrong_account")
        if mine[0].get("status") != "connected":
            raise LoginBad("login_bad")
        self.account = mine[0]["id"]

    def result(self, pid):
        """live, not (it failed) or unknown (still working)."""
        x = (self.get(PFM + "/social-post-results", post_id=pid).get("data") or [None])[0]
        if not x:
            return UNKNOWN, None
        return (LIVE, (x.get("platform_data") or {}).get("url")) if x.get("success") else (NOT, None)

    def on_feed(self, item, r):
        """A "failed" post has twice been on TikTok all the same, so the account itself is asked too."""
        if not self.account:
            self.login()
        for v in self.get(f"{PFM}/social-account-feeds/{self.account}", limit=50).get("data", []):
            if (r.get("vid") and v.get("social_post_id") == r["vid"]) or (norm(v.get("caption")) == norm(item.text("tiktok")) and recent(v.get("posted_at"), r, 10)):
                r["url"] = v.get("platform_url")
                return True
        return False

    def post(self, item, r, save):
        if not self.account:
            self.login()
        u = self.post_json("POST", PFM + "/media/create-upload-url", {})
        try:                                        # the storage host gets the file and no login
            a = self.http("PUT", u["upload_url"], {"Content-Type": "video/mp4"}, item.video.read_bytes(), 1800)
        except NetError:
            raise Refused from None
        if a.status not in (200, 201, 204):
            raise Refused
        p = self.post_json("POST", PFM + "/social-posts", {
            "caption": item.text("tiktok"), "social_accounts": [self.account], "external_id": item.id,
            "media": [{"url": u["media_url"], "thumbnail_timestamp_ms": 1000}],
            "platform_configurations": {"tiktok": {"privacy_status": "public", "allow_comment": True, "allow_duet": True,
                                                   "allow_stitch": True, "is_ai_generated": item.meta["ai_generated"]}}})
        r["vid"] = p["id"]
        save()
        for _ in range(40):
            st, url = self.result(r["vid"])
            if st == LIVE:
                r["url"] = url
                return
            if st == NOT:
                if self.on_feed(item, r):
                    return
                raise Doubt                         # "failed" is not proof, and the account's list can lag for long
            self.clock.sleep(15)
        raise Unsure

    def lookup(self, item, r):
        rows = self.get(PFM + "/social-posts", external_id=item.id, limit=50).get("data", [])
        ids = {p["id"] for p in rows if p.get("external_id") == item.id} | ({r["vid"]} if r.get("vid") else set())
        seen = {pid: self.result(pid) for pid in ids}
        for pid, (st, url) in seen.items():
            if st == LIVE:
                r["vid"], r["url"] = pid, url
                return LIVE
        if self.on_feed(item, r):
            return LIVE
        return NOT if not seen else UNKNOWN if any(st == UNKNOWN for st, _ in seen.values()) else DOUBT

    def verify(self, r):
        return self.result(r["vid"])[0] == LIVE if r.get("vid") else bool(r.get("url"))


ALL = {c.name: c for c in (YouTube, Facebook, Instagram, TikTok)}
