"""Results by people, not by messages.   python stats.py"""
import collections, json, os

D = os.path.join(os.path.expanduser(os.getenv("LI_HOME", "~/linkedin-autoreply")), "data")


def lines(n):
    try:
        return [json.loads(l) for l in open(os.path.join(D, n))]
    except FileNotFoundError:
        return []


try:
    conv = json.load(open(os.path.join(D, "conversations.json")))
except FileNotFoundError:
    conv = {}
sent = [r for r in lines("sent.jsonl") if r["ok"]]
conv = {k: v for k, v in conv.items() if not k.endswith("|preview")}
answered = {}
for v in sorted(conv.values(), key=lambda v: v["at"]):
    answered.setdefault(v["name"].lower(), v["at"])
days = collections.defaultdict(collections.Counter)
first = {}
for r in sent:
    if r["kind"] in ("first", "note_reply"):
        first.setdefault(r["name"].lower(), r)
    days[r["ts"][:10]][r["kind"]] += 1
for at in answered.values():
    days[at[:10]]["answered"] += 1
print("| Day | First messages | Answered for the first time | Bot replies | Follow-ups |\n|---|---|---|---|---|")
for d in sorted(days):
    c = days[d]
    print(f"| {d} | {c['first'] + c['note_reply']} | {c['answered']} | {c['reply']} | {c['followup']} |")
n, a = len(first), len(set(first) & set(answered))
print(f"\nPeople written to: {n}. Answered: {a} ({a / n * 100 if n else 0:.0f} %). Handed to you: "
      f"{len({v['name'] for v in conv.values() if v['action'] == 'escalate'})}.")
arms = collections.defaultdict(lambda: [0, 0])
for r in sent:
    if r["kind"] == "followup":
        x = arms[f"{r['step']}{r['arm']}"]
        x[0] += 1
        x[1] += any(v["name"].lower() == r["name"].lower() and v["at"] > r["ts"] for v in conv.values())
for k in sorted(arms):
    print(f"Follow-up {k}: sent {arms[k][0]}, answered later {arms[k][1]}")
