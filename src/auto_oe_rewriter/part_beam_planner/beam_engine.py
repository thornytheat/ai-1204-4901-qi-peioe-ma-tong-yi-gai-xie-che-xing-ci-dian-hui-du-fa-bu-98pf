"""Length-normalized beam search rewrite planner with repetition blocking (TRAP-49)."""

from __future__ import annotations

from dataclasses import dataclass
import math

from auto_oe_rewriter.fitment_qualifier.contracts import FitmentDecision, QualifierStatus
from auto_oe_rewriter.oe_alias_graph.contracts import AliasResolutionResult
from auto_oe_rewriter.part_beam_planner.contracts import (
    BeamCandidate,
    BeamPlanResult,
    BeamPlannerConfig,
    ExpansionOption,
)
from auto_oe_rewriter.vin_query_lexer.contracts import ParsedVehicleQuery


def compute_length_penalty(token_count: int, alpha: float) -> float:
    """Wu et al. length normalization divisor ((5 + L) / 6) ** alpha (TRAP-49)."""
    safe_len = max(1, token_count)
    return ((5.0 + float(safe_len)) / 6.0) ** max(0.0, alpha)


def normalized_beam_score(raw_log_prob: float, token_count: int, alpha: float) -> tuple[float, float]:
    """Divide negative cumulative log-probability by length penalty so informative beams are not truncated."""
    lp = compute_length_penalty(token_count, alpha)
    return raw_log_prob / lp, lp


def violates_ngram_repeat(tokens: tuple[str, ...], next_token: str, n: int) -> bool:
    """Return True if appending next_token repeats an existing token or n-gram (TRAP-49)."""
    if next_token in tokens:
        return True
    if n <= 1 or len(tokens) < n - 1:
        return False
    candidate_ngram = tokens[-(n - 1) :] + (next_token,)
    for idx in range(0, len(tokens) - n + 1):
        if tokens[idx : idx + n] == candidate_ngram:
            return True
    return False


@dataclass(frozen=True)
class _BeamState:
    tokens: tuple[str, ...]
    oe_codes: tuple[str, ...]
    used_groups: frozenset[str]
    raw_log_prob: float


class PartBeamPlannerEngine:
    """Deterministic beam decoder emitting ranked non-redundant OE query rewrites."""

    def __init__(self, config: BeamPlannerConfig) -> None:
        self.config = config

    def _build_step_lattice(
        self,
        parsed: ParsedVehicleQuery,
        alias_results: tuple[AliasResolutionResult, ...],
        decision: FitmentDecision,
    ) -> list[list[ExpansionOption]]:
        steps: list[list[ExpansionOption]] = []
        denied_set = set(decision.denied_oe_codes)

        # Step 1: Canonical OE anchors from qualified fitment candidates.
        oe_options: list[ExpansionOption] = []
        seen_oe: set[str] = set()
        for cand in decision.allowed_candidates:
            prob = max(0.05, min(0.99, cand.calibrated_confidence))
            if cand.canonical_oe not in seen_oe and cand.canonical_oe not in denied_set:
                oe_options.append(
                    ExpansionOption(
                        token=cand.canonical_oe,
                        slot="CANONICAL_OE",
                        log_prob=math.log(prob),
                        group_key=f"OE_CLUSTER:{cand.canonical_oe}",
                        is_oe=True,
                    )
                )
                seen_oe.add(cand.canonical_oe)
            if cand.oe_code != cand.canonical_oe and cand.oe_code not in seen_oe and cand.oe_code not in denied_set:
                oe_options.append(
                    ExpansionOption(
                        token=cand.oe_code,
                        slot="DIRECT_OE",
                        log_prob=math.log(max(0.05, prob * 0.88)),
                        group_key=f"OE_DIRECT:{cand.oe_code}",
                        is_oe=True,
                    )
                )
                seen_oe.add(cand.oe_code)
        if oe_options:
            steps.append(oe_options)

        # Step 2: Part category & mounting position qualifiers.
        part_options: list[ExpansionOption] = []
        for idx, cat in enumerate(parsed.part_categories):
            if parsed.positions:
                pos_token = f"{parsed.positions[0]}_{cat}"
                part_options.append(
                    ExpansionOption(
                        token=pos_token,
                        slot="PART_POS",
                        log_prob=math.log(max(0.15, 0.86 - 0.05 * idx)),
                        group_key=f"CAT:{cat}",
                        is_oe=False,
                    )
                )
            part_options.append(
                ExpansionOption(
                    token=cat,
                    slot="PART_CAT",
                    log_prob=math.log(max(0.15, 0.80 - 0.05 * idx)),
                    group_key=f"CAT:{cat}",
                    is_oe=False,
                )
            )
        if part_options:
            steps.append(part_options)

        # Step 3: Vehicle context (engine / series / brand / year).
        vehicle_options: list[ExpansionOption] = []
        if parsed.engine:
            vehicle_options.append(
                ExpansionOption(
                    token=parsed.engine,
                    slot="ENGINE",
                    log_prob=math.log(0.84),
                    group_key=f"ENG:{parsed.engine}",
                    is_oe=False,
                )
            )
        if parsed.series:
            vehicle_options.append(
                ExpansionOption(
                    token=parsed.series,
                    slot="SERIES",
                    log_prob=math.log(0.81),
                    group_key=f"SER:{parsed.series}",
                    is_oe=False,
                )
            )
        if parsed.brand:
            vehicle_options.append(
                ExpansionOption(
                    token=parsed.brand,
                    slot="BRAND",
                    log_prob=math.log(0.76),
                    group_key=f"BRD:{parsed.brand}",
                    is_oe=False,
                )
            )
        if parsed.year_span is not None:
            yr_tok = (
                str(parsed.year_span.year_start)
                if parsed.year_span.year_start == parsed.year_span.year_end
                else f"{parsed.year_span.year_start}-{parsed.year_span.year_end}"
            )
            vehicle_options.append(
                ExpansionOption(
                    token=yr_tok,
                    slot="YEAR",
                    log_prob=math.log(0.74),
                    group_key=f"YR:{yr_tok}",
                    is_oe=False,
                )
            )
        if vehicle_options:
            steps.append(vehicle_options)

        # Step 4: Interchange sibling OE expansion (strictly excluding denied codes).
        syn_options: list[ExpansionOption] = []
        for res in alias_results:
            if not res.resolved:
                continue
            for syn in res.synonyms:
                if syn in denied_set:
                    continue
                syn_options.append(
                    ExpansionOption(
                        token=syn,
                        slot="SYNONYM_OE",
                        log_prob=math.log(0.78 if syn == res.canonical_oe else 0.72),
                        group_key=f"SYN:{syn}",
                        is_oe=True,
                    )
                )
        if syn_options:
            steps.append(syn_options)

        return steps[: self.config.max_steps]

    def decode_lattice(
        self,
        lattice: list[list[ExpansionOption]],
        *,
        epoch_id: str,
        epoch_fingerprint: str,
    ) -> BeamPlanResult:
        """Run deterministic beam search over a step lattice with length penalty & repeat blocking."""
        if not lattice:
            return BeamPlanResult(
                epoch_id=epoch_id,
                epoch_fingerprint=epoch_fingerprint,
                abstained=True,
                abstain_reason="empty_expansion_lattice",
                candidates=(),
                blocked_repetitions=0,
                pruned_hypotheses=0,
                length_penalty_alpha=self.config.length_penalty_alpha,
            )

        active_beams: list[_BeamState] = [
            _BeamState(tokens=(), oe_codes=(), used_groups=frozenset(), raw_log_prob=0.0)
        ]
        completed: dict[tuple[str, ...], _BeamState] = {}
        blocked_repetitions = 0
        pruned_hypotheses = 0

        for step_idx, options in enumerate(lattice):
            next_pool: list[_BeamState] = []
            # Keep already-nonempty beams as stoppable candidates so length normalization actually compares lengths.
            if step_idx > 0:
                for state in active_beams:
                    if state.tokens:
                        existing = completed.get(state.tokens)
                        if existing is None or state.raw_log_prob > existing.raw_log_prob:
                            completed[state.tokens] = state

            for state in active_beams:
                for opt in options:
                    if opt.group_key in state.used_groups or violates_ngram_repeat(
                        state.tokens, opt.token, self.config.no_repeat_ngram_size
                    ):
                        blocked_repetitions += 1
                        continue
                    new_tokens = state.tokens + (opt.token,)
                    new_oes = state.oe_codes + ((opt.token,) if opt.is_oe else ())
                    next_pool.append(
                        _BeamState(
                            tokens=new_tokens,
                            oe_codes=new_oes,
                            used_groups=state.used_groups | {opt.group_key},
                            raw_log_prob=state.raw_log_prob + opt.log_prob,
                        )
                    )

            if not next_pool:
                break

            # Deduplicate identical token sequences keeping highest raw_log_prob.
            dedup: dict[tuple[str, ...], _BeamState] = {}
            for item in next_pool:
                prev = dedup.get(item.tokens)
                if prev is None or item.raw_log_prob > prev.raw_log_prob:
                    dedup[item.tokens] = item

            scored_states = sorted(
                dedup.values(),
                key=lambda s: (
                    -normalized_beam_score(s.raw_log_prob, len(s.tokens), self.config.length_penalty_alpha)[0],
                    -s.raw_log_prob,
                    s.tokens,
                ),
            )
            if len(scored_states) > self.config.beam_width:
                pruned_hypotheses += len(scored_states) - self.config.beam_width
            active_beams = scored_states[: self.config.beam_width]

        for state in active_beams:
            if state.tokens:
                existing = completed.get(state.tokens)
                if existing is None or state.raw_log_prob > existing.raw_log_prob:
                    completed[state.tokens] = state

        ranked_states = sorted(
            completed.values(),
            key=lambda s: (
                -normalized_beam_score(s.raw_log_prob, len(s.tokens), self.config.length_penalty_alpha)[0],
                -s.raw_log_prob,
                s.tokens,
            ),
        )[: self.config.max_candidates]

        candidates: list[BeamCandidate] = []
        for idx, state in enumerate(ranked_states, start=1):
            norm_score, lp = normalized_beam_score(
                state.raw_log_prob, len(state.tokens), self.config.length_penalty_alpha
            )
            candidates.append(
                BeamCandidate(
                    rank=idx,
                    tokens=state.tokens,
                    rewrite_text=" ".join(state.tokens),
                    oe_codes=tuple(dict.fromkeys(state.oe_codes)),
                    raw_log_prob=state.raw_log_prob,
                    length_penalty=lp,
                    normalized_score=norm_score,
                    token_count=len(state.tokens),
                )
            )

        return BeamPlanResult(
            epoch_id=epoch_id,
            epoch_fingerprint=epoch_fingerprint,
            abstained=len(candidates) == 0,
            abstain_reason=None if candidates else "all_expansions_blocked",
            candidates=tuple(candidates),
            blocked_repetitions=blocked_repetitions,
            pruned_hypotheses=pruned_hypotheses,
            length_penalty_alpha=self.config.length_penalty_alpha,
        )

    def plan(
        self,
        *,
        parsed: ParsedVehicleQuery,
        alias_results: tuple[AliasResolutionResult, ...],
        decision: FitmentDecision,
    ) -> BeamPlanResult:
        """Build step lattice from qualified fitment decision and execute beam search."""
        if decision.status is not QualifierStatus.QUALIFIED:
            return BeamPlanResult(
                epoch_id=decision.epoch_id,
                epoch_fingerprint=decision.epoch_fingerprint,
                abstained=True,
                abstain_reason=decision.abstain_reason or decision.status.value,
                candidates=(),
                blocked_repetitions=0,
                pruned_hypotheses=0,
                length_penalty_alpha=self.config.length_penalty_alpha,
            )
        lattice = self._build_step_lattice(parsed, alias_results, decision)
        return self.decode_lattice(
            lattice,
            epoch_id=decision.epoch_id,
            epoch_fingerprint=decision.epoch_fingerprint,
        )
