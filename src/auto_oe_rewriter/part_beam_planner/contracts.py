"""Typed contracts for length-normalized beam search rewrite planning (TRAP-49)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BeamPlannerConfig:
    """Beam search width, depth, length penalty, and repetition-blocking parameters."""

    beam_width: int = 4
    max_steps: int = 4
    length_penalty_alpha: float = 0.72
    no_repeat_ngram_size: int = 2
    max_candidates: int = 6

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "BeamPlannerConfig":
        sec = policy.get("beam_planner") or {}
        return cls(
            beam_width=max(1, int(sec.get("beam_width", 4))),
            max_steps=max(1, int(sec.get("max_steps", 4))),
            length_penalty_alpha=float(sec.get("length_penalty_alpha", 0.72)),
            no_repeat_ngram_size=max(1, int(sec.get("no_repeat_ngram_size", 2))),
            max_candidates=max(1, int(sec.get("max_candidates", 6))),
        )


@dataclass(frozen=True)
class ExpansionOption:
    """Single candidate token expansion at one decoding step."""

    token: str
    slot: str
    log_prob: float
    group_key: str
    is_oe: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "slot": self.slot,
            "log_prob": round(self.log_prob, 6),
            "group_key": self.group_key,
            "is_oe": self.is_oe,
        }


@dataclass(frozen=True)
class BeamCandidate:
    """Completed rewrite hypothesis scored with length normalization."""

    rank: int
    tokens: tuple[str, ...]
    rewrite_text: str
    oe_codes: tuple[str, ...]
    raw_log_prob: float
    length_penalty: float
    normalized_score: float
    token_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "tokens": list(self.tokens),
            "rewrite_text": self.rewrite_text,
            "oe_codes": list(self.oe_codes),
            "raw_log_prob": round(self.raw_log_prob, 6),
            "length_penalty": round(self.length_penalty, 6),
            "normalized_score": round(self.normalized_score, 6),
            "token_count": self.token_count,
        }


@dataclass(frozen=True)
class BeamPlanResult:
    """Ranked rewrite beam output plus repetition-blocking audit metrics."""

    epoch_id: str
    epoch_fingerprint: str
    abstained: bool
    abstain_reason: str | None
    candidates: tuple[BeamCandidate, ...]
    blocked_repetitions: int
    pruned_hypotheses: int
    length_penalty_alpha: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "epoch_fingerprint": self.epoch_fingerprint,
            "abstained": self.abstained,
            "abstain_reason": self.abstain_reason,
            "candidates": [cand.to_dict() for cand in self.candidates],
            "blocked_repetitions": self.blocked_repetitions,
            "pruned_hypotheses": self.pruned_hypotheses,
            "length_penalty_alpha": self.length_penalty_alpha,
        }
