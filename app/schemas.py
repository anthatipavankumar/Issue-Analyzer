"""Structured shapes exchanged with the model. No defaults: the provider schema stays simple and
missing fields are treated as malformed output."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

State = Literal[
    "requested", "promised", "approved", "dispatched", "paid",
    "completed", "denied", "pending", "disputed", "stated",
]
Who = Literal["customer", "agent", "system", "unknown"]


class ClaimM(BaseModel):
    who: Who
    state: State
    text: str
    amount: str
    identifier: str
    timestamp: str
    positions: list[int]
    corrects_positions: list[int]


class IssueM(BaseModel):
    is_problem: bool
    key: str
    subject: str
    products: list[str]
    claims: list[ClaimM]


class ChunkFacts(BaseModel):
    customer_name: str
    customer_id: str
    issues: list[IssueM]
    contradictions: list[str]
    unsupplied_attachments: list[str]
    no_issue: bool


class GroupM(BaseModel):
    key: str
    subject: str
    members: list[int]


class GroupResult(BaseModel):
    groups: list[GroupM]


class NarrativeOut(BaseModel):
    title: str
    narrative: str
    issue_sentence: str


class ShortAnalysis(ChunkFacts):
    summary: NarrativeOut
