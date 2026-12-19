"""Unit tests for portal.wrapped (card building and formatting)."""

import wrapped  # imported directly from portal/ via conftest.py sys.path

META = {"year": 2026, "coverage": {"condor": {"through": "2026-11-30"}}}
FACILITY = {
    "active_users": 544,
    "condor_jobs": 12879749,
    "condor_core_hours": 16994241,
    "ssh_hours": 177474,
    "jupyter_launches": 7169,
    "data_bytes": 1.08e15,
    "active_institutions": 161,
    "new_users_this_year": 222,
    "busiest_condor_day": {"date": "2026-07-31", "jobs": 186080},
    "condor_jobs_by_month": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 0],
}


def profile(**kw):
    base = {
        "unix_name": "sam",
        "name": "Sam Example",
        "institution": "Somewhere",
        "join_date": "2023-07-19",
        "joined_this_year": False,
    }
    return {**base, **kw}


def batch_user():
    by_hour = [0] * 24
    by_hour[14] = 900
    return {
        "profile": profile(),
        "has_activity": True,
        "condor": {
            "jobs": 1000,
            "succeeded": 800,
            "failed": 100,
            "removed": 100,
            "failure_rate": 0.111,
            "core_hours": 5000.0,
            "cpu_efficiency": 0.8,
            "gpu_hours": 0.0,
            "longest_job_hours": 12.5,
            "by_month": [0, 0, 100, 0, 0, 900, 0, 0, 0, 0, 0, 0],
            "by_hour": by_hour,
            "by_dow": [1000, 0, 0, 0, 0, 0, 0],
            "peak_hour": 14,
            "peak_dow": 0,
            "weekend_fraction": 0.0,
            "active_days": 4,
            "longest_streak_days": 2,
            "busiest_day": {"date": "2026-06-23", "count": 900},
            "biggest_single_submit": 500,
            "distinct_worker_nodes": 40,
            "avg_queue_wait_minutes": 12.0,
            "top_failure_exit_codes": [{"code": 1, "jobs": 100}],
        },
        "fun": {
            "seconds_between_jobs": 28857.6,
            "cores_running_nonstop": 0.62,
            "single_core_start_year": 2025,
            "roundtrip_flights_to_cern": 227,
            "physics_phds_back_to_back": 0.1,
            "facility_share_percent": 0.03,
            "success_significance_sigma": 1.6,
        },
        "ranks": {
            "jobs": {"rank": 180, "of": 324, "top_percent": 56, "show": "percent"},
            "core_hours": {"rank": 7, "of": 308, "top_percent": 3, "show": "rank"},
        },
        "badges": [
            {"id": "explorer", "title": "Explorer", "why": "Kicked the tires this year"}
        ],
    }


def ids(cards):
    return [c["id"] for c in cards]


class TestFormatting:
    def test_num_groups_thousands(self):
        assert wrapped.num(1234567) == "1,234,567"

    def test_short_names_large_numbers(self):
        assert wrapped.short(12879749) == "12.9 million"
        assert wrapped.short(4.3e16) == "4.3×10¹⁶"
        assert wrapped.short(742) == "742"

    def test_size_picks_a_unit(self):
        assert wrapped.size(2.6e12) == "2.6 TB"
        assert wrapped.size(123456) == "123 kB"

    def test_counted_word_agrees_with_the_count(self):
        assert wrapped.counted(1, "minute") == "minute"
        assert wrapped.counted(2, "minute") == "minutes"
        assert wrapped.counted(1, "launch", "launches") == "launch"

    def test_hour_label(self):
        assert wrapped.hour_label(0) == "12 am"
        assert wrapped.hour_label(15) == "3 pm"

    def test_day(self):
        assert wrapped.day("2026-10-19") == "October 19"


class TestRankPhrase:
    def test_exact_rank_near_the_top(self):
        text = wrapped.rank_phrase(
            {"rank": 7, "of": 308, "top_percent": 3, "show": "rank"}, "batch users"
        )
        assert "#7" in text and "308" in text

    def test_percentile_further_down(self):
        text = wrapped.rank_phrase(
            {"rank": 180, "of": 324, "top_percent": 56, "show": "percent"},
            "batch users",
        )
        assert "56%" in text and "#180" not in text
        assert text.startswith("Top ")

    def test_missing_rank_says_nothing(self):
        assert wrapped.rank_phrase(None, "batch users") is None


class TestBuildCards:
    def test_batch_user_gets_batch_cards_in_order(self):
        cards = wrapped.build_cards(batch_user(), FACILITY, META)
        assert ids(cards)[:4] == ["intro", "jobs", "core-hours", "outcome"]
        assert ids(cards)[-1] == "facility"

    def test_missing_blocks_produce_no_cards(self):
        cards = wrapped.build_cards(batch_user(), FACILITY, META)
        for absent in (
            "hardware",
            "interactive",
            "services",
            "disk",
            "chocolate",
            "lhc",
        ):
            assert absent not in ids(cards)

    def test_inactive_user_gets_intro_and_facility_only(self):
        me = {"profile": profile(), "has_activity": False, "badges": []}
        cards = wrapped.build_cards(me, FACILITY, META)
        assert ids(cards) == ["intro", "facility"]
        assert "quiet" in cards[0]["headline"]

    def test_batch_cards_state_their_coverage(self):
        cards = {c["id"]: c for c in wrapped.build_cards(batch_user(), FACILITY, META)}
        assert "Jan–Nov" in cards["jobs"]["label"]
        assert "Jan–Nov 2026" in cards["jobs"]["source"]
        assert any("lower bound" in item for item in cards["jobs"]["how"])

    def test_every_card_names_a_source_and_can_be_shared(self):
        for card in wrapped.build_cards(batch_user(), FACILITY, META):
            assert card["source"], card["id"]
            assert card["share_text"].endswith("(AF Wrapped 2026)")
            assert str(card["share_svg"]).startswith("<svg") and str(
                card["share_svg"]
            ).endswith("</svg>")

    def test_sources_do_not_name_internal_systems(self):
        for card in wrapped.build_cards(batch_user(), FACILITY, META):
            text = (card["source"] + " ".join(card["how"])).lower()
            for internal in (
                "elasticsearch",
                "graphite",
                "af_condor",
                "thanos",
                "ipmi",
                "kubectl",
            ):
                assert internal not in text, (card["id"], internal)

    def test_high_failure_rate_changes_the_headline(self):
        me = batch_user()
        me["condor"].update(succeeded=300, failed=700, failure_rate=0.7)
        cards = {c["id"]: c for c in wrapped.build_cards(me, FACILITY, META)}
        assert (
            "70%" in cards["outcome"]["headline"]
            and "failed" in cards["outcome"]["headline"]
        )

    def test_user_supplied_text_is_escaped(self):
        me = batch_user()
        me["profile"]["name"] = "<script>alert(1)</script> Smith"
        cards = wrapped.build_cards(me, FACILITY, META)
        assert "<script>" not in str(cards[0]["headline"])
        assert "<script>" not in str(cards[0]["share_svg"])
        assert "&lt;script&gt;" in str(cards[0]["headline"])

    def test_figures_are_svg(self):
        cards = {c["id"]: c for c in wrapped.build_cards(batch_user(), FACILITY, META)}
        assert str(cards["jobs"]["figure"]).startswith("<svg")
        assert str(cards["intro"]["figure"]).startswith("<svg")


class TestServicesCard:
    def _user(self, **blocks):
        me = batch_user()
        me.update(blocks)
        return {c["id"]: c for c in wrapped.build_cards(me, FACILITY, META)}["services"]

    def test_a_trivial_servicex_record_does_not_lead(self):
        card = self._user(
            servicex={
                "requests": 5,
                "events": 3,
                "distinct_dids": 2,
                "input_bytes": 3.2e9,
                "output_bytes": 412345,
            },
            mcp={
                "tool_calls": 4321,
                "distinct_tools": 40,
                "top_tools": [{"tool": "example_tool", "calls": 500}],
            },
        )
        assert "4,321" in card["headline"] and "tool calls" in card["headline"]
        assert not any("skim factor" in line for line in card["lines"])

    def test_heavy_servicex_use_leads(self):
        card = self._user(
            servicex={"requests": 1000, "events": 2_000_000_000, "distinct_dids": 100},
            mcp={"tool_calls": 12, "distinct_tools": 3, "top_tools": []},
        )
        assert "ServiceX delivered" in card["headline"]

    def test_reana_leading_still_says_since_march(self):
        # REANA covers part of the year, so its card must say so even when
        # REANA is the headline.
        card = self._user(reana={"workflows": 7, "run_hours": 12})
        assert "REANA" in card["headline"]
        assert any("since March" in line for line in card["lines"])

    def test_singular_counts_read_naturally(self):
        card = self._user(servicex={"requests": 1, "events": 1, "distinct_dids": 1})
        assert "1 event." in card["headline"].striptags()
        assert "1 transform request over 1 dataset" in card["lines"][0].striptags()


class TestLoad:
    def test_reloads_when_the_file_changes(self, tmp_path):
        import json
        import os

        path = tmp_path / "w.json"
        path.write_text(json.dumps({"v": 1}))
        assert wrapped.load(str(path))["v"] == 1
        path.write_text(json.dumps({"v": 2}))
        os.utime(path, (1, 2_000_000_000))
        assert wrapped.load(str(path))["v"] == 2
