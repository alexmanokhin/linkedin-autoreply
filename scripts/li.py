"""LinkedIn page access: a dedicated Chrome driven over its local debugging port (127.0.0.1 only)."""
import asyncio, json, os, random, re, subprocess, time, urllib.request
import websockets

CHROME = os.getenv("LI_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
BASE = os.getenv("LI_BASE", "https://www.linkedin.com")


class Pause(Exception):
    """LinkedIn shows a warning, a limit or a lost session: wait, then look again."""


class NotSent(Exception):
    """The message may not have gone out. An ordinary error for this round, never a reason to stop."""


INBOX = r"""(() => {
  const t=e=>((e||{}).textContent||'').replace(/\s+/g,' ').trim();
  return [...document.querySelectorAll('li.msg-conversation-listitem')].map(el=>({
    name:t(el.querySelector('.msg-conversation-listitem__participant-names, .msg-conversation-card__participant-names')),
    snip:t(el.querySelector('.msg-conversation-card__message-snippet'))})).filter(r=>r.name);
})()"""
SCROLL = r"""(() => {
  const li=document.querySelector('li.msg-conversation-listitem'); if(!li) return 0;
  let e=li.parentElement;
  while(e && !(e.scrollHeight>e.clientHeight+50 && /auto|scroll/.test(getComputedStyle(e).overflowY))) e=e.parentElement;
  if(e) e.scrollTop=e.scrollHeight;
  const b=[...document.querySelectorAll('button')].find(b=>/load more conversations/i.test(b.innerText||'')); if(b) b.click();
  return document.querySelectorAll('li.msg-conversation-listitem').length;})()"""
LOCATE = r"""((name) => {
  const t=e=>((e||{}).textContent||'').replace(/\s+/g,' ').trim();
  const el=[...document.querySelectorAll('li.msg-conversation-listitem')].find(e=>
    t(e.querySelector('.msg-conversation-listitem__participant-names, .msg-conversation-card__participant-names'))===name);
  if(!el) return null;
  el.scrollIntoView({block:'center'});
  const r=el.getBoundingClientRect(); return {x:r.x+r.width*0.45, y:r.y+r.height*0.5};
})(%s)"""
THREAD = r"""(() => {
  let who='';
  const msgs=[...document.querySelectorAll('li.msg-s-message-list__event')].map(el=>{
    const w=(el.querySelector('.msg-s-message-group__name')||{}).innerText; if(w) who=w.trim();
    return {who, body:((el.querySelector('.msg-s-event-listitem__body')||{}).innerText||'').trim()};
  }).filter(m=>m.body);
  const ed=document.querySelector('div.msg-form__contenteditable[contenteditable="true"]');
  const btn=document.querySelector('button.msg-form__send-button, button.msg-form__send-btn');
  const hdr=(document.querySelector('.msg-entity-lockup__entity-title, .msg-thread__link-to-profile, a.msg-compose__profile-link, .msg-connections-typeahead__top-fixed-section .artdeco-pill__text')||{}).innerText||'';
  const c=e=>{if(!e)return null;const r=e.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}};
  return {hdr:hdr.trim().split('\n')[0].trim(), msgs, ed:c(ed), typed:ed?ed.innerText.trim():null, btn:c(btn), disabled:btn?btn.disabled:null};
})()"""
WARN = r"""(()=>/(unusual activity|your account (is|has been) (temporarily )?restricted|temporarily limited|verify (it's|its) you|security verification|weekly limit)/i.test(document.body.innerText)
  && !document.querySelector('li.msg-conversation-listitem'))()"""
GET = r"""(async (path) => {
  const csrf=(document.cookie.match(/JSESSIONID="?([^";]+)/)||[])[1];
  const r=await fetch(path,{credentials:'include',headers:{'csrf-token':csrf,'x-restli-protocol-version':'2.0.0',
    'accept':'application/vnd.linkedin.normalized+json+2.1'}});
  return {status:r.status, body:await r.text()};})(%s)"""
ACCEPT = r"""(async (id, secret) => {
  const csrf=(document.cookie.match(/JSESSIONID="?([^";]+)/)||[])[1];
  const r=await fetch(`/voyager/api/relationships/invitations/${id}?action=accept`,{method:'POST',credentials:'include',
    headers:{'csrf-token':csrf,'content-type':'application/json','x-restli-protocol-version':'2.0.0'},
    body:JSON.stringify({invitationId:id,invitationSharedSecret:secret,isGenericInvitation:false})});
  return {status:r.status, body:(await r.text()).slice(0,200)};})(%s, %s)"""
RELATION = ("/voyager/api/identity/dash/profiles?q=memberIdentity&memberIdentity=%s"
            "&decorationId=com.linkedin.voyager.dash.deco.identity.profile.TopCardSupplementary-120")


async def nap(lo, hi):
    k = float(os.getenv("LI_SPEED", "1"))
    await asyncio.sleep(random.uniform(lo, hi) * k)


def start_chrome(port, profile):
    """Start the bot's own Chrome if it is not running. The LinkedIn login lives in this profile."""
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5).read()
        return False
    except Exception:
        pass
    os.makedirs(os.path.expanduser(profile), exist_ok=True)
    subprocess.Popen([CHROME, f"--remote-debugging-port={port}", f"--user-data-dir={os.path.expanduser(profile)}",
                      "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
                      "--disable-renderer-backgrounding", "--no-first-run", "--no-default-browser-check", f"{BASE}/messaging/"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    time.sleep(15)
    return True


class Page:
    """One LinkedIn tab."""

    def __init__(self, ws):
        self.ws, self.i = ws, 0

    @classmethod
    async def open(cls, port):
        tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=8))
        tab = next((t for t in tabs if t.get("type") == "page" and (t.get("url") or "").startswith(BASE)), None)
        if not tab:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{BASE}/messaging/", method="PUT")
            tab = json.load(urllib.request.urlopen(req, timeout=8))
            await asyncio.sleep(6)
        p = cls(await asyncio.wait_for(websockets.connect(tab["webSocketDebuggerUrl"], max_size=None), timeout=15))
        await p.call("Page.enable")
        if await p.js("document.visibilityState") != "visible":  # a hidden tab silently ignores clicks
            await p.call("Page.bringToFront")
        return p

    async def close(self):
        await self.ws.close()

    async def call(self, method, **params):
        self.i += 1
        mid = self.i
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            m = json.loads(await asyncio.wait_for(self.ws.recv(), timeout=90))
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if r.get("exceptionDetails"):
            raise RuntimeError(str(r["exceptionDetails"])[:400])
        return r.get("result", {}).get("value")

    async def goto(self, path, lo=5, hi=7):
        await self.call("Page.navigate", url=BASE + path)
        await nap(lo, hi)

    async def check(self):
        """Raise Pause when LinkedIn is unhappy or the login is gone."""
        cookies = (await self.call("Network.getCookies", urls=[BASE])).get("cookies", [])
        if not any(c["name"] == "li_at" for c in cookies):
            raise Pause("not logged in to LinkedIn")
        if await self.js(WARN):
            raise Pause("LinkedIn shows a warning or a verification page")

    async def api(self, path):
        r = await self.js(GET % json.dumps(path))
        if r["status"] in (401, 403, 429):
            raise Pause(f"HTTP {r['status']} from LinkedIn")
        if r["status"] != 200:
            raise RuntimeError(f"HTTP {r['status']} on {path[:80]}")
        return json.loads(r["body"])

    # ---- reading ----
    async def inbox(self, depth=0):
        await self.goto("/messaging/")
        rows, last, same = await self.js(INBOX) or [], 0, 0
        while len(rows) < depth and same < 3:
            n = await self.js(SCROLL)
            same = same + 1 if n == last else 0
            last = n
            await nap(1.5, 2.5)
            rows = await self.js(INBOX) or []
        return rows

    async def open_row(self, name):
        """Open a conversation from the list. Returns the thread or None when another one is open."""
        for _ in range(2):  # the second measure is after the scroll has settled
            pos = await self.js(LOCATE % json.dumps(name))
            if not pos:
                return None
            await nap(0.8, 1.5)
        pos = await self.js(LOCATE % json.dumps(name))
        await self.click(pos)
        await nap(2.5, 4)
        th = await self.js(THREAD)
        return th if th["msgs"] and " ".join(th["hdr"].split()).lower() == name.lower() else None

    async def open_person(self, urn, first, wait_history=False):
        """Open the message window for one member. Old messages sometimes appear a few seconds late."""
        await self.goto(f"/messaging/compose/?recipient={urn}")
        th = await self.js(THREAD)
        for _ in range(3):
            if first.lower() in th["hdr"].lower() and (th["msgs"] or not wait_history):
                break
            await nap(3, 5)
            th = await self.js(THREAD)
        if not wait_history:
            await nap(1, 2)
            th = await self.js(THREAD)
        return th

    async def invites(self, cap=3000):
        """Pending connection requests, newest first."""
        out, start, token = {}, 0, None
        while start < cap:
            q = f"/voyager/api/relationships/invitationViews?q=receivedInvitation&start={start}&count=100&invitationType=CONNECTION"
            d = await self.api(q + (f"&paginationToken={token}" if token else ""))
            inc = d.get("included", [])
            idx = {e.get("entityUrn"): e for e in inc}
            for e in inc:
                if not e.get("$type", "").endswith("invitation.Invitation") or e.get("invitationType") != "PENDING" or not e.get("*fromMember"):
                    continue
                p = idx.get(e["*fromMember"], {})
                inv_id = e["entityUrn"].split(":")[-1]
                out[inv_id] = {"id": inv_id, "secret": e.get("sharedSecret"), "sent_ms": e.get("sentTime") or 0,
                               "note": (e.get("message") or "").strip(), "public_id": (p.get("publicIdentifier") or "").lower(),
                               "urn": (p.get("dashEntityUrn") or "").split(":")[-1], "about": p.get("occupation") or "",
                               "name": " ".join(f"{p.get('firstName', '')} {p.get('lastName', '')}".split())}
            elems = (d.get("data") or {}).get("*elements") or []
            token = ((d.get("data") or {}).get("metadata") or {}).get("paginationToken")
            if len(elems) < 100:
                break
            start += 100
            await nap(4, 9)
        return sorted(out.values(), key=lambda x: -x["sent_ms"])

    async def relation(self, public_id):
        """(member urn, connected?) for a public profile id."""
        import urllib.parse
        inc = (await self.api(RELATION % urllib.parse.quote(public_id))).get("included", [])
        rel = next((e for e in inc if (e.get("$type") or "").endswith("MemberRelationship")), None)
        if not rel:
            return "", False
        u = rel.get("memberRelationshipUnion") or {}
        return rel["entityUrn"].split(":")[-1], bool(u.get("connection") or u.get("*connection"))

    # ---- acting ----
    async def accept(self, inv):
        r = await self.js(ACCEPT % (json.dumps(inv["id"]), json.dumps(inv["secret"])))
        if r["status"] in (401, 403, 429):
            raise Pause(f"HTTP {r['status']} on accepting a request")
        return r["status"] in (200, 201)

    async def click(self, pos):
        await self.call("Input.dispatchMouseEvent", type="mouseMoved", x=pos["x"], y=pos["y"])
        await asyncio.sleep(0.1)
        for t in ("mousePressed", "mouseReleased"):
            await self.call("Input.dispatchMouseEvent", type=t, x=pos["x"], y=pos["y"], button="left", clickCount=1)

    async def type(self, text):
        for ch in text:
            if ch == "\n":  # Shift+Enter is a new line, a plain Enter would send
                p = dict(key="Enter", code="Enter", windowsVirtualKeyCode=13, modifiers=8)
                await self.call("Input.dispatchKeyEvent", type="keyDown", text="\r", unmodifiedText="\r", **p)
                await self.call("Input.dispatchKeyEvent", type="keyUp", **p)
            else:
                await self.call("Input.dispatchKeyEvent", type="keyDown", text=ch, unmodifiedText=ch, key=ch)
                await self.call("Input.dispatchKeyEvent", type="keyUp", key=ch)
            await nap(0.03, 0.08)

    async def send(self, expect, text, before_click):
        """Type and send into the open conversation. before_click() records the attempt, so a crash never sends twice."""
        await self.check()
        th = await self.js(THREAD)
        if expect.lower() not in th["hdr"].lower():
            raise ValueError(f"open conversation is {th['hdr']!r}, expected {expect!r}")
        if not th["ed"] or th["typed"]:
            raise ValueError("message box is missing or not empty")
        await self.click(th["ed"])
        await nap(0.6, 1.4)
        await self.type(text)
        await nap(1, 2)
        th = await self.js(THREAD)
        first = next(l for l in text.split("\n") if l.strip()).strip()
        if first not in (th["typed"] or "") or th["disabled"] or not th["btn"]:
            raise NotSent("text did not land in the message box or Send is disabled")
        before_click()
        await self.click(th["btn"])
        for _ in range(8):
            await nap(2, 3)
            th = await self.js(THREAD)
            # they may answer within seconds: look at the last few messages, not only at the last one
            if not th["typed"] and any(first in m["body"] for m in th["msgs"][-6:]):
                await self.check()
                return
        await self.check()
        raise NotSent("sent, but the message is not visible in the conversation")


def slug(url):
    import urllib.parse
    m = re.search(r"/in/([^/?#]+)", url or "")
    return urllib.parse.unquote(m.group(1)).lower() if m else ""
