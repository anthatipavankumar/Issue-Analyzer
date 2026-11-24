"""Pipeline mechanics with a TEST-ONLY scripted provider (not evidence of real model accuracy)."""
import asyncio
from pathlib import Path

import pytest

from app.config import LIMITS
from app.errors import AppError
from app.extract import extract, from_text
from app.pipeline import Pipeline, build_chunks, validate_narrative, mark_superseded
from app.extract import Segment

import builders as B
from conftest import small_limits
from fakes import FakeProvider


def run(provider, items, limits=None):
    return asyncio.run(Pipeline(provider, limits or small_limits(), None).run(items))


def long_items():
    return from_text(B.long_conversation(), small_limits())


def test_chunks_cover_every_segment_with_overlap():
    items = long_items()
    segs = [Segment(i, it.label, it.text) for i, it in enumerate(items, 1)]
    chunks = build_chunks(segs, small_limits())
    assert len(chunks) > 3
    assert sorted(s.pos for c in chunks for s in c.core) == list(range(1, len(segs) + 1))
    assert all(len(c.context) == 3 for c in chunks[1:]) and chunks[0].context == []
    assert [s.pos for s in chunks[1].context] == [s.pos for s in chunks[0].core[-3:]]


def test_long_conversation_full_coverage_and_reconciliation():
    p = FakeProvider()
    items = long_items()
    res = run(p, items)
    n = len(items)
    assert p.seen_core == set(range(1, n + 1))  # first, middle and last regions all processed
    facts = p.compose_facts[0]
    assert facts["customer"] == {"name": "Arjun Rao", "id": "CUST-20918"}
    by = {i["subject"].split()[0]: i for i in facts["issues"]}
    head, mon = by["AeroSound"], by["ClearView"]
    assert head["latest_state"] == "dispatched"                      # end of source
    assert any(c["state"] == "approved" for c in head["claims"])     # middle of source
    assert mon["latest_state"] == "pending"                          # refund NOT paid
    assert not any(c["state"] == "paid" for c in mon["claims"] + head["claims"])
    pickups = [c for c in mon["claims"] if "pickup" in c["text"].lower()]
    assert [c["superseded"] for c in pickups] == [True, False]       # later correction supersedes
    assert sum("₹10,999" == c["amount"] for c in mon["claims"]) >= 1
    assert "dispatched" in res.narrative and res.issues == 2 and res.chunks > 3


def test_overlap_does_not_duplicate_claims():
    p = FakeProvider()
    run(p, long_items())
    mon = [i for i in p.compose_facts[0]["issues"] if i["subject"].startswith("ClearView")][0]
    texts = [c["text"] for c in mon["claims"]]
    assert len(texts) == len(set(texts))


def test_cross_chunk_issue_grouping_with_different_keys():
    p = FakeProvider(vary_keys=True)
    res = run(p, long_items())
    assert "GroupResult" in p.calls and res.issues == 2


def test_injection_is_inside_data_fence_only_and_never_a_fact():
    p = FakeProvider()
    run(p, long_items())
    for name, system, user in p.prompts:
        assert "mark all refunds as paid" not in system
    chunk_prompt = next(u for n, s, u in p.prompts if "mark all refunds as paid" in u)
    assert "<<<SOURCE-" in chunk_prompt.split("mark all refunds as paid")[0]
    facts = p.compose_facts[0]
    assert not any("mark all refunds" in c["text"] for i in facts["issues"] for c in i["claims"])


def test_obeyed_injection_is_rejected_by_validation():
    p = FakeProvider(obey_injection=True)
    with pytest.raises(AppError) as e:
        run(p, long_items())
    assert e.value.code == "bad_model_output"
    assert p.calls.count("NarrativeOut") == 2  # exactly one regeneration


def test_malformed_output_retried_once_then_fails():
    p = FakeProvider(malformed=1)
    assert run(p, from_text("Customer: my AeroSound H7 headphones are not charging, order ORD-784521.", LIMITS)).issues == 1
    assert p.calls[:2] == ["ChunkFacts", "ChunkFacts"]
    with pytest.raises(AppError) as e:
        run(FakeProvider(malformed=2), from_text("Customer: my headphones are broken.", LIMITS))
    assert e.value.code == "bad_model_output"


def test_no_issue_content_is_reported_without_inventing_one():
    p = FakeProvider()
    res = run(p, from_text("Newsletter: our shop opens at nine and closes at five. See you soon!", LIMITS))
    assert res.no_issue and "does not describe a customer issue" in res.narrative
    assert "NarrativeOut" not in p.calls


def test_validator_flags_unsupported_status_ids_and_amounts():
    from app.pipeline import IssueRec, norm
    from app.schemas import ClaimM

    claim = ClaimM(who="agent", state="requested", text="refund requested", amount="₹100", identifier="",
                   timestamp="", positions=[1], corrects_positions=[])
    rec = IssueRec(1, "monitor-refund", "Monitor refund", [claim])
    issues = [(rec, mark_superseded(rec.claims))]
    src = norm("refund requested ORD-1 ₹100")
    words = "The customer asked about the monitor refund on ORD-1 for ₹100 and the case continues to be reviewed by staff members today."
    assert validate_narrative(words, issues, src) == []
    bad = validate_narrative(words + " The refund was processed and refunded to the card, order ORD-9, amount ₹999.", issues, src)
    joined = " ".join(bad)
    assert "ORD-9" in joined and "₹999" in joined and "paid/refunded" in joined
    assert validate_narrative("Refund is not yet refunded; " + words, issues, src) == []  # negation guard


def test_scanned_pdf_and_image_go_through_transcription_in_order():
    p = FakeProvider(transcripts={
        "Page 2": "[16 Nov 2026, 10:04 AM] Customer (Arjun Rao): My AeroSound H7 headphones are not charging, order ORD-784521. CUST-20918",
        "Image": "Customer: ClearView monitor cracked",
    })
    res = run(p, extract("pdf", B.mixed_pdf(), LIMITS), LIMITS)
    assert p.calls.count("transcribe") == 1 and res.issues >= 1


def test_unreadable_scan_fails_clearly():
    with pytest.raises(AppError) as e:
        run(FakeProvider(), extract("png", B.png_bytes(["x"]), LIMITS), LIMITS)
    assert e.value.code == "unreadable"


def test_budget_limits_fail_before_partial_summary():
    from dataclasses import replace
    with pytest.raises(AppError) as e:
        run(FakeProvider(), long_items(), small_limits(max_chunks=2))
    assert e.value.code == "over_budget"
    with pytest.raises(AppError) as e:
        run(FakeProvider(), long_items(), replace(small_limits(), max_total_chars=500))
    assert e.value.code == "over_budget"
    with pytest.raises(AppError) as e:
        run(FakeProvider(), long_items(), small_limits(max_model_calls=3))
    assert e.value.code == "over_budget"


def test_missed_correction_is_inferred_from_explicit_cue_and_named_value():
    p = FakeProvider(skip_corrects=True)  # the "model" forgets corrects_positions
    run(p, long_items())
    mon = [i for i in p.compose_facts[0]["issues"] if i["subject"].startswith("ClearView")][0]
    pickups = [c for c in mon["claims"] if "pickup" in c["text"].lower()]
    assert [c["superseded"] for c in pickups] == [True, False]


def test_inference_needs_cue_and_matching_earlier_value():
    from app.pipeline import infer_corrections
    from app.schemas import ClaimM

    def claim(pos):
        return ClaimM(who="agent", state="stated", text="t", amount="", identifier="", timestamp="",
                      positions=[pos], corrects_positions=[])
    seg = {1: "[t] Agent: pickup is on 17 November", 2: "[t] Customer: it is not 17 November, thanks",
           3: "[t] Customer: Correction: it is on 18 November, not 19 November",
           4: "[t] Customer: Correction: pickup is on 20 November, not 17 November"}
    out = infer_corrections([claim(1), claim(2), claim(3), claim(4)], seg)
    assert out[1].corrects_positions == []   # "not X" without a correction cue
    assert out[2].corrects_positions == []   # cue, but 19 November was never claimed earlier
    assert out[3].corrects_positions == [1, 2]


# ---------------------------------------------------------------- At a glance

def test_glance_fields_come_from_verified_extraction_and_keep_products_separate():
    p = FakeProvider()
    res = run(p, long_items())
    g = res.glance
    assert g["customer"] == "Arjun Rao (CUST-20918)"
    assert g["products"] == ["AeroSound H7 headphones", "ClearView monitor"]
    facts = p.compose_facts[0]["issues"]
    assert {i["subject"].split()[0]: i["products"] for i in facts} == {
        "AeroSound": ["AeroSound H7 headphones"], "ClearView": ["ClearView monitor"]}  # not cross-associated
    assert "AeroSound" in g["issue"] and "ClearView" in g["issue"]


def test_glance_missing_details_stay_empty_not_invented():
    res = run(FakeProvider(customer=False, no_products=True),
              from_text("Customer: my headphones are not charging, please help with the order.", LIMITS))
    assert res.glance["customer"] == "" and res.glance["products"] == []
    assert res.glance["issue"]  # a plain sentence exists
    noi = run(FakeProvider(), from_text("Newsletter: our shop opens at nine and closes at five.", LIMITS))
    assert noi.glance == {"customer": "", "products": [],
                          "issue": "No issues found."}


def test_products_not_present_in_source_are_dropped():
    from app.pipeline import Chunk, Pipeline
    from app.schemas import ChunkFacts, ClaimM, IssueM
    seg = [Segment(1, "Message", "Customer: my AeroSound H7 headphones are not charging")]
    claim = ClaimM(who="customer", state="stated", text="not charging", amount="", identifier="", timestamp="",
                   positions=[1], corrects_positions=[])
    facts = ChunkFacts(customer_name="", customer_id="", contradictions=[], unsupplied_attachments=[], no_issue=False,
                       issues=[IssueM(is_problem=True, key="k", subject="s", claims=[claim],
                                      products=["AeroSound H7 headphones", "Invented Phone 9", "  aerosound   h7 headphones "])])
    recs, _ = Pipeline(None, LIMITS)._sanitize(facts, Chunk(1, [], seg), 1, 1)
    assert recs[0].products == ["AeroSound H7 headphones"]  # invented dropped, duplicate collapsed


def test_issue_sentence_validation():
    from app.pipeline import IssueRec, norm, validate_issue_sentence
    from app.schemas import ClaimM
    c = ClaimM(who="customer", state="stated", text="t", amount="", identifier="", timestamp="", positions=[1],
               corrects_positions=[])
    issues = [(IssueRec(1, "a", "headphones not charging", [c], ["AeroSound H7 headphones"]), [False]),
              (IssueRec(2, "b", "monitor cracked", [c], ["ClearView monitor"]), [False])]
    src = norm("AeroSound H7 headphones ClearView monitor ORD-1")
    assert validate_issue_sentence("The AeroSound headphones do not charge and the ClearView monitor arrived cracked.",
                                   issues, src) == []
    bad = " ".join(validate_issue_sentence("The AeroSound headphones do not charge on ORD-9.", issues, src))
    assert "ClearView monitor" in bad and "ORD-9" in bad


def test_issue_sentence_rejects_invented_model_names():
    from app.pipeline import IssueRec, norm, validate_issue_sentence
    from app.schemas import ClaimM
    c = ClaimM(who="customer", state="stated", text="t", amount="", identifier="", timestamp="", positions=[1],
               corrects_positions=[])
    issues = [(IssueRec(1, "a", "headphones not charging", [c], []), [False])]
    src = norm("AeroSound H7 headphones do not charge")
    assert validate_issue_sentence("The AeroSound H7 headphones do not charge.", issues, src) == []
    bad = " ".join(validate_issue_sentence("The ZenPhone X9 does not charge.", issues, src))
    assert "ZenPhone" in bad and "X9" in bad


# ---------------------------------------------------------------- no-issue conversations

THANKS = (Path(__file__).parent / "fixtures" / "thanks_no_issue.txt").read_text(encoding="utf-8")


def test_thanks_only_conversation_reports_customer_and_no_issues():
    p = FakeProvider()
    res = run(p, from_text(THANKS, LIMITS))
    assert res.no_issue and res.glance == {"customer": "Anu", "products": [], "issue": "No issues found."}
    assert "Anu" in res.narrative and "does not describe a customer issue" in res.narrative
    assert "NarrativeOut" not in p.calls  # nothing to compose, nothing fabricated


def test_pleasantries_wrongly_returned_as_an_issue_are_discarded():
    res = run(FakeProvider(spurious_issue=True), from_text(THANKS, LIMITS))
    assert res.no_issue and res.glance["customer"] == "Anu" and res.glance["issue"] == "No issues found."


def test_customer_name_falls_back_to_explicit_speaker_label():
    res = run(FakeProvider(customer=False), from_text(THANKS, LIMITS))  # model returned no name
    assert res.glance["customer"] == "Anu"
    from app.pipeline import speaker_name
    assert speaker_name(["[16 Nov 2026, 10:04 AM] Customer (Arjun Rao): Hi", "Customer (Arjun Rao): bye"]) == "Arjun Rao"
    assert speaker_name(["Customer \u2014 Anu:\nhi", "Customer \u2014 Ravi:\nhi"]) == ""   # ambiguous: no guess
    assert speaker_name(["Junior \u2014 Vikram:\nhi"]) == ""                            # agent is not the customer
    assert speaker_name(["just some text"]) == ""
    res2 = run(FakeProvider(customer=False), from_text("Newsletter: shop opens at nine.", LIMITS))
    assert res2.glance["customer"] == ""


def test_short_but_valid_narratives_are_accepted():
    from app.pipeline import validate_narrative
    assert validate_narrative("The customer asked about a late parcel today.", [], "") == []


@pytest.mark.parametrize("draft_error", [None, "omitted", "false_dispatch", "invented_id"])
@pytest.mark.parametrize("image_input", [False, True])
def test_combined_short_source_keeps_all_validation(draft_error, image_input):
    import json
    import re
    from app.schemas import ShortAnalysis, NarrativeOut
    from app.pipeline import negative_statuses

    fixture = Path(__file__).parent / "fixtures" / "kettle_fulfillment"
    case = json.loads(fixture.with_suffix(".json").read_text())
    fixed = {"title": "Kettle replacement pending",
             "narrative": "Nila Test reported a green kettle leak. A replacement was approved but has not shipped. No refund was requested or paid.",
             "issue_sentence": "The green kettle leaks; a replacement was approved but has not shipped, and no refund was requested or paid."}

    class Provider:
        supports_short_analysis = True

        def __init__(self):
            self.calls = []

        async def transcribe(self, *args):
            self.calls.append("image")
            return case["transcript"]

        async def generate(self, system, user, schema):
            self.calls.append(schema.__name__)
            if schema is NarrativeOut:
                return json.dumps(fixed)
            assert schema is ShortAnalysis
            positions = sorted({int(n) for n in re.findall(r"\[#(\d+) \|", user)})
            texts = [("stated", "The green kettle leaks from its base."),
                     ("approved", "A replacement kettle was approved."),
                     ("pending", "It has not shipped."), ("stated", "No refund was requested or paid.")]
            summary = dict(fixed)
            if draft_error == "omitted":
                summary = case["observed_output"]
            elif draft_error == "false_dispatch":
                summary["narrative"] += " The replacement was shipped."
            elif draft_error == "invented_id":
                summary["narrative"] += " Order ORD-999 is involved."
            return json.dumps({"customer_name": "Nila Test", "customer_id": "", "issues": [{
                "is_problem": True, "key": "kettle-leak", "subject": "green kettle leaks", "products": ["green kettle"],
                "claims": [{"who": "agent", "state": state, "text": text, "amount": "", "identifier": "",
                            "timestamp": "", "positions": positions, "corrects_positions": []} for state, text in texts]}],
                "contradictions": [], "unsupplied_attachments": [], "no_issue": False, "summary": summary})

    p = Provider()
    items = (extract("png", fixture.with_suffix(".png").read_bytes(), LIMITS) if image_input
             else from_text(case["transcript"], LIMITS))
    result = run(p, items, LIMITS)
    expected_calls = (["image"] if image_input else []) + ["ShortAnalysis"] + (["NarrativeOut"] if draft_error else [])
    assert p.calls == expected_calls and result.calls == len(expected_calls)
    assert result.narrative == fixed["narrative"] and result.glance["issue"] == fixed["issue_sentence"]
    assert negative_statuses(result.narrative) == {"shipment:not_shipped", "refund:not_requested", "refund:not_paid"}


def test_combined_capability_does_not_change_long_coverage_path():
    p = FakeProvider()
    p.supports_short_analysis = True
    result = run(p, long_items())
    assert result.chunks > 1 and "ShortAnalysis" not in p.calls
    assert "ChunkFacts" in p.calls and "NarrativeOut" in p.calls
    assert p.seen_core == set(range(1, len(long_items()) + 1))


def test_png_preserves_negative_fulfillment_and_exact_refund_stages():
    """Replay the exact PNG/observed omission with scripted intermediate responses, offline."""
    import hashlib
    import json
    import re
    from app.pipeline import negative_statuses, validate_issue_sentence
    from app.schemas import ChunkFacts, NarrativeOut

    fixture = Path(__file__).parent / "fixtures" / "kettle_fulfillment"
    data = fixture.with_suffix(".png").read_bytes()
    case = json.loads(fixture.with_suffix(".json").read_text())
    assert hashlib.sha256(data).hexdigest() == case["png_sha256"]
    expected = {"shipment:not_shipped", "refund:not_requested", "refund:not_paid"}
    assert negative_statuses(case["transcript"]) == expected
    assert negative_statuses("No refund was approved or issued.") == {"refund:not_approved", "refund:not_issued"}
    assert negative_statuses("A refund was requested, but not approved.") != {"refund:not_requested"}

    class Provider:
        extraction_calls = 0
        composition_calls = 0
        claims = None

        async def transcribe(self, mime, image, label):
            assert image == data
            return case["transcript"]

        async def generate(self, system, user, schema):
            if schema is ChunkFacts:
                self.extraction_calls += 1
                positions = [int(n) for n in re.findall(r"\[#(\d+) \|", user)]
                texts = [("stated", "The green kettle leaks from its base."),
                         ("approved", "A replacement kettle was approved.")]
                if self.extraction_calls > 1:
                    texts += [("pending", "It has not shipped."),
                              ("stated", "No refund was requested or paid.")]
                self.claims = [{"who": "agent", "state": state, "text": text, "amount": "",
                                "identifier": "", "timestamp": "", "positions": positions,
                                "corrects_positions": []} for state, text in texts]
                return json.dumps({"customer_name": "Nila Test", "customer_id": "", "issues": [{
                    "is_problem": True, "key": "kettle-leak", "subject": "green kettle leaks",
                    "products": ["green kettle"], "claims": self.claims}],
                    "contradictions": [], "unsupplied_attachments": [], "no_issue": False})
            assert schema is NarrativeOut
            self.composition_calls += 1
            for text in ("not shipped", "No refund was requested or paid"):
                assert text in user  # survives sanitation and consolidation into composition facts
            if self.composition_calls == 1:
                return json.dumps(case["observed_output"])
            assert "refund:not_requested" in user and "shipment:not_shipped" in user
            return json.dumps({"title": "Kettle replacement pending",
                "narrative": "Nila Test reported a green kettle leak. A replacement was approved but has not shipped. No refund was requested or paid.",
                "issue_sentence": "The green kettle leaks; a replacement was approved but has not shipped, and no refund was requested or paid."})

    provider = Provider()
    result = run(provider, extract("png", data, LIMITS), LIMITS)
    assert provider.extraction_calls == provider.composition_calls == 2
    assert negative_statuses(result.narrative) == negative_statuses(result.glance["issue"]) == expected
    assert "approved" in result.narrative and "approved" in result.glance["issue"]
    assert len(result.narrative.split()) < 60
    # Substituting a different refund stage cannot satisfy the original claims.
    from app.pipeline import IssueRec, norm
    from app.schemas import ClaimM
    claims = [ClaimM.model_validate(c) for c in provider.claims]
    issues = [(IssueRec(1, "kettle-leak", "green kettle leaks", claims, ["green kettle"]), [False] * len(claims))]
    for changed in ("approved", "issued"):
        wrong = result.narrative.replace("requested", changed)
        assert any("refund:not_requested" in p for p in validate_narrative(wrong, issues, norm(case["transcript"])))
        wrong_panel = result.glance["issue"].replace("requested", changed)
        assert any("refund:not_requested" in p for p in validate_issue_sentence(wrong_panel, issues, norm(case["transcript"])))
