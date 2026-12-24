"""The spend-decision gaps: `build --limit` and force-to-review.

(The third gap, the `promote` gate on a recorded accept-tier precision, is tested in
test_kg_review_fixes.py. Its pass threshold is undecided. See docs/spend-decision.md.)
"""

from __future__ import annotations

from pathlib import Path

import pytest
from kg_fakes import ScriptedProposer, ScriptedSeat
from test_kg_build import CAL, GRADER, Env, good_proposer

from kg import build as kb
from kg import cli
from kg.profile import BuildRefused, census
from kg.store import UnknownBuild

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def env(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path)


def argv(e: Env, *cmd: str) -> list[str]:
    return [
        *cmd,
        "--corpus-root", str(FIXTURES),
        "--db", str(e.store.db_path),
        "--records-dir", str(e.records),
        "--decisions-dir", str(e.decisions),
        "--pack", str(e.pack_path),
    ]  # fmt: skip


def run(env: Env, proposer: object, **kw: object) -> kb.BuildReport:
    return kb.build(
        "pages",
        env.settings,
        proposer,
        ScriptedSeat(),
        env.store,
        pack=env.pack,
        pack_path=env.pack_path,
        dry_run=False,
        records_dir=env.records,
        build_id="b1",
        **kw,  # type: ignore[arg-type]
    )


# -- --limit ----------------------------------------------------------------------------


def test_limit_builds_only_the_first_n_pages_in_corpus_order(env: Env) -> None:
    proposer = good_proposer()
    r = run(env, proposer, limit=2)
    assert r.pages_total == 2 and r.limit == 2
    # sorted order: the third page (normal.md) is never sent to the model
    assert proposer.calls == ["pages/empty.md", "pages/injected.md"]
    assert r.candidates_proposed == 1


def test_limit_estimate_covers_only_the_limited_pages(env: Env) -> None:
    full = kb.build(
        "pages", env.settings, good_proposer(), ScriptedSeat(), None,
        pack=env.pack, pack_path=env.pack_path, dry_run=True, build_id="full",
    )  # fmt: skip
    one = kb.build(
        "pages", env.settings, good_proposer(), ScriptedSeat(), None,
        pack=env.pack, pack_path=env.pack_path, dry_run=True, build_id="one", limit=1,
    )  # fmt: skip
    assert full.pages_total == 3 and one.pages_total == 1
    assert one.estimate_usd < full.estimate_usd


@pytest.mark.parametrize("bad", [0, -1])
def test_limit_below_one_is_refused_before_any_call(env: Env, bad: int) -> None:
    proposer = good_proposer()
    with pytest.raises(BuildRefused, match="limit"):
        run(env, proposer, limit=bad)
    assert proposer.calls == []
    with pytest.raises(UnknownBuild):  # nothing was opened
        env.store.stats("b1")


def test_a_limited_build_stores_the_hash_of_its_own_pages(env: Env) -> None:
    full = census(FIXTURES, "pages").profile_hash
    r = run(env, good_proposer(), limit=2)
    assert r.profile_hash != full
    assert env.store.stats("b1").profile_hash == r.profile_hash


def test_a_limit_covering_every_page_keeps_the_full_hash(env: Env) -> None:
    r = run(env, good_proposer(), limit=3)
    assert r.profile_hash == census(FIXTURES, "pages").profile_hash


def test_a_limited_build_is_never_promotable(env: Env) -> None:
    r = run(env, good_proposer(), limit=2)
    assert not r.promotable
    assert any("limit" in why for why in r.reasons)
    with pytest.raises(BuildRefused, match="limit"):
        kb.promote(env.store, "b1", records_dir=env.records, decisions_dir=env.decisions)


def test_default_build_is_unchanged_without_limit(env: Env) -> None:
    r = run(env, good_proposer())
    assert r.pages_total == 3 and r.limit is None
    assert r.promotable, r.reasons


def test_cli_limit_flag_reaches_the_build(
    env: Env, clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("KG_LIVE", "1")
    code = cli.main(
        [*argv(env, "build", "pages"), "--limit", "1"],
        proposer=good_proposer(),
        seat=ScriptedSeat(),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "1 profiled" in out
    assert "LIMITED: first 1 page(s) of the domain only" in out


def test_cli_limit_dry_run_reports_the_limited_count(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([*argv(env, "build", "pages"), "--dry-run", "--limit", "2"]) == 0
    assert "2 profiled" in capsys.readouterr().out


def test_cli_limit_zero_refuses(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main([*argv(env, "build", "pages"), "--dry-run", "--limit", "0"])
    assert code == cli.EXIT_REFUSED
    assert "limit" in capsys.readouterr().err


# -- force-to-review --------------------------------------------------------------------


def test_force_review_routes_every_verdict_to_review_and_serves_nothing(env: Env) -> None:
    r = run(env, good_proposer(), force_review=True)
    assert r.force_review is True
    assert r.verdicts == 2
    assert r.tiers == {"accept": 0, "review": 2, "reject": 0}
    assert env.store.stats("b1").triples == {"review": 2}


def test_force_review_does_not_halt_on_the_band_rate(env: Env) -> None:
    # Everything in review is band rate 1.0, far over the 0.40 halt: that is the point.
    r = run(env, good_proposer(), force_review=True)
    assert r.status == "complete" and r.halted_reason is None
    assert r.band_rate == 1.0


def test_default_routing_is_unchanged_without_force_review(env: Env) -> None:
    r = run(env, good_proposer())
    assert r.force_review is False
    assert r.tiers["accept"] == 2 and r.tiers["review"] == 0


def test_force_review_build_does_not_promote_until_a_human_accepts(env: Env) -> None:
    r = run(env, good_proposer(), force_review=True)
    assert not r.promotable and any("force" in why for why in r.reasons)
    with pytest.raises(BuildRefused, match=r"zero accepted|force"):
        kb.promote(env.store, "b1", records_dir=env.records, decisions_dir=env.decisions)
    assert env.store.stats("b1").status == "complete"


def test_force_review_build_promotes_once_review_accepts(env: Env, tmp_path: Path) -> None:
    import json

    from kg.route import apply_decisions

    run(env, good_proposer(), force_review=True)
    rows = env.store.triples("b1")
    path = tmp_path / "decisions.jsonl"
    path.write_text(
        "\n".join(json.dumps({"key": list(_key(r)), "decision": "accept"}) for r in rows),
        encoding="utf-8",
    )
    assert apply_decisions(env.store, "b1", path) == len(rows)
    kb.promote(env.store, "b1", records_dir=env.records, decisions_dir=env.decisions)
    assert env.store.stats("b1").status == "promoted"


def _key(row: object) -> object:
    return row.triple.key  # type: ignore[attr-defined]


def test_cli_force_review_flag(
    env: Env, clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("KG_LIVE", "1")
    code = cli.main(
        [*argv(env, "build", "pages"), "--force-review"],
        proposer=good_proposer(),
        seat=ScriptedSeat(),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "accept 0, review 2, reject 0" in out
    assert "force-to-review" in out


def test_cli_force_review_does_not_lift_the_live_guard(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main([*argv(env, "build", "pages"), "--force-review"])
    assert code == cli.EXIT_REFUSED
    assert "KG_LIVE=1" in capsys.readouterr().err


_ = (CAL, GRADER, ScriptedProposer)
