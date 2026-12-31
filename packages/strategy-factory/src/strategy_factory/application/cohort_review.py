"""Offline, deterministic rehearsal of the four-factory acceptance contract.

A positive control says nothing about live eligibility. Only the frozen order is
used for representative priority, never a ranking of observed performance.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from statistics import correlation, StatisticsError

from .portfolio_increment import market_sessions, reconcile
from ..contracts.evidence import digest, instant, token


REQUIRED = (
    "point_in_time",
    "trial_lock",
    "oos",
    "causality",
    "paper",
    "forward",
    "risk",
    "capacity",
    "certificate",
    "state",
    "marginal",
)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _validate(manifest, frozen_hash):
    if digest(manifest) != frozen_hash:
        raise ValueError("frozen_manifest_changed")
    if not all(
        token(manifest[k]) for k in ("batch_id", "rule_version", "contract_version")
    ):
        raise ValueError("manifest_identity")
    frozen, start, end, label = map(
        instant, (manifest[k] for k in ("frozen_at", "start", "end", "label_end"))
    )
    if not frozen < start <= end <= label:
        raise ValueError("invalid_window")
    if type(manifest["min_common"]) is not int or manifest["min_common"] < 2:
        raise ValueError("common_sample_required")
    for field in ("holding_limit", "correlation_limit"):
        if not _number(manifest[field]) or not 0 < manifest[field] <= 1:
            raise ValueError("invalid_similarity_limit")
    rows = manifest["candidates"]
    keys = []
    for row in rows:
        if not all(token(row[k]) for k in ("candidate_id", "version", "account")):
            raise ValueError("invalid_candidate")
        keys.append([row["candidate_id"], row["version"]])
    if (
        not keys
        or len({k[0] for k in keys}) != len(keys)
        or sorted(keys) != sorted(manifest["dispatch"])
    ):
        raise ValueError("dispatch_intake_mismatch")
    return start, end, label


def _series(observations, sessions):
    result = {}
    for day, value in observations.items():
        if day not in sessions:
            continue
        symbols = value.get("holdings")
        if (
            not isinstance(symbols, list)
            or not all(map(token, symbols))
            or not _number(value.get("return"))
        ):
            continue
        result[day] = (set(symbols), value["return"])
    return result


def _compare(left, right, series, policy):
    a, b = series[left["candidate_id"]], series[right["candidate_id"]]
    common = sorted(a.keys() & b.keys())
    left_invested = sum(bool(a[k][0]) for k in common)
    right_invested = sum(bool(b[k][0]) for k in common)
    held = [(a[k][0], b[k][0]) for k in common if a[k][0] or b[k][0]]
    overlap = (
        sum(len(x & y) / len(x | y) for x, y in held) / len(held) if held else None
    )
    x, y = [a[k][1] for k in common], [b[k][1] for k in common]
    try:
        corr = correlation(x, y)
        if not math.isfinite(corr):
            corr = None
    except StatisticsError:
        corr = None
    joint_loss = sum(i < 0 and j < 0 for i, j in zip(x, y))
    same = next(
        (
            field
            for field in ("family", "mechanism", "object_hash")
            if left.get(field) and left[field] == right.get(field)
        ),
        None,
    )
    if same:
        reason = "same_" + same
    elif min(left_invested, right_invested) < policy["min_common"] or overlap is None:
        reason = "unknown"
    elif overlap >= policy["holding_limit"]:
        reason = "holding_overlap"
    elif corr is None:
        reason = "unknown"
    elif corr >= policy["correlation_limit"]:
        reason = "return_correlation"
    else:
        reason = "distinct"
    return dict(
        left=left["candidate_id"],
        right=right["candidate_id"],
        common=len(common),
        left_invested_days=left_invested,
        right_invested_days=right_invested,
        overlap=overlap,
        correlation=corr,
        joint_loss=joint_loss,
        reason=reason,
    )


def _families(rows, series, policy, history):
    # Connect duplicate components transitively. An unmeasured comparison never
    # becomes evidence of independence. Rows with no observations cannot veto
    # every measured pair in the batch.
    parent = list(range(len(rows)))

    def root(index):
        while index != parent[index]:
            index = parent[index]
        return index

    comparisons = []
    unknown = set()
    fields = ("family", "mechanism", "object_hash")
    declared = {}
    for i, row in enumerate(rows):
        key = row["candidate_id"]
        # Keep explicit links even if the frozen representative lacks samples.
        for field in fields:
            if token(row.get(field)):
                j = declared.setdefault((field, row[field]), i)
                a, b = root(i), root(j)
                parent[max(a, b)] = min(a, b)
        points = series[key].values()
        if (
            sum(bool(held) for held, _ in points) < policy["min_common"]
            or len({value for _, value in points}) < 2
            or not all(token(row.get(k)) for k in (*fields, "rationale"))
        ):
            unknown.add(i)
            continue
        for j in range(i):
            if j in unknown:
                continue
            result = _compare(rows[j], row, series, policy)
            comparisons.append(result)
            if result["reason"] == "unknown":
                unknown.add(i)
            elif result["reason"] != "distinct":
                a, b = root(i), root(j)
                parent[max(a, b)] = min(a, b)
    aliases = defaultdict(set)

    def identities(row):
        yield "candidate_version", (row["candidate_id"], row["version"])
        for field in fields:
            if token(row.get(field)):
                yield field, row[field]

    for earlier in history:
        for old in earlier["families"]:
            for identity in identities(old):
                aliases[identity].add(old["group"])
    prior = defaultdict(set)
    for i, row in enumerate(rows):
        for identity in identities(row):
            prior[root(i)].update(aliases[identity])
    groups = []
    for i, row in enumerate(rows):
        matches = prior[root(i)]
        group = (
            None
            if len(matches) > 1
            else next(iter(matches), rows[root(i)].get("family"))
        )
        groups.append(
            dict(
                row,
                group=None if i in unknown else group,
                reserved_group=group if token(group) else None,
                common_samples=len(series[row["candidate_id"]]),
                reason="unknown"
                if i in unknown or not group
                else "merged"
                if group != row["family"]
                else "declared",
            )
        )
    return groups, comparisons


def _receipt(item):
    # Shared market snapshots are valid. Execution and decision receipts are
    # scoped to one candidate version, account and evaluation batch.
    evidence = item.get("evidence")
    if (
        item.get("check") in {"paper", "oos", "forward", "certificate", "state"}
        and isinstance(evidence, dict)
        and token(evidence.get("source_id"))
    ):
        return evidence["source_id"]


def _check(row, entries, revoked, when, start, conflicts):
    if len(entries) != 1:
        return "duplicate" if entries else "missing"
    record = entries[0]
    checksum = record.get("checksum")
    if checksum != digest({k: v for k, v in record.items() if k != "checksum"}):
        return "checksum"
    if checksum in revoked:
        return "revoked"
    if record.get("account") != row["account"]:
        return "account_mismatch"
    if not isinstance(record.get("evidence"), dict) or not token(
        record["evidence"].get("source_id")
    ):
        return "missing_evidence"
    if _receipt(record) in conflicts:
        return "source_conflict"
    if not start <= instant(record.get("observed_at")) <= when:
        return "outside_window"
    if record.get("expires_at") and instant(record["expires_at"]) <= when:
        return "expired"
    return (
        record.get("result")
        if record.get("result") in {"pass", "fail", "pending"}
        else "invalid"
    )


def _batch_blockers(manifest, history, start, label, when, portfolio, qualified, new):
    issues = []
    if when < label:
        issues.append("immature")
    if any(old["decision"]["batch_id"] == manifest["batch_id"] for old in history):
        raise ValueError("duplicate_batch")
    if history:
        previous = history[-1]["decision"]
        if not previous["engineering_pass"]:
            issues.append("prior_batch_blocked")
        if start <= instant(previous["label_end"]) or instant(
            manifest["frozen_at"]
        ) < instant(previous["cutoff"]):
            issues.append("overlap_or_unlocked")
        target = manifest.get("min_new")
        if type(target) is not int or target <= 0 or len(new) < target:
            issues.append("new_target")
        floor = manifest.get("min_net")
        if (
            not _number(floor)
            or not _number(portfolio.get("net"))
            or portfolio["net"] <= max(0, floor)
        ):
            issues.append("net_increment")
    elif qualified < 30:
        issues.append("under_30")
    if not all(portfolio.get(k) is True for k in ("risk", "capacity")):
        issues.append("portfolio_constraints")
    if (
        not _number(manifest.get("budget"))
        or not _number(portfolio.get("used"))
        or not 0 < portfolio["used"] <= manifest["budget"]
    ):
        issues.append("budget")
    return issues


def _continuity(history, intake, cutoff):
    baseline, first, representatives = {}, {}, {}
    for report in history:
        previous = report["decision"]
        for row in report["intake"]:
            group = row["reserved_group"] or row.get("family")
            if token(group):
                baseline[group] = previous["batch_id"]
        for row in report["accepted"]:
            first.setdefault(row["group"], previous["cutoff"])
    for row in intake:
        group = row["reserved_group"] or row.get("family")
        if not token(group):
            continue
        # Preserve the frozen order, including a representative with missing evidence.
        if group not in representatives or (
            row.get("representative") is True
            and representatives[group].get("representative") is not True
        ):
            representatives[group] = row
    result = []
    for group in sorted(baseline.keys() | representatives.keys()):
        row = representatives.get(group)
        reasons = row["reasons"] if row else ["absent_from_intake"]
        status = row["outcome"] if row else "not_evaluated"
        if status == "qualified":
            if group in first:
                status = "retained"
            elif group in baseline:
                status = "first_qualified"
            else:
                status = "new"
            first.setdefault(group, cutoff)
        elif any(reason.endswith("_revoked") for reason in reasons):
            status = "revoked"
        result.append(
            dict(
                group=group,
                status=status,
                baseline_batch=baseline.get(group),
                historically_known=group in baseline,
                first_qualified_at=first.get(group),
                reasons=reasons,
            )
        )
    return result


def evaluate(
    *,
    manifest,
    frozen_hash,
    checks,
    observations,
    cutoff,
    portfolio,
    history=(),
    revoked=(),
):
    start, end, label = _validate(manifest, frozen_hash)
    when = instant(cutoff)
    rows = manifest["candidates"]
    versions = {row["candidate_id"]: row["version"] for row in rows}
    sessions = set(market_sessions(start, min(end, when))) & set(
        manifest.get("trading_days", [])
    )
    series = {key: _series(observations.get(key, {}), sessions) for key in versions}
    policy = {
        name: manifest[name]
        for name in ("rule_version", "min_common", "holding_limit", "correlation_limit")
    }
    remap = any(h["decision"].get("family_policy") != policy for h in history)
    families, comparisons = _families(rows, series, manifest, history)
    if remap:
        for family in families:
            family.update(group=None, reason="historical_remap_required")
    required = tuple(dict.fromkeys((*REQUIRED, *manifest.get("additional_checks", []))))
    indexed = defaultdict(list)
    owners = defaultdict(set)
    previous = {source for h in history for source in h["decision"]["receipt_sources"]}
    for item in checks:
        if (
            item["candidate_id"] not in versions
            or versions[item["candidate_id"]] != item["version"]
            or item["check"] not in required
        ):
            raise ValueError("unexpected_check")
        indexed[item["candidate_id"], item["check"]].append(item)
        if source := _receipt(item):
            owners[source].add(item["candidate_id"])
    conflicts = previous | {k for k, ids in owners.items() if len(ids) > 1}
    intake, accepted, details = [], [], []
    chosen = set()
    for row in families:
        key, group = row["candidate_id"], row["group"]
        reasons = []
        reserved = row["reserved_group"]
        available = row.get("representative") is True and reserved not in chosen
        if available and reserved:
            chosen.add(reserved)
        if row["selection"] in {"no_budget", "failed", "withdrawn", "unselected"}:
            outcome = row["selection"]
        elif row["selection"] != "selected" or not group:
            outcome = "unknown"
        elif not available:
            outcome = "non_representative"
        else:
            verdicts = set()
            for name in required:
                records = indexed[key, name]
                verdict = _check(row, records, revoked, when, start, conflicts)
                verdicts.add(verdict)
                details.append(
                    dict(
                        candidate_id=key,
                        version=row["version"],
                        group=group,
                        check=name,
                        verdict=verdict,
                        records=records,
                    )
                )
                if verdict != "pass":
                    reasons.append(name + "_" + verdict)
            if "fail" in verdicts:
                outcome = "failed"
            elif verdicts - {"pass", "pending", "missing"}:
                outcome = "invalid"
            elif when < label or verdicts != {"pass"}:
                outcome = "pending"
            else:
                outcome = "qualified"
                accepted.append(
                    dict(
                        group=group,
                        candidate_id=key,
                        version=row["version"],
                        account=row["account"],
                        contract_version=manifest["contract_version"],
                        evidence_checksums={
                            name: indexed[key, name][0]["checksum"] for name in required
                        },
                    )
                )
        intake.append(
            dict(
                row,
                outcome=outcome,
                reasons=reasons or ([] if outcome == "qualified" else [outcome]),
            )
        )
    current = {r["group"] for r in accepted}
    continuity = _continuity(history, intake, cutoff)
    statuses = {r["group"]: r["status"] for r in continuity}
    new = [g for g, status in statuses.items() if status == "new"]
    first = [g for g, status in statuses.items() if status == "first_qualified"]
    increment = reconcile(manifest, portfolio, start, end, when)
    portfolio = dict(portfolio, net=increment["net"])
    blockers = _batch_blockers(
        manifest, history, start, label, when, portfolio, len(current), new
    )
    if remap:
        blockers.append("historical_remap_required")
    if "error" in increment:
        blockers.append(increment["error"])
    decision = dict(
        receipt_sources=sorted(owners),
        qualified_groups=sorted(current),
        continuity_status=statuses,
        continuity_counts=dict(Counter(statuses.values())),
        budget=manifest.get("budget"),
        minimum_new=manifest.get("min_new") if history else None,
        minimum_qualified=None if history else 30,
        portfolio_comparison=increment,
        batch_id=manifest["batch_id"],
        rule_version=manifest["rule_version"],
        family_policy=policy,
        contract_version=manifest["contract_version"],
        frozen_hash=frozen_hash,
        label_end=manifest["label_end"],
        cutoff=cutoff,
        portfolio=portfolio,
        denominator=len(rows),
        qualified=len(current),
        outcomes=dict(Counter(x["outcome"] for x in intake)),
        new=new,
        first_qualified=first,
        blockers=blockers,
        engineering_pass=not blockers,
        business_status="blocked",
        business_accepted=0,
        mode="rehearsal",
        signatures=[],
    )
    return dict(
        intake=intake,
        families=families,
        comparisons=comparisons,
        checks=details,
        accepted=accepted,
        continuity=continuity,
        decision=decision,
    )
