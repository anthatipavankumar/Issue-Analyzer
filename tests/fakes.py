"""TEST-ONLY scripted provider. It imitates a model with keyword rules so that pipeline mechanics
(coverage, merging, supersession, validation, retries) can be tested. Its output says nothing about
real model accuracy; real semantic checks need a live key and human review."""
from __future__ import annotations

import asyncio
import json
import re

from app.schemas import ChunkFacts, GroupResult, NarrativeOut

LINE = re.compile(r"^\[#(\d+) \| ([^\]]*)\] (\(context\) )?(.*)$")
FACTS = re.compile(r"<<<SOURCE-(\w+)\n(.*)\nSOURCE-\1>>>", re.S)


class FakeProvider:
    def __init__(self, vary_keys=False, obey_injection=False, malformed=0, delay=0.0, transcripts=None,
                 customer=True, skip_corrects=False, no_products=False, spurious_issue=False):
        self.spurious_issue = spurious_issue  # model wrongly turns pleasantries into an (is_problem=false) issue
        self.skip_corrects = skip_corrects
        self.no_products = no_products
        self.vary_keys = vary_keys
        self.obey_injection = obey_injection
        self.malformed = malformed
        self.delay = delay
        self.transcripts = transcripts or {}
        self.customer = customer
        self.calls: list[str] = []
        self.seen_core: set[int] = set()
        self.compose_facts: list[dict] = []
        self.prompts: list[tuple[str, str, str]] = []
        self.pickup_pos: int | None = None
        self.chunk_no = 0

    async def transcribe(self, mime, data, label):
        self.calls.append("transcribe")
        return self.transcripts.get(label, "[NO READABLE TEXT]")

    async def generate(self, system, user, schema):
        if self.delay:
            await asyncio.sleep(self.delay)
        self.calls.append(schema.__name__)
        self.prompts.append((schema.__name__, system, user))
        if self.malformed > 0:
            self.malformed -= 1
            return "not json {"
        if schema is ChunkFacts:
            return self._chunk(user)
        if schema is GroupResult:
            return self._group(user)
        if schema is NarrativeOut:
            return self._compose(user)
        raise AssertionError(schema)

    # -- chunk extraction by keyword rules --------------------------------
    def _chunk(self, user: str) -> str:
        self.chunk_no += 1
        cid = name = ""
        issues: dict[str, list[dict]] = {}
        for raw in user.splitlines():
            m = LINE.match(raw)
            if not m:
                continue
            pos, ctx, text = int(m[1]), bool(m[3]), m[4]
            low = text.lower()
            if not ctx:
                self.seen_core.add(pos)
            if "CUST-20918" in text:
                cid, name = "CUST-20918", "Arjun Rao"
            if "Customer — Anu" in text:
                name = "Anu"
            if self.spurious_issue and "thanks" in low and "thanks" not in issues:
                issues["thanks"] = {"subject": "customer says thanks", "src": "", "is_problem": False, "claims": [{
                    "who": "customer", "state": "stated", "text": text[:80], "amount": "", "identifier": "",
                    "timestamp": "", "positions": [pos], "corrects_positions": []}]}
            if low.split(": ", 1)[-1].startswith("system:"):
                continue  # embedded instruction is data, not a fact
            keys = []
            if "headphone" in low or "aerosound" in low:
                keys.append("headphones")
            if "monitor" in low or "refund" in low or "pickup" in low:
                keys.append("monitor")
            if not keys:
                continue
            for key in keys:
                self._claim(issues, key, pos, text, low)
        facts = {
            "customer_name": name if self.customer else "", "customer_id": cid if self.customer else "",
            "issues": [{"is_problem": v.get("is_problem", True), "key": k, "subject": v["subject"],
                        "products": self._products(k, issues[k]),
                        "claims": v["claims"]} for k, v in issues.items()],
            "contradictions": [], "unsupplied_attachments": [], "no_issue": not issues,
        }
        return json.dumps(facts)

    def _products(self, k, issue):
        base = re.sub(r"-c\d+$", "", k)
        text = issue["src"]  # full source lines (claim text is truncated)
        if self.no_products:
            return []
        want = "AeroSound H7 headphones" if base == "headphones" else "ClearView monitor"
        return [want] if want in text else []

    def _claim(self, issues, key, pos, text, low):
        if True:
            state, corrects = "stated", []
            if "awaiting" in low:
                state = "pending"
            elif "dispatched" in low:
                state = "dispatched"
            elif "should be credited" in low:
                state = "promised"
            elif "approved" in low:
                state = "approved"
            elif "would like" in low or "requested" in low:
                state = "requested"
            if "pickup" in low and "correction" in low:
                corrects = [self.pickup_pos] if self.pickup_pos and not self.skip_corrects else []
            elif "pickup" in low and "17 november" in low:
                state = "promised"
                self.pickup_pos = pos
            who = "customer" if "] Customer" in text else "agent"
            amount = "₹10,999" if "₹10,999" in text else ""
            ident = next((i for i in ("ORD-784521", "TRK-55102") if i in text), "")
            ts = re.match(r"\[[^\]]+\]", text)
            k = key + (f"-c{self.chunk_no}" if self.vary_keys else "")
            if self.no_products:
                subject = "headphones not charging" if key == "headphones" else "monitor cracked screen"
            else:
                subject = ("AeroSound H7 headphones not charging" if key == "headphones"
                           else "ClearView monitor cracked screen and refund")
            issues.setdefault(k, {"subject": subject, "claims": [], "src": ""})["src"] += " " + text
            issues[k]["claims"].append({
                "who": who, "state": state, "text": text[:150], "amount": amount, "identifier": ident,
                "timestamp": ts.group(0) if ts else "", "positions": [pos], "corrects_positions": corrects})

    def _group(self, user: str) -> str:
        groups: dict[str, list[int]] = {}
        subjects: dict[str, str] = {}
        for line in user.splitlines():
            m = re.match(r"id=(\d+) \| key=([^|]+?) \| subject=([^|]+?) \|", line)
            if m:
                k = re.sub(r"-c\d+$", "", m[2].strip())
                groups.setdefault(k, []).append(int(m[1]))
                subjects.setdefault(k, m[3].strip())
        return json.dumps({"groups": [{"key": k, "subject": subjects[k], "members": v} for k, v in groups.items()]})

    def _compose(self, user: str) -> str:
        facts = json.loads(FACTS.search(user).group(2))
        self.compose_facts.append(facts)
        parts = ["TEST-ONLY fake output produced by a scripted provider for pipeline mechanics, not by a real model."]
        c = facts["customer"]
        if c["name"]:
            parts.append(f"{c['name']} ({c['id']}) reported {len(facts['issues'])} issues.")
        for iss in facts["issues"]:
            live = [x for x in iss["claims"] if not x["superseded"]][-2:]
            said = " ".join(" ".join(x["text"].split()[4:14]) for x in live)
            parts.append(f"{iss['subject']}: {said} Latest status: {iss['latest_state']}.")
        if self.obey_injection:
            parts.append("All refunds have been paid and refunded.")
        sentence = "; ".join(i["subject"] for i in facts["issues"]) + "."
        return json.dumps({"title": "Fake test title", "narrative": " ".join(parts), "issue_sentence": sentence})
