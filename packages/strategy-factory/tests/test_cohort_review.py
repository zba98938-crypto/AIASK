"""Constructed controls only. No test can authorize an actual business decision."""

import csv
import json

import pytest

from strategy_factory.contracts.evidence import digest


def batch(offset=0, size=30, month=1):
    rows, checks = [], []
    for index in range(offset, offset + size):
        key = str(index)
        row = dict(
            candidate_id=key,
            version="v1",
            account="acct" + key,
            family="family" + key,
            mechanism="mechanism" + key,
            representative=True,
            selection="selected",
            rationale="frozen economic review",
            object_hash="obj" + key,
        )
        rows.append(row)
        for item in (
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
        ):
            record = dict(
                candidate_id=key,
                version="v1",
                account="acct" + key,
                check=item,
                result="pass",
                evidence={"source_id": f"b{month}:{key}:{item}"},
                observed_at=f"2026-{month:02}-25T09:00Z",
            )
            checks.append(dict(record, checksum=digest(record)))
    manifest = dict(
        batch_id=f"b{month}",
        rule_version="ind1",
        contract_version="contract1",
        frozen_at=f"2026-{month:02}-01T00:00Z",
        start=f"2026-{month:02}-02T00:00Z",
        end=f"2026-{month:02}-20T15:59Z",
        label_end=f"2026-{month:02}-24T00:00Z",
        min_common=3,
        holding_limit=0.85,
        correlation_limit=0.98,
        min_new=1,
        budget=100,
        min_net=0,
        candidates=rows,
        dispatch=[[x["candidate_id"], x["version"]] for x in rows],
    )
    # Fixed exchange sessions independent of the implementation under test.
    sessions = {
        1: [5, 6, 7, 8, 9, 12, 13, 14, 15, 16, 19, 20],
        2: [2, 3, 4, 5, 6, 9, 10, 11, 12, 13],
        3: [2, 3, 4, 5, 6, 9, 10, 11, 12, 13, 16, 17, 18, 19, 20],
    }
    observations = {}
    for index in range(offset, offset + size):
        observations[str(index)] = {
            f"2026-{month:02}-{session:02}": {
                "holdings": [str(index)],
                "return": float(((index + 1) * (day + 1) ** 2) % 37 - 15) / 1000,
            }
            for day, session in enumerate(sessions[month])
        }
    days = sorted(next(iter(observations.values())))
    manifest.update(initial_capital=1000, trading_days=days)
    before = {d: dict(gross_pnl=0, cost=0, invested=0, capacity=200) for d in days}
    after = {
        d: dict(
            gross_pnl=2 if i == 0 else 0,
            cost=1 if i == 0 else 0,
            invested=100,
            capacity=200,
        )
        for i, d in enumerate(days)
    }
    return dict(
        manifest=manifest,
        frozen_hash=digest(manifest),
        checks=checks,
        observations=observations,
        cutoff=f"2026-{month:02}-28T00:00Z",
        portfolio={
            "risk": True,
            "capacity": True,
            "net": 1,
            "used": size,
            "before": before,
            "after": after,
        },
    )


def review(data, history=(), revoked=()):
    from strategy_factory.application.cohort_review import evaluate

    return evaluate(**data, history=history, revoked=revoked)


def refreeze(data):
    data["frozen_hash"] = digest(data["manifest"])


def test_thirty_distinct_groups_and_replay_never_signs_business():
    report = review(batch())
    assert len(report["accepted"]) == 30
    assert report["decision"]["engineering_pass"] is True
    assert report["decision"]["business_status"] == "blocked"
    assert report["decision"]["business_accepted"] == 0


@pytest.mark.parametrize("field", ["mechanism", "object_hash", "family", "holdings"])
def test_same_mechanism_or_exposure_cannot_add_credit(field):
    data = batch()
    if field == "holdings":
        for day in data["observations"]["1"].values():
            day["holdings"] = ["0"]
    else:
        rows = data["manifest"]["candidates"]
        rows[1][field] = rows[0][field]
        refreeze(data)
    report = review(data)
    assert len(report["accepted"]) == 29
    assert not report["decision"]["engineering_pass"]
    assert sum(report["decision"]["outcomes"].values()) == 30


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "duplicate",
        "account",
        "evidence",
        "checksum",
        "revoked",
        "future",
        "unknown",
    ],
)
def test_each_invalid_leg_removes_its_representative(fault):
    data = batch()
    revoked = []
    row = data["checks"][4]
    if fault == "missing":
        data["checks"].pop(4)
    elif fault == "duplicate":
        data["checks"].append(row.copy())
    elif fault == "revoked":
        revoked.append(data["checks"][8]["checksum"])
    elif fault == "unknown":
        data["observations"]["0"] = {}
    elif fault == "checksum":
        row["checksum"] = "bad"
    else:
        row.update(
            {
                "account": {"account": "acct1"},
                "evidence": {"evidence": {}},
                "future": {"observed_at": "2027-02-02T00:00Z"},
            }[fault]
        )
        row.pop("checksum")
        row["checksum"] = digest(row)
    result = review(data, revoked=revoked)
    assert len(result["accepted"]) == 29
    assert result["intake"][0]["outcome"] in {"pending", "invalid", "unknown"}
    assert result["intake"][0]["reasons"]


def test_denominator_includes_unselected_and_missing_or_drifted_manifest_is_rejected():
    data = batch()
    data["manifest"]["candidates"][1]["selection"] = "no_budget"
    with pytest.raises(ValueError, match="frozen"):
        review(data)
    refreeze(data)
    assert review(data)["decision"]["outcomes"]["no_budget"] == 1
    data["manifest"]["dispatch"].pop()
    refreeze(data)
    with pytest.raises(ValueError, match="dispatch"):
        review(data)


def test_history_tracks_renamed_family_previously_rejected_and_two_separate_batches():
    a = batch()
    a["checks"].pop()
    first = review(a)
    second = review(batch(29, 2, 2), [first])
    assert second["decision"]["first_qualified"] == ["family29"]
    assert second["decision"]["new"] == ["family30"]
    assert not second["decision"]["engineering_pass"]
    initial = review(batch())
    mid = review(batch(30, 1, 2), [initial])
    assert mid["decision"]["engineering_pass"]
    data = batch(31, 1, 3)
    assert review(data, [initial, mid])["decision"]["engineering_pass"]
    data["manifest"]["candidates"][0]["mechanism"] = "mechanism0"
    refreeze(data)
    result = review(data, [initial, mid])
    assert (
        result["decision"]["new"] == [] and not result["decision"]["engineering_pass"]
    )


@pytest.mark.parametrize(
    "fault", ["overlap", "immature", "no_target", "no_net", "budget", "risk", "version"]
)
def test_maturity_portfolio_and_continuity_guards(fault):
    first = review(batch())
    data = batch(30, 1, 2)
    if fault == "overlap":
        data["manifest"].update(
            frozen_at="2026-01-21T00:00Z", start="2026-01-23T00:00Z"
        )
    if fault == "immature":
        data["cutoff"] = "2026-02-21T00:00Z"
    if fault == "no_target":
        del data["manifest"]["min_new"]
    if fault == "version":
        data["manifest"]["rule_version"] = "changed"
    if fault in {"risk", "no_net", "budget"}:
        data["portfolio"].update(
            {"risk": {"risk": False}, "no_net": {"net": 0}, "budget": {"used": 101}}[
                fault
            ]
        )
    refreeze(data)
    report = review(data, [first])
    assert not report["decision"]["engineering_pass"]
    assert report["decision"]["blockers"]


def test_cli_archives_full_denominator_and_recomputes_revocations_without_overwrite(
    tmp_path,
):
    from strategy_factory.cli.review_cohorts import main

    source = tmp_path / "case.json"
    package = {"batches": [batch(), batch(30, 1, 2), batch(31, 1, 3)], "revoked": []}
    source.write_text(json.dumps(package))
    dest = tmp_path / "one"
    assert main([str(source), str(dest)]) == 0

    def read(path):
        return json.loads((path / "b1/decision.json").read_text())

    before = read(dest)
    for name in (
        "intake",
        "checks",
        "families",
        "accepted",
        "continuity",
        "comparisons",
    ):
        with (dest / f"b1/{name}.csv").open() as stream:
            assert list(csv.DictReader(stream))
    assert before["qualified"] == 30
    package["revoked"] = [package["batches"][0]["checks"][4]["checksum"]]
    source.write_text(json.dumps(package))
    after = tmp_path / "two"
    assert main([str(source), str(after), "--previous", str(dest)]) == 2
    assert read(after)["qualified"] == 29 and read(dest) == before
    assert read(after)["supersedes"] == digest(before)
    assert not json.loads((after / "b3/decision.json").read_text())["engineering_pass"]
    assert main([str(source), str(dest)]) != 0 and read(dest) == before


@pytest.mark.parametrize(
    "fault", ["decision", "table", "truncated", "changed", "undo", "summary", "inputs"]
)
def test_revision_requires_complete_verified_history(tmp_path, fault):
    from strategy_factory.cli.review_cohorts import archive

    package = dict(batches=[batch(), batch(30, 1, 2)], revoked=[])
    package["revoked"].append(package["batches"][0]["checks"][4]["checksum"])
    old = tmp_path / "old"
    archive(package, old)
    if fault == "decision":
        file = old / "b1/decision.json"
        altered = dict(json.loads(file.read_text()), qualified=30)
        file.write_text(json.dumps(altered))
        summary = json.loads((old / "summary.json").read_text())
        summary["decisions"][0] = digest(altered)
        (old / "summary.json").write_text(json.dumps(summary))
    elif fault == "table":
        (old / "b2/accepted.csv").write_text("changed")
    elif fault == "truncated":
        package["batches"].pop()
    elif fault == "changed":
        package["batches"][0]["checks"].pop()
    elif fault == "undo":
        package["revoked"].clear()
    elif fault == "summary":
        (old / "summary.json").write_text("{}")
    else:
        (old / "inputs.json").write_text("{}")
    with pytest.raises((ValueError, KeyError)):
        archive(package, tmp_path / "new", old)
    assert not (tmp_path / "new").exists()


def test_multiple_revisions_replay_each_predecessor(tmp_path):
    from strategy_factory.cli.review_cohorts import archive

    package = dict(batches=[batch()], revoked=[])
    last = None
    for i in range(4):
        dest = tmp_path / str(i)
        archive(package, dest, last)
        decision = json.loads((dest / "b1/decision.json").read_text())
        assert decision["qualified"] == 30 - i
        if last:
            assert decision["supersedes"] == digest(
                json.loads((last / "b1/decision.json").read_text())
            )
        last = dest
        package["revoked"].append(package["batches"][0]["checks"][11 * i]["checksum"])


@pytest.mark.parametrize(
    "fault",
    [
        "cost",
        "missing",
        "shifted",
        "negative",
        "capacity",
        "cash",
        "claimed",
        "no_series",
    ],
)
def test_increment_requires_paired_net_flows(fault):
    first = review(batch())
    data = batch(30, 1, 2)
    portfolio = data["portfolio"]
    day = data["manifest"]["trading_days"][0]
    row = portfolio["after"][day]
    if fault == "cost":
        row["cost"] = 2
        portfolio.pop("net")
    elif fault == "missing":
        portfolio["before"].pop(day)
    elif fault == "shifted":
        portfolio["after"]["2026-02-20"] = portfolio["after"].pop(day)
    elif fault == "negative":
        row["cost"] = -1
    elif fault == "capacity":
        row["capacity"] = 99
    elif fault == "cash":
        row.update(invested=1200, capacity=1300)
    elif fault == "claimed":
        portfolio["net"] = 999
    else:
        portfolio.pop("after")
    decision = review(data, [first])["decision"]
    assert not decision["engineering_pass"]
    if fault == "cost":
        assert decision["portfolio_comparison"]["net"] == 0
        assert "net_increment" in decision["blockers"]


def test_increment_reconstructed_without_claim():
    data = batch()
    data["portfolio"].pop("net")
    result = review(data)["decision"]["portfolio_comparison"]
    assert result["net"] == 1 and result["after"]["cost"] == 1
    assert result["days"] == 12 and result["after"]["peak_utilization"] == 0.1


def test_unmeasured_historical_family_cannot_return_as_a_new_discovery():
    data = batch(size=31)
    data["observations"]["30"] = {}
    initial = review(data)
    assert initial["decision"]["engineering_pass"]
    later = batch(31, 1, 2)
    later["manifest"]["candidates"][0]["mechanism"] = "mechanism30"
    refreeze(later)
    result = review(later, [initial])
    assert not result["decision"]["new"]
    assert result["intake"][0]["outcome"] == "unknown"
    assert "new_target" in result["decision"]["blockers"]


def test_relabeling_the_same_frozen_candidate_cannot_increase_new_count():
    first = review(batch())
    later = batch(0, 1, 2)
    later["manifest"]["candidates"][0].update(
        mechanism="renamed", family="relabelled", object_hash="rehashed"
    )
    refreeze(later)
    result = review(later, [first])
    assert not result["decision"]["new"]
    assert not result["decision"]["engineering_pass"]


@pytest.mark.parametrize("field", ["holdings", "return"])
def test_no_jointly_measurable_exposure_never_qualifies_even_alone(field):
    first = review(batch())
    later = batch(30, 1, 2)
    for point in later["observations"]["30"].values():
        point[field] = [] if field == "holdings" else 0.0
    result = review(later, [first])
    assert result["intake"][0]["outcome"] == "unknown"
    assert not result["decision"]["engineering_pass"]


def test_unknown_representative_does_not_implicitly_transfer_its_seat():
    data = batch(size=31)
    data["manifest"]["candidates"][-1]["family"] = "family0"
    data["observations"]["0"] = {}
    refreeze(data)
    result = review(data)
    assert result["decision"]["qualified"] == 29
    assert result["intake"][-1]["outcome"] == "non_representative"


def test_cross_account_receipt_reuse_blocks_both_claims_even_after_rehash():
    data = batch()
    paper = [x for x in data["checks"] if x["check"] == "paper"]
    paper[1]["evidence"] = dict(paper[0]["evidence"])
    paper[1].pop("checksum")
    paper[1]["checksum"] = digest(paper[1])
    result = review(data)
    assert result["decision"]["qualified"] == 28
    assert all("paper_source_conflict" in r["reasons"] for r in result["intake"][:2])


def test_reuse_of_previous_batch_receipt_cannot_prove_a_fresh_result():
    first = review(batch())
    later = batch(30, 1, 2)
    check = later["checks"][4]
    check["evidence"] = {"source_id": "b1:0:paper"}
    check.pop("checksum")
    check["checksum"] = digest(check)
    result = review(later, [first])
    assert result["decision"]["qualified"] == 0
    assert "paper_source_conflict" in result["intake"][0]["reasons"]


@pytest.mark.parametrize("day", ["2026-01-02", "2026-01-10", "2026-01-11"])
def test_closed_days_cannot_supply_common_samples_or_portfolio_returns(day):
    data = batch()
    points = data["observations"]["0"]
    data["observations"]["0"] = {d: points[d] for d in ("2026-01-05", "2026-01-06")}
    data["observations"]["0"][day] = points["2026-01-07"]
    assert review(data)["intake"][0]["outcome"] == "unknown"
    data = batch()
    data["manifest"]["trading_days"].append(day)
    data["manifest"]["trading_days"].sort()
    for side in ("before", "after"):
        rows = data["portfolio"][side]
        rows[day] = rows["2026-01-06"]
    refreeze(data)
    assert "invalid_portfolio_evidence" in review(data)["decision"]["blockers"]


@pytest.mark.parametrize("day", ["2026-01-05", "2026-01-12", "2026-01-20"])
def test_joint_omission_in_both_portfolios_and_manifest(day):
    data = batch()
    data["manifest"]["trading_days"].remove(day)
    for side in ("before", "after"):
        del data["portfolio"][side][day]
    data["portfolio"].pop("net")
    refreeze(data)
    assert not review(data)["decision"]["engineering_pass"]


def test_duplicate_receipt_same_candidate_in_later_batch():
    first = review(batch())
    later = batch(29, 2, 2)
    record = later["checks"][4]
    record["evidence"] = {"source_id": "b1:29:paper"}
    record.pop("checksum")
    record["checksum"] = digest(record)
    result = review(later, [first])
    assert result["intake"][0]["reasons"] == ["paper_source_conflict"]
    assert result["decision"]["new"] == ["family30"]


def test_append_frozen_batches_then_revoke_and_replay(tmp_path):
    from strategy_factory.cli.review_cohorts import archive

    batches = [batch(), batch(30, 1, 2), batch(31, 1, 3)]
    previous = None
    snapshots = {}
    for n in (1, 2, 3):
        dest = tmp_path / str(n)
        summary = archive(dict(batches=batches[:n], revoked=[]), dest, previous)
        assert summary["engineering_pass"] is (n == 3)
        assert summary["business_accepted"] == 0
        assert "supersedes" not in json.loads(
            (dest / f"b{n}/decision.json").read_text()
        )
        for i in range(1, n):
            path = f"b{i}/decision.json"
            assert json.loads((dest / path).read_text())["supersedes"] == digest(
                json.loads((previous / path).read_text())
            )
        snapshots.update({f: f.read_bytes() for f in dest.rglob("*") if f.is_file()})
        previous = dest
    revoked = [batches[0]["checks"][4]["checksum"]]
    for n in (4, 5):
        dest = tmp_path / str(n)
        summary = archive(dict(batches=batches, revoked=revoked), dest, previous)
        assert not summary["engineering_pass"]
        assert json.loads((dest / "b1/decision.json").read_text())["qualified"] == 29
        for i in (2, 3):
            assert (
                "prior_batch_blocked"
                in json.loads((dest / f"b{i}/decision.json").read_text())["blockers"]
            )
        previous = dest
    assert all(f.read_bytes() == data for f, data in snapshots.items())


@pytest.mark.parametrize("fault", ["rewrite", "skip", "resize", "remove_revocation"])
def test_append_requires_exact_prefix_and_history(tmp_path, fault):
    from strategy_factory.cli.review_cohorts import archive

    batches = [batch(), batch(30, 1, 2), batch(31, 1, 3)]
    first = tmp_path / "first"
    second = tmp_path / "second"
    revoked = [batches[0]["checks"][4]["checksum"]]
    archive(dict(batches=batches[:1], revoked=revoked), first)
    archive(dict(batches=batches[:2], revoked=revoked), second, first)
    previous = second
    if fault == "rewrite":
        batches[0]["portfolio"]["used"] = 1
    elif fault == "skip":
        previous = first
    elif fault == "resize":
        path = second / "summary.json"
        summary = json.loads(path.read_text())
        summary["revision_sizes"] = [2]
        path.write_text(json.dumps(summary))
    else:
        revoked = []
    with pytest.raises(ValueError):
        archive(dict(batches=batches, revoked=revoked), tmp_path / "bad", previous)
    assert not (tmp_path / "bad").exists()


def test_continuity_separates_absence_from_failed_retest_and_retention():
    first = review(batch())
    data = batch(28, 3, 2)
    item = data["checks"][4]
    item.pop("checksum")
    item["result"] = "fail"
    item["checksum"] = digest(item)
    report = review(data, [first])
    groups = {r["group"]: r for r in report["continuity"]}
    assert groups["family0"]["status"] == "not_evaluated"
    assert groups["family0"]["first_qualified_at"] == "2026-01-28T00:00Z"
    assert groups["family28"]["status"] == "failed"
    assert groups["family28"]["reasons"] == ["paper_fail"]
    assert groups["family29"]["status"] == "retained"
    assert groups["family29"]["baseline_batch"] == "b1"
    assert groups["family30"]["status"] == "new"
    assert not groups["family30"]["historically_known"]
    assert groups["family30"]["first_qualified_at"] == "2026-02-28T00:00Z"
    assert report["decision"]["continuity_counts"] == {
        "not_evaluated": 28,
        "failed": 1,
        "retained": 1,
        "new": 1,
    }
    assert report["decision"]["minimum_new"] == 1
    assert report["decision"]["budget"] == 100
    assert report["accepted"][0]["contract_version"] == "contract1"
    assert len(report["accepted"][0]["evidence_checksums"]) == 11


def test_revision_discloses_which_families_lost_credit_and_why(tmp_path):
    from strategy_factory.cli.review_cohorts import archive

    batches = [batch(), batch(29, 2, 2)]
    archive(dict(batches=batches, revoked=[]), tmp_path / "original")
    archive(
        dict(batches=batches, revoked=[batches[0]["checks"][29 * 11 + 8]["checksum"]]),
        tmp_path / "revised",
        tmp_path / "original",
    )
    folder = tmp_path / "revised" / "b1"
    with (folder / "continuity.csv").open() as stream:
        rows = {r["group"]: r for r in csv.DictReader(stream)}
    assert rows["family29"]["status"] == "revoked"
    assert json.loads(rows["family29"]["reasons"]) == ["certificate_revoked"]
    decision = json.loads((folder / "decision.json").read_text())
    assert decision["removed_groups"] == ["family29"]
    assert decision["added_groups"] == []
    second = json.loads((tmp_path / "revised" / "b2" / "decision.json").read_text())
    assert second["first_qualified"] == ["family29"]
    assert second["new"] == ["family30"]
    assert second["continuity_changes"] == {
        "family29": {"from": "retained", "to": "first_qualified"}
    }


def test_unknown_family_is_not_lost_from_continuity():
    data = batch()
    data["observations"]["0"] = {}
    report = review(data)
    assert any(
        r["group"] == "family0" and r["status"] == "unknown"
        for r in report["continuity"]
    )


@pytest.mark.parametrize(
    "field,value",
    [("min_common", 4), ("holding_limit", 0.99), ("correlation_limit", 0.99)],
)
def test_unchanged_rule_name_cannot_hide_different_family_criteria(field, value):
    first = review(batch())
    data = batch(30, 1, 2)
    data["manifest"][field] = value
    refreeze(data)
    result = review(data, [first])["decision"]
    assert "historical_remap_required" in result["blockers"]
    assert not result["new"] and not result["qualified_groups"]
    assert result["engineering_pass"] is False


def test_common_day_count_does_not_inflate_measurable_holding_comparisons():
    data = batch(size=2)
    a, b = data["observations"].values()
    days = list(a)
    # Both have >= 3 invested sessions. Only one such day survives the intersection.
    for day in days[:3]:
        del b[day]
    for day in days[4:]:
        a[day]["holdings"] = []
    report = review(data)
    assert report["intake"][1]["outcome"] == "unknown"
    assert report["comparisons"][0]["common"] == 9
    assert report["comparisons"][0]["left_invested_days"] == 1
    assert report["comparisons"][0]["right_invested_days"] == 9


def test_fully_disjoint_trading_dates_with_observed_cash_are_measurable():
    data = batch(size=2)
    a, b = data["observations"].values()
    for i, day in enumerate(a):
        (a if i % 2 else b)[day]["holdings"] = []
    report = review(data)
    assert report["decision"]["qualified"] == 2
    assert report["comparisons"][0]["overlap"] == 0
