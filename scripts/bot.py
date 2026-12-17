"""LinkedIn auto-replier: one loop, one action per round.

    python bot.py            # loop (launchd runs this)
    python bot.py --once     # one round, then exit
    python bot.py --check    # is everything ready? reads only, changes nothing

Order in a round: 1) people who answered the bot, 2) keyword sent as a message, 3) connection requests and commenters who asked
for a material, newest first, 4) notes from possible clients, 5) follow-ups, 6) plain requests (accept only, if switched on).
"mode": "preview" writes what it would do to data/preview.jsonl and sends, accepts and changes nothing on LinkedIn
(opening a conversation still marks it as read).
"""
import asyncio, csv, hashlib, json, os, random, re, sys, time, traceback, urllib.parse, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from li import NotSent, Page, Pause, nap, slug, start_chrome  # noqa: E402
from brain import Brain, ClaudeDown, claude  # noqa: E402

HOME = os.path.expanduser(os.getenv("LI_HOME", "~/linkedin-autoreply"))
DATA = os.path.join(HOME, "data")
CFG, MATS, B, TZ = {}, {}, None, None
P = lambda n: os.path.join(DATA, n)


def load():
    """Settings are read again every round: an edit works without a restart."""
    global CFG, MATS, B, TZ
    CFG = json.load(open(os.path.join(HOME, "config.json")))
    MATS = json.load(open(os.path.join(HOME, "materials.json")))
    B, TZ = Brain(CFG, HOME), ZoneInfo(CFG["timezone"])
    try:
        for line in open(os.path.join(HOME, ".env")):
            if "=" in line and not line.startswith("#"):
                k, v = line.strip().split("=", 1)
                if v:
                    os.environ[k] = v.strip('"')
    except FileNotFoundError:
        pass


now = lambda: datetime.now(TZ)
live = lambda: CFG["mode"] == "live"


def jread(name, default):
    try:
        return json.load(open(P(name)))
    except FileNotFoundError:
        return default


def jwrite(name, obj):
    tmp = P(name + ".tmp")
    json.dump(obj, open(tmp, "w"), ensure_ascii=False, indent=1)
    os.replace(tmp, P(name))


def lines(name):
    try:
        return [json.loads(l) for l in open(P(name)) if l.strip()]
    except FileNotFoundError:
        return []


def append(name, row):
    with open(P(name), "a") as f:
        f.write(json.dumps({"ts": now().isoformat()[:19], **row}, ensure_ascii=False) + "\n")


def log(msg):
    line = f"{now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    open(P("bot.log"), "a").write(line + "\n")


def tell(text):
    """Telegram, if TG_BOT_TOKEN and TG_CHAT_ID are in .env. Everything is in the log anyway."""
    tok, chat = os.getenv("TG_BOT_TOKEN"), os.getenv("TG_CHAT_ID")
    if tok and chat:
        try:
            body = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", body, timeout=20).read()
        except Exception as e:
            log(f"telegram failed: {type(e).__name__}")


def preview(what, name, text, why=""):
    append("preview.jsonl", {"what": what, "name": name, "text": text, "why": why})
    log(f"PREVIEW {what} -> {name}: {text[:80]!r} {why}")


# ---------- state ----------
def day():
    s = jread("day.json", {})
    if s.get("day") != f"{now():%Y-%m-%d}":
        s = {"day": f"{now():%Y-%m-%d}", "first": 0, "replies": 0, "accepts": 0, "followups": 0}
    return s


def left(kind):
    return CFG["limits"][{"first": "first_messages", "replies": "replies", "accepts": "accepts", "followups": "followups"}[kind]] - day()[kind]


def bump(kind):
    s = day()
    s[kind] += 1
    if kind == "first":  # spread the rest of the day's messages evenly instead of sending them all in the morning
        end = datetime.combine(now().date(), datetime.strptime(CFG["active_hours"][1], "%H:%M").time(), TZ)
        rest = (end - now()).total_seconds() / max(1, CFG["limits"]["first_messages"] - s["first"])
        s["next_first"] = time.time() + min(3600, max(random.uniform(60, 180), rest * random.uniform(0.6, 1.0)))
    jwrite("day.json", s)


def stoplist():
    try:
        rows = [l.strip().lower() for l in open(os.path.join(HOME, "do_not_contact.txt")) if l.strip() and not l.startswith("#")]
    except FileNotFoundError:
        rows = []
    return {slug(r) or r for r in rows}


def done_keys():
    """Profile ids of everyone the bot wrote to, tried to write to, or found an older message of ours with."""
    return {str(r[k]).lower() for f in ("sent.jsonl", "already.jsonl") for r in lines(f) for k in ("public_id", "urn") if r.get(k)}


def off_limits(it, done):
    """By profile id, because names repeat. Names count only for do_not_contact.txt."""
    return bool({(it.get("public_id") or "-").lower(), (it.get("urn") or "-").lower()} & done
                or {(it.get("public_id") or "-").lower(), it["name"].lower()} & stoplist())


def previewed():
    return {(r["what"], r["name"]) for r in lines("preview.jsonl")} if not live() else set()


def first_name(name):
    for w in re.split(r"\s+", name):
        w = re.sub(r"[^\w'’-]", "", w)
        if len(w) > 1 and w.lower().rstrip(".") not in ("md", "mr", "mrs", "ms", "dr", "eng", "muhammad", "mohammad"):
            return w.capitalize() if w.isupper() else w
    return (name.split() or [""])[0]


def material_for(text):
    """Material id when a short message is a keyword ("GUIDE", "guide please"), else ''."""
    t = " ".join((text or "").split())
    if 0 < len(t) <= 40:
        for mid, m in MATS.items():
            if any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", t, re.I) for w in m["words"]):
                return mid
    return ""


async def deliver(c, name, text, kind, meta, on_click=None):
    """Send into the open conversation and log it. The attempt is logged before the click, so nothing goes out twice."""
    row = {"name": name, "kind": kind, "text": text, **meta}
    def attempt():
        append("sent.jsonl", {**row, "ok": False})
        if on_click:
            on_click()
    await c.send(name.split()[0] if meta.get("urn") else name, text, attempt)
    append("sent.jsonl", {**row, "ok": True})
    log(f"sent {kind} -> {name}")


# ---------- 1. people who answered ----------
async def do_replies(c, rows):
    if left("replies") <= 0:
        return False
    sent = [r for r in lines("sent.jsonl") if r.get("text")]
    names, stop = {r["name"].lower() for r in sent}, stoplist()
    cs = jread("conversations.json", {})
    for r in rows:
        low = r["name"].lower()
        if low not in names or low in stop or ":" not in r["snip"] or r["snip"].lower().startswith("you:"):
            continue
        th = await c.open_row(r["name"])
        if not th:
            log(f"could not open the conversation with {r['name']}, next round")
        if not th or B.is_me(th["msgs"][-1]["who"]):
            continue
        starts = {x["text"].split("\n")[0].strip() for x in sent if x["name"].lower() == low}
        if not any(B.is_me(m["who"]) and any(s in m["body"] for s in starts) for m in th["msgs"]):
            continue  # a namesake: the bot never wrote in this conversation
        last = th["msgs"][-1]["body"]
        key = f"{r['name']}|{hashlib.md5(last.encode()).hexdigest()[:12]}" + ("" if live() else "|preview")
        if key in cs:
            continue
        d = B.reply(th["msgs"], r["name"])
        if not live():
            preview(d["action"], r["name"], d["text"], d["reason"])

        def close():
            cs[key] = {"at": now().isoformat()[:19], "name": r["name"], "action": d["action"], "reason": d["reason"]}
            jwrite("conversations.json", cs)
        if not live():
            close()
            return True
        if d["action"] == "reply":  # closed only at the click: a glitch before it gets two more tries, then you get the draft
            tries = jread("tries.json", {})
            tries[key] = tries.get(key, 0) + 1
            jwrite("tries.json", tries)
            if tries[key] > 3:
                d.update(action="escalate", reason="could not send it three times")
        log(f"conversation {r['name']}: {d['action']} ({d['reason'][:120]})")
        if d["action"] != "reply":
            close()
        if d["action"] == "reply":
            bump("replies")
            await deliver(c, r["name"], d["text"], "reply", {}, close)
            tell(f"LinkedIn: ответ {r['name']}\nОн(а): {last[:400]}\n\nБот: {d['text']}")
        elif d["action"] == "escalate":
            tell(f"LinkedIn: нужен ты, бот молчит\n{r['name']}: {last[:500]}\n\nПочему: {d['reason']}" + (f"\nЧерновик: {d['text']}" if d["text"] else ""))
        return True
    return False


# ---------- 2-3. materials ----------
async def send_first(c, it, mid):
    """Accept the request if there is one, then send the material. A failed send after an accept is retried up to 3 times."""
    name, first = it["name"], first_name(it["name"])
    text = MATS[mid]["text"].format(first=first)
    if not live():
        if ("first", name) in previewed():
            return False
        preview("first", name, text, mid)
        return True
    if it.get("id") and not it.get("accepted"):
        if not await c.accept(it):
            log(f"accept {name}: refused, skipped for today")
            return False
        log(f"accepted {name}")
        jwrite("retry.json", [x for x in jread("retry.json", []) if x["urn"] != it["urn"]] + [{**it, "accepted": True, "mid": mid, "tries": 0}])
        await nap(25, 60)
    th = await c.open_person(it["urn"], name.split()[0])
    if any(B.is_me(m["who"]) for m in th["msgs"]):
        append("already.jsonl", {"name": name, "public_id": it.get("public_id", ""), "urn": it["urn"]})
        log(f"{name}: there is already a message from us, skipped")
        return False
    bump("first")
    await deliver(c, name, text, "first", {"public_id": it.get("public_id", ""), "urn": it["urn"], "material": mid, "source": it.get("source", "")})
    return True


async def do_keyword_dm(c, rows):
    names = {r["name"].lower() for r in lines("sent.jsonl")}
    for r in rows:
        mid = material_for(r["snip"].split(":", 1)[-1]) if ":" in r["snip"] and not r["snip"].lower().startswith("you:") else ""
        if not mid or r["name"].lower() in names | stoplist() or ("first", r["name"]) in previewed():
            continue
        th = await c.open_row(r["name"])
        if not th or any(B.is_me(m["who"]) for m in th["msgs"]) or material_for(th["msgs"][-1]["body"]) != mid:
            continue
        text = MATS[mid]["text"].format(first=first_name(r["name"]))
        if not live():
            preview("first", r["name"], text, mid)
            return True
        bump("first")
        await deliver(c, r["name"], text, "first", {"material": mid, "source": "message"})
        return True
    return False


def commenters():
    """commenters.csv: profile_url,name,keyword,commented_at. Optional, filled by you or any comment export."""
    try:
        rows = list(csv.DictReader(open(os.path.join(HOME, "commenters.csv"), encoding="utf-8-sig")))
    except FileNotFoundError:
        return {}
    rows.sort(key=lambda r: r.get("commented_at") or "")
    return {slug(r["profile_url"]): r for r in rows if slug(r.get("profile_url")) and material_for(r.get("keyword"))}


def queue(invites, gate):
    """Everyone who asked for a material, newest first."""
    com, out, seen = commenters(), [], set()
    for i in invites:
        k = com.get(i["public_id"])
        g = gate.get(i["id"], {})
        mid = material_for(k["keyword"]) if k else material_for(i["note"]) or (material_for(g.get("word")) if g.get("kind") == "keyword" else "")
        seen.add(i["public_id"])
        if mid:
            at = max(f"{datetime.fromtimestamp(i['sent_ms'] / 1000, TZ):%Y-%m-%d}", (k or {}).get("commented_at") or "")
            out.append((at, {**i, "source": "comment" if k else "note"}, mid))
    for s, k in com.items():  # commented, no pending request: maybe already connected
        if s not in seen:
            out.append((k.get("commented_at") or "", {"public_id": s, "name": k["name"], "lookup": True, "source": "comment"}, material_for(k["keyword"])))
    return [(it, mid) for _, it, mid in sorted(out, key=lambda x: x[0], reverse=True)]


async def do_materials(c, invites, gate, done):
    for it in jread("retry.json", []):
        if live() and not off_limits(it, done) and it["tries"] < 3:
            jwrite("retry.json", [{**x, "tries": x["tries"] + (x["urn"] == it["urn"])} for x in jread("retry.json", [])])
            return await send_first(c, it, it["mid"])
    looked, refused = jread("lookups.json", {}), 0
    for it, mid in queue(invites, gate):
        if off_limits(it, done) or ("first", it["name"]) in previewed():
            continue
        if it.get("lookup"):
            if time.time() - looked.get(it["public_id"], 0) < 86400 or refused >= 3:
                continue
            refused += 1
            urn, connected = await c.relation(it["public_id"])
            await nap(3, 6)
            if not connected:
                looked[it["public_id"]] = time.time()
                jwrite("lookups.json", looked)
                continue  # looked up again tomorrow: they may connect by then
            it = {**it, "urn": urn}
        if await send_first(c, it, mid):
            return True
    return False


# ---------- 4. notes ----------
def sort_notes(invites):
    gate = jread("gate.json", {})
    com = commenters()
    todo = [i for i in invites if i["note"] and i["id"] not in gate and i["public_id"] not in com and not material_for(i["note"])][:40]
    if todo:
        gate.update(B.gate(todo, [w for m in MATS.values() for w in m["words"]]))
        jwrite("gate.json", gate)
        log(f"sorted {len(todo)} notes")
    return gate


async def do_leads(c, invites, gate, done):
    for i in invites:
        g = gate.get(i["id"], {})
        tag = "handled" if live() else "previewed"
        if g.get("kind") not in ("lead", "personal") or g.get(tag) or off_limits(i, done):
            continue
        d = B.reply([{"who": i["name"], "body": i["note"]}], i["name"]) if g["kind"] == "lead" else {"action": "escalate", "text": "", "reason": g["why"]}
        if d["action"] == "reply" and live() and left("replies") <= 0:
            continue
        g[tag] = d["action"]
        jwrite("gate.json", gate)
        if not live():
            preview(d["action"], i["name"], d["text"], d["reason"])
        elif d["action"] == "reply":
            if not await c.accept(i):
                continue
            await nap(25, 60)
            th = await c.open_person(i["urn"], i["name"].split()[0])
            if any(B.is_me(m["who"]) for m in th["msgs"]):
                continue
            bump("replies")
            await deliver(c, i["name"], d["text"], "note_reply", {"public_id": i["public_id"], "urn": i["urn"]})
            tell(f"LinkedIn: ответ на заявку {i['name']}\nЗаписка: {i['note'][:400]}\n\nБот: {d['text']}")
        elif d["action"] == "escalate":
            tell(f"LinkedIn: заявка, нужен ты\n{i['name']} ({i['about'][:80]}): {i['note'][:500]}\nПочему: {d['reason']}" + (f"\nЧерновик: {d['text']}" if d["text"] else ""))
        return True
    return False


# ---------- 5. follow-ups ----------
def due_followups():
    """Up to two follow-ups: 2 days after our last message, then 7 days after the first follow-up."""
    people, stop = {}, stoplist()
    for r in lines("sent.jsonl"):
        if r.get("ok"):
            p = people.setdefault(r["name"].lower(), {"name": r["name"], "step": 0})
            p.update({k: r[k] for k in ("urn", "public_id") if r.get(k)}, last=r["ts"], step=max(p["step"], r.get("step", 0)))
    closed = {v["name"].lower() for v in jread("conversations.json", {}).values() if v["action"] != "reply"}
    skip = {k for k, v in jread("followup_skip.json", {}).items() if v["until"] > time.time()}
    sending = live() and CFG["followups"]["mode"] == "live"
    shown = set() if sending else {r["name"] for r in lines("preview.jsonl") if r["what"] == "followup"}
    out = []
    for k, p in people.items():
        age = now().replace(tzinfo=None) - datetime.fromisoformat(p["last"])
        if p.get("urn") and p["step"] < 2 and age > timedelta(days=(2, 7)[p["step"]]) and k not in closed and k not in skip \
                and not {k, p.get("public_id", "-")} & stop and p["name"] not in shown:
            out.append((p["last"], p))
    return [p for _, p in sorted(out, key=lambda x: x[0], reverse=True)]


async def do_followup(c):
    f = CFG.get("followups", {})
    mode = f.get("mode", "off")
    if mode == "off" or now().weekday() > 4 or left("followups") <= 0:
        return False
    for p in due_followups()[:1]:
        first, step = first_name(p["name"]), p["step"] + 1
        arm = "AB"[int(hashlib.md5(f"{p['name']}{step}".encode()).hexdigest(), 16) % 2]

        def later(why, days):  # never let one person block the queue
            jwrite("followup_skip.json", {**jread("followup_skip.json", {}), p["name"].lower(): {"until": time.time() + days * 86400, "why": why}})
        th = await c.open_person(p["urn"], p["name"].split()[0], wait_history=True)
        if not th["msgs"] or not B.is_me(th["msgs"][-1]["who"]):
            later("history did not load" if not th["msgs"] else "they wrote last, the conversation step answers", 1)
            return False
        d = B.follow(th["msgs"], p["name"], first, step, f["angles"][arm])
        if not (live() and mode == "live"):
            preview("followup", p["name"], d["text"], f"{step}{arm} {d['action']}: {d['reason']}")
            return True
        if d["action"] != "send":
            later(d["reason"], 3650)
            return False
        bump("followups")
        await deliver(c, p["name"], d["text"], "followup", {"urn": p["urn"], "public_id": p.get("public_id", ""), "step": step, "arm": arm})
        tell(f"LinkedIn: напоминание {step}{arm} {p['name']}\n{d['text']}")
        return True
    return False


# ---------- 6. plain requests ----------
async def do_accepts(c, invites, gate, done):
    if not live() or not CFG.get("accept_plain_invites"):
        return
    com, ok = commenters(), {r["id"] for r in lines("accepted.jsonl")}
    for i in invites:
        if left("accepts") <= 0:
            return
        if i["note"] or i["public_id"] in com or i["id"] in ok or off_limits(i, done):
            continue
        good = await c.accept(i)
        append("accepted.jsonl", {"id": i["id"], "name": i["name"], "ok": good})
        bump("accepts")
        log(f"accept only {i['name']}: {good}")
        return


# ---------- pauses, rounds, loop ----------
def pause(reason):
    """Only real LinkedIn signals pause the bot, and every pause ends by itself."""
    mins = 180 if "429" in reason else 360 if "warning" in reason else 30
    jwrite("pause.json", {"until": time.time() + mins * 60, "reason": reason})
    log(f"PAUSE {mins} min: {reason}")
    tell(f"LinkedIn-бот на паузе {mins} мин: {reason}. Потом сам проверит и продолжит.")


def active():
    return CFG["active_hours"][0] <= f"{now():%H:%M}" <= CFG["active_hours"][1]


async def get_invites(c):
    old = jread("invites.json", {"at": 0, "rows": []})
    if time.time() - old["at"] > 2 * 3600:
        old = {"at": time.time(), "rows": await c.invites()}
        jwrite("invites.json", old)
        log(f"pending requests: {len(old['rows'])}")
    return old["rows"]


async def one_round():
    if jread("pause.json", {}).get("until", 0) > time.time():
        return "paused"
    if not active():
        return "night"
    if start_chrome(CFG["chrome_port"], CFG["chrome_profile"]):
        log("started Chrome")
    c = await Page.open(CFG["chrome_port"])
    try:
        s = day()
        deep = time.time() - s.get("deep_at", 0) > 3 * 3600  # answers sink below the first 20 rows: look deeper every 3 hours
        rows = await c.inbox(CFG["limits"].get("inbox_depth", 100) if deep else 0)
        await c.check()
        if deep:
            jwrite("day.json", {**s, "deep_at": time.time()})
        down = None
        try:
            if await do_replies(c, rows):
                return "acted"
        except ClaudeDown as e:
            down = e
        done, invites = done_keys(), await get_invites(c)
        gate = jread("gate.json", {})
        if not down:
            try:
                gate = sort_notes(invites)
            except ClaudeDown as e:
                down = e
        if left("first") > 0 and time.time() >= day().get("next_first", 0):
            if await do_keyword_dm(c, rows) or await do_materials(c, invites, gate, done):
                return "acted"
        if not down:
            try:
                if await do_leads(c, invites, gate, done) or await do_followup(c):
                    return "acted"
            except ClaudeDown as e:
                down = e
        await do_accepts(c, invites, gate, done)
        if down:
            log(f"Claude does not answer: {down}")
            s = day()
            if not s.get("claude_told"):
                jwrite("day.json", {**s, "claude_told": True})
                tell("LinkedIn-бот: Claude не отвечает, переписка ждёт. Проверь вход: claude auth login")
        return "idle"
    finally:
        await c.close()


async def doctor():
    """Every line must say OK before the first live run."""
    ok = True

    def line(good, text, must=True):
        nonlocal ok
        ok &= bool(good) or not must
        print(("OK    " if good else "FIX   " if must else "NOTE  ") + text)
    line("YOUR" not in json.dumps(CFG) + json.dumps(MATS) and "YOUR" not in B.facts, "config.json, materials.json and facts.md are filled in (no YOUR left)")
    for mid, m in MATS.items():
        line("{first}" in m["text"] and len(m["text"]) < 1500, f"material {mid}: words {m['words']}")
    try:
        line(claude('Return only this JSON: {"ok": true}').get("ok"), "Claude answers (without any tools)")
    except ClaudeDown as e:
        line(False, f"Claude: {e}")
    tg = os.getenv("TG_BOT_TOKEN") and os.getenv("TG_CHAT_ID")
    line(tg, "Telegram is set in .env" if tg else "no Telegram in .env: without it you only learn about problems from data/bot.log", False)
    start_chrome(CFG["chrome_port"], CFG["chrome_profile"])
    try:
        c = await Page.open(CFG["chrome_port"])
        rows = await c.inbox()
    except Exception as e:
        line(False, f"Chrome does not respond ({type(e).__name__}). Look at its window: macOS may be asking for the keychain password")
        return False
    try:
        try:
            await c.check()
            line(True, "LinkedIn is logged in, no warnings")
        except Pause as e:
            return line(False, str(e) + ": log in inside the bot's Chrome window") or ok
        line((await c.js("document.documentElement.lang") or "").startswith("en"), "LinkedIn interface is in English (Settings > Language)")
        line(rows, f"conversations visible: {len(rows)}")
        mine = next((r["name"] for r in rows if r["snip"].lower().startswith("you:")), None)
        th = await c.open_row(mine) if mine else None
        seen = th["msgs"][-1]["who"] if th else ""
        line(th and B.is_me(seen), f'"me" in config.json is your name on LinkedIn: {seen}' if th else 'could not compare "me" with your name on LinkedIn, check it yourself', bool(th))
        line(True, f"pending connection requests: {len(await c.invites(cap=100))} on the first page")
    finally:
        await c.close()
    print("\nReady." if ok else "\nFix the lines above and run the check again.")
    return ok


def main():
    os.makedirs(DATA, exist_ok=True)
    os.chmod(DATA, 0o700)
    load()
    if "--check" in sys.argv:
        sys.exit(0 if asyncio.run(doctor()) else 1)
    log(f"start, mode {CFG['mode']}")
    errors, was = 0, ""
    while True:
        try:
            load()
            res = asyncio.run(one_round())
            errors = 0
        except Pause as e:
            pause(str(e))
            res = "paused"
        except NotSent as e:  # never sent again by itself: better one lost message than a double one
            res = "error"
            last = (lines("sent.jsonl") or [{}])[-1].get("name", "?")
            log(f"{last}: {e}")
            tell(f"LinkedIn: проверь переписку с {last}, сообщение могло не уйти: {e}. Бот работает дальше.")
        except Exception as e:  # a glitch is an error of one round, the next round goes on
            errors += 1
            res = "error"
            log(f"error: {e!r}\n{traceback.format_exc()[-700:]}")
            if errors == 5:
                tell(f"LinkedIn-бот: 5 ошибок подряд, продолжаю пробовать. Последняя: {e!r}"[:500])
        if res != was or res == "acted":
            log(res)
        was = res
        if "--once" in sys.argv:
            return
        time.sleep(random.uniform(60, 180) if res == "acted" else 300)


if __name__ == "__main__":
    main()
