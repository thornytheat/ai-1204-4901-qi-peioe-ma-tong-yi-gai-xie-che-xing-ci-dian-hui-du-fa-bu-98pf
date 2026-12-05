"""Vehicle fitment rule arbitration (TRAP-19) and OOD calibrated abstention engine (TRAP-44)."""

from __future__ import annotations

import math

from auto_oe_rewriter.fitment_qualifier.contracts import (
    FitmentAction,
    FitmentConflictRecord,
    FitmentDecision,
    FitmentRuleSpec,
    QualifiedOeCandidate,
    QualifierConfig,
    QualifierStatus,
)
from auto_oe_rewriter.oe_alias_graph.contracts import AliasResolutionResult
from auto_oe_rewriter.vin_query_lexer.contracts import ParsedVehicleQuery, TokenKind


def _safe_sigmoid(logit: float) -> float:
    """Numerically stable logistic sigmoid avoiding exp overflow on extreme logits."""
    if not math.isfinite(logit):
        return 0.5
    clamped = max(-40.0, min(40.0, logit))
    if clamped >= 0.0:
        z = math.exp(-clamped)
        return 1.0 / (1.0 + z)
    z = math.exp(clamped)
    return z / (1.0 + z)


def calibrate_logit_confidence(
    raw_logit: float,
    *,
    temperature: float,
    prior_shrinkage: float,
    ood_score: float,
) -> tuple[float, float]:
    """Compute uncalibrated vs temperature-scaled, prior-shrunk calibrated confidence (TRAP-44)."""
    temp = max(1.0, temperature)
    shrink = max(0.0, min(0.5, prior_shrinkage))
    raw_prob = _safe_sigmoid(raw_logit)
    scaled_prob = _safe_sigmoid(raw_logit / temp)
    shrunk = (1.0 - shrink) * scaled_prob + shrink * 0.5
    ood_penalized = max(0.0, min(1.0, shrunk * (1.0 - 0.65 * max(0.0, min(1.0, ood_score)))))
    return round(raw_prob, 4), round(ood_penalized, 4)


def compute_ood_score(
    parsed: ParsedVehicleQuery,
    alias_results: tuple[AliasResolutionResult, ...],
    matched_rule_count: int,
) -> float:
    """Estimate out-of-distribution risk in [0.0, 1.0] for unseen vehicles or non-automotive text (TRAP-44)."""
    total_tokens = len(parsed.tokens)
    if total_tokens == 0:
        return 1.0

    unknown_count = sum(1 for tok in parsed.tokens if tok.kind is TokenKind.UNKNOWN)
    unknown_ratio = unknown_count / total_tokens
    has_vehicle = bool(parsed.brand or parsed.series or parsed.engine)
    has_resolved_oe = any(res.resolved for res in alias_results)
    has_part = bool(parsed.part_categories) or has_resolved_oe

    score = 0.45 * unknown_ratio
    if not has_vehicle:
        score += 0.35
    if not has_part:
        score += 0.25
    if matched_rule_count == 0 and not has_resolved_oe:
        score += 0.25
    return round(max(0.0, min(1.0, score)), 4)


def _rule_matches_query(rule: FitmentRuleSpec, parsed: ParsedVehicleQuery) -> bool:
    if rule.brand is not None and parsed.brand != rule.brand:
        return False
    if rule.series is not None and parsed.series != rule.series:
        return False
    if rule.engine is not None and parsed.engine != rule.engine:
        return False
    if rule.part_category is not None:
        if parsed.part_categories and rule.part_category not in parsed.part_categories:
            return False
        if not parsed.part_categories and not parsed.oe_codes:
            return False
    if rule.year_start is not None and rule.year_end is not None and parsed.year_span is not None:
        # Half-closed model year overlap check: [q_start, q_end] intersects [r_start, r_end]
        if parsed.year_span.year_end < rule.year_start or parsed.year_span.year_start > rule.year_end:
            return False
    return True


def _arbitration_key(rule: FitmentRuleSpec, deny_wins: bool) -> tuple[int, int, int, str]:
    """Deterministic precedence key: narrower specificity > higher priority > DENY on ties > rule_id (TRAP-19)."""
    if deny_wins:
        action_rank = 0 if rule.action is FitmentAction.DENY else 1
    else:
        action_rank = 0 if rule.action is FitmentAction.ALLOW else 1
    return (
        -rule.specificity_score(),
        -rule.priority,
        action_rank,
        rule.rule_id,
    )


class FitmentQualifierEngine:
    """Evaluates vehicle fitment rules with conflict arbitration and calibrated OOD rejection."""

    def __init__(self, config: QualifierConfig) -> None:
        self.config = config

    def qualify(
        self,
        *,
        parsed: ParsedVehicleQuery,
        rules: tuple[FitmentRuleSpec, ...],
        alias_results: tuple[AliasResolutionResult, ...],
        epoch_id: str,
        epoch_fingerprint: str,
    ) -> FitmentDecision:
        """Arbitrate matched fitment rules and calibrate confidence with OOD abstention."""
        if not parsed.tokens:
            return FitmentDecision(
                status=QualifierStatus.ABSTAIN_EMPTY,
                epoch_id=epoch_id,
                epoch_fingerprint=epoch_fingerprint,
                allowed_candidates=(),
                denied_oe_codes=(),
                conflicts=(),
                raw_confidence=0.0,
                calibrated_confidence=0.0,
                ood_score=1.0,
                abstain_reason="empty_or_noise_only_query",
            )

        matched_rules = [rule for rule in rules if _rule_matches_query(rule, parsed)]
        canonical_map: dict[str, str] = {}
        for res in alias_results:
            if res.resolved:
                for syn in res.synonyms:
                    canonical_map[syn] = res.canonical_oe
                canonical_map[res.queried_oe] = res.canonical_oe

        ood_score = compute_ood_score(parsed, alias_results, len(matched_rules))

        # Group matched rules by target OE code so conflicting ALLOW/DENY rules are explicitly arbitrated (TRAP-19).
        rules_by_oe: dict[str, list[FitmentRuleSpec]] = {}
        for rule in matched_rules:
            rules_by_oe.setdefault(rule.oe_code, []).append(rule)

        allowed: list[QualifiedOeCandidate] = []
        denied_oes: list[str] = []
        conflicts: list[FitmentConflictRecord] = []

        for oe_code in sorted(rules_by_oe):
            oe_rules = sorted(
                rules_by_oe[oe_code],
                key=lambda r: _arbitration_key(r, self.config.conflict_deny_wins),
            )
            winner = oe_rules[0]
            opposing = [r for r in oe_rules[1:] if r.action is not winner.action]
            for loser in opposing:
                if winner.specificity_score() > loser.specificity_score():
                    reason = f"higher_specificity({winner.specificity_score()}>{loser.specificity_score()})"
                elif winner.priority > loser.priority:
                    reason = f"higher_priority({winner.priority}>{loser.priority})"
                elif self.config.conflict_deny_wins and winner.action is FitmentAction.DENY:
                    reason = "safety_first_deny_tiebreak"
                else:
                    reason = "lexical_rule_id_tiebreak"
                conflicts.append(
                    FitmentConflictRecord(
                        oe_code=oe_code,
                        winning_rule_id=winner.rule_id,
                        winning_action=winner.action,
                        losing_rule_id=loser.rule_id,
                        losing_action=loser.action,
                        resolution_reason=reason,
                    )
                )

            if winner.action is FitmentAction.DENY:
                denied_oes.append(oe_code)
                continue

            raw_p, cal_p = calibrate_logit_confidence(
                winner.base_logit,
                temperature=self.config.calibration_temperature,
                prior_shrinkage=self.config.prior_shrinkage,
                ood_score=ood_score,
            )
            allowed.append(
                QualifiedOeCandidate(
                    oe_code=oe_code,
                    canonical_oe=canonical_map.get(oe_code, oe_code),
                    winning_rule_id=winner.rule_id,
                    specificity=winner.specificity_score(),
                    priority=winner.priority,
                    raw_confidence=raw_p,
                    calibrated_confidence=cal_p,
                )
            )

        # Also incorporate direct resolved OE codes from query if not explicitly denied.
        denied_set = set(denied_oes)
        seen_allowed = {cand.oe_code for cand in allowed} | {cand.canonical_oe for cand in allowed}
        for res in alias_results:
            if res.resolved and res.queried_oe not in denied_set and res.canonical_oe not in denied_set:
                if res.canonical_oe not in seen_allowed:
                    direct_logit = 2.2 if (parsed.brand or parsed.engine) else 1.1
                    raw_p, cal_p = calibrate_logit_confidence(
                        direct_logit,
                        temperature=self.config.calibration_temperature,
                        prior_shrinkage=self.config.prior_shrinkage,
                        ood_score=ood_score,
                    )
                    allowed.append(
                        QualifiedOeCandidate(
                            oe_code=res.queried_oe,
                            canonical_oe=res.canonical_oe,
                            winning_rule_id=None,
                            specificity=0,
                            priority=0,
                            raw_confidence=raw_p,
                            calibrated_confidence=cal_p,
                        )
                    )
                    seen_allowed.add(res.canonical_oe)

        allowed.sort(
            key=lambda c: (-c.calibrated_confidence, -c.specificity, -c.priority, c.canonical_oe, c.oe_code)
        )

        top_raw = allowed[0].raw_confidence if allowed else 0.0
        top_cal = allowed[0].calibrated_confidence if allowed else 0.0

        # OOD / uncalibrated confidence abstention gate (TRAP-44).
        if ood_score >= self.config.ood_score_threshold:
            return FitmentDecision(
                status=QualifierStatus.ABSTAIN_OOD,
                epoch_id=epoch_id,
                epoch_fingerprint=epoch_fingerprint,
                allowed_candidates=(),
                denied_oe_codes=tuple(sorted(denied_set)),
                conflicts=tuple(conflicts),
                raw_confidence=top_raw,
                calibrated_confidence=top_cal,
                ood_score=ood_score,
                abstain_reason=f"ood_score_exceeded({ood_score}>={self.config.ood_score_threshold})",
            )

        if not allowed and denied_set:
            return FitmentDecision(
                status=QualifierStatus.DENIED_BY_RULE,
                epoch_id=epoch_id,
                epoch_fingerprint=epoch_fingerprint,
                allowed_candidates=(),
                denied_oe_codes=tuple(sorted(denied_set)),
                conflicts=tuple(conflicts),
                raw_confidence=0.0,
                calibrated_confidence=0.0,
                ood_score=ood_score,
                abstain_reason="all_matching_oe_denied",
            )

        if not allowed or top_cal < self.config.abstain_confidence_threshold:
            return FitmentDecision(
                status=QualifierStatus.ABSTAIN_OOD,
                epoch_id=epoch_id,
                epoch_fingerprint=epoch_fingerprint,
                allowed_candidates=(),
                denied_oe_codes=tuple(sorted(denied_set)),
                conflicts=tuple(conflicts),
                raw_confidence=top_raw,
                calibrated_confidence=top_cal,
                ood_score=ood_score,
                abstain_reason=f"calibrated_confidence_below_threshold({top_cal}<{self.config.abstain_confidence_threshold})",
            )

        return FitmentDecision(
            status=QualifierStatus.QUALIFIED,
            epoch_id=epoch_id,
            epoch_fingerprint=epoch_fingerprint,
            allowed_candidates=tuple(allowed),
            denied_oe_codes=tuple(sorted(denied_set)),
            conflicts=tuple(conflicts),
            raw_confidence=top_raw,
            calibrated_confidence=top_cal,
            ood_score=ood_score,
            abstain_reason=None,
        )
