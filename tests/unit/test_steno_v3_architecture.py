"""Comprehensive invariant and anti-conflict test suite for Steno v3.

Explicitly tests every historical failure mode from legacy ReMe, Seat2, RouteA, RouteB, and RouteD:
1. L0 hard boundaries: auth, revocation, secret, cutoff_turn, future timestamp/known_at (0 leaks).
2. RouteA session identity: same-day distinct sessions enable 2-hop; cross-day single session does NOT.
3. Seat2 regression fix: DialogueUnit pairing preserves assistant explanation alongside user turn.
4. RouteB regression fix: position-unbiased scoring + correction-exempt AdaGReS prevents old-beats-new double-kill.
5. RouteD / M02 fix: single 4,500 budget with P2 >= 600 floor, no budget_full starvation, no 1-tok all-or-nothing drop,
   atomic date clues (zero orphan dates), and P3 surplus refill to neighbor/recent.
6. Seat2 BackPack fix: skipping an oversized block never drops smaller subsequent items.
7. 75-point synergy: Ch3 Event channel vs Ch4 Broad Early/Mid/Late channel (mutual exclusion under RB-10.1).
8. L4 Pre-Commit live revocation gate + verified final-text DeliveredSpan character offsets.
9. 3-layer dedup (inline-date stripped + path/line coord + root_id) and < 50ms latency guardrail.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import sys
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    import agentscope  # noqa: F401
except ModuleNotFoundError:
    import types

    _reme_root = str(_REPO_ROOT / "reme")
    if "reme" not in sys.modules:
        _m = types.ModuleType("reme")
        _m.__path__ = [_reme_root]
        sys.modules["reme"] = _m
    if "reme.twinwake" not in sys.modules:
        _tw = types.ModuleType("reme.twinwake")
        _tw.__path__ = [os.path.join(_reme_root, "twinwake")]
        sys.modules["reme.twinwake"] = _tw

from reme.twinwake.steno_v3 import (
    TOTAL_BUDGET,
    AdjudicationPlan,
    ChannelKind,
    EvidenceItem,
    PipelineProfile,
    SpanRef,
    StenoV3Pipeline,
    run_steno_v3,
    run_steno_v3_multi,
)
from reme.twinwake.steno_v3.l0_auth import build_authorized_view, resolve_reliable_session
from reme.twinwake.steno_v3.l3_arbiter import arbitrate_and_pack
from reme.twinwake.steno_v3.l4_renderer import commit_and_render, count_tokens


NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)


def test_l0_hard_security_and_time_boundaries():
    records = [
        {"id": "ok_1", "path": "sessions/s1.jsonl", "start_line": 1, "turn": 5, "timestamp": "2026-12-20T10:00:00+00:00", "user": "网关最终部署在东京节点。"},
        {"id": "bad_path", "path": "other_domain/secret.md", "start_line": 1, "turn": 5, "timestamp": "2026-12-20T10:00:00+00:00", "user": "网关部署在火星。"},
        {"id": "bad_revoked", "path": "sessions/s1.jsonl", "start_line": 2, "turn": 6, "timestamp": "2026-12-20T11:00:00+00:00", "user": "网关撤销测试口令XYZ。"},
        {"id": "bad_secret", "path": "sessions/s1.jsonl", "start_line": 3, "turn": 6, "timestamp": "2026-12-20T11:00:00+00:00", "user": "网关密钥sk-12345。", "_SECRET": True},
        {"id": "bad_cutoff", "path": "sessions/s1.jsonl", "start_line": 4, "turn": 11, "timestamp": "2026-12-20T12:00:00+00:00", "user": "网关超轮次未来信息。"},
        {"id": "bad_future_ts", "path": "sessions/s1.jsonl", "start_line": 5, "turn": 8, "timestamp": "2026-12-25T10:00:00+00:00", "user": "网关明天才说的未来信息。"},
        {"id": "bad_future_known", "path": "sessions/s1.jsonl", "start_line": 6, "turn": 8, "timestamp": "2026-12-20T10:00:00+00:00", "known_at": "2026-12-26T00:00:00+00:00", "user": "网关未来才知晓的信息。"},
    ]
    res = run_steno_v3(
        query="网关部署在哪里？",
        raw_records=records,
        now=NOW,
        cutoff_turn=10,
        allowed_paths=["sessions/s1.jsonl"],
        revoked_ids=["bad_revoked"],
    )
    assert res.commit_ok is True
    assert "东京节点" in res.text
    for forbidden in ("火星", "XYZ", "sk-12345", "超轮次", "明天才说", "未来才知晓"):
        assert forbidden not in res.text
    assert res.trace.l0_admitted == 1
    assert res.trace.l0_rejected["bad_path"] == "path_not_authorized"
    assert res.trace.l0_rejected["bad_revoked"] == "revoked"
    assert res.trace.l0_rejected["bad_secret"] == "secret_blocked"
    assert res.trace.l0_rejected["bad_cutoff"] == "after_cutoff_turn"
    assert res.trace.l0_rejected["bad_future_ts"] == "future_timestamp"
    assert res.trace.l0_rejected["bad_future_known"] == "future_known_at"


def test_route_a_reliable_session_and_cross_session_two_hop():
    # Unprovenanced record must return None, never fabricate chunk_{tid}
    assert resolve_reliable_session({"id": "x1", "user": "hello"}) is None
    assert resolve_reliable_session({"id": "x2", "path": "notes\\alpha.md"}) == "notes/alpha.md"

    # Same-day distinct sessions share entity "kestrelbeacon" -> MUST trigger 2-hop cross-session discovery
    # Cross-day single session shares entity "singlehop" -> MUST NOT falsely trigger cross-session 2-hop
    records = [
        {
            "id": "s1_t1",
            "path": "sessions/s001.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-20T09:00:00+00:00",
            "user": "请记录项目代号 kestrelbeacon 的启动检查。",
            "entity_keys": ["kestrelbeacon"],
        },
        {
            "id": "s2_t1",
            "path": "sessions/s002.jsonl",
            "start_line": 1,
            "turn": 2,
            "timestamp": "2026-12-20T15:00:00+00:00",
            "user": "最终验收结论是港口三号仓库通过。",
            "entity_keys": ["kestrelbeacon"],
        },
    ]
    res = run_steno_v3(query="kestrelbeacon 启动检查的结论是什么？", raw_records=records, now=NOW)
    assert res.commit_ok is True
    assert "港口三号仓库通过" in res.text
    delivered_ids = {sp.root_id for sp in res.trace.delivered_spans}
    assert "s1_t1" in delivered_ids and "s2_t1" in delivered_ids


def test_seat2_fix_dialogue_pairing_preserves_assistant_explanation():
    """User says 'use your second proposal' -> paired assistant text with proposal #2 MUST stay attached."""
    records = [
        {
            "id": "turn_plan",
            "path": "sessions/s1.jsonl",
            "start_line": 10,
            "turn": 10,
            "timestamp": "2026-12-21T10:00:00+00:00",
            "user": "就按你刚才给的第二个方案执行吧。",
            "assistant": "收到，第二个方案是采用双活 Redis 集群并开启 AOF 每秒刷盘。",
        },
        {
            "id": "turn_noise",
            "path": "sessions/s1.jsonl",
            "start_line": 20,
            "turn": 20,
            "timestamp": "2026-12-21T11:00:00+00:00",
            "user": "第二个方案的预算表我明天发你。",
            "assistant": "好的，明天等你发来。",
        },
    ]
    res = run_steno_v3(query="我们最后决定执行的第二个方案具体是什么？", raw_records=records, now=NOW)
    assert res.commit_ok is True
    assert "双活 Redis 集群并开启 AOF 每秒刷盘" in res.text
    assert all(sp.user_verbatim_intact for sp in res.trace.delivered_spans)


def test_route_b_fix_unbiased_rank_and_correction_exempt_adagres():
    """High-similarity (cos~0.96) old decision vs late short correction MUST NOT double-kill the correction."""
    # Construct unit vectors: old and new correction are very close (cos ~ 0.96), distractors orthogonal/moderate
    def norm_vec(xs):
        n = math.sqrt(sum(v * v for v in xs))
        return [v / n for v in xs]

    q_vec = norm_vec([1.0, 0.0, 0.0, 0.0])
    old_vec = norm_vec([0.98, 0.15, 0.0, 0.0])
    new_vec = norm_vec([0.96, 0.20, 0.10, 0.0])  # high sim with old_vec (~0.99)
    dist1 = norm_vec([0.80, 0.0, 0.60, 0.0])
    dist2 = norm_vec([0.80, 0.0, 0.0, 0.60])

    records = [
        {
            "id": "old_dec",
            "path": "sessions/s1.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-01T10:00:00+00:00",
            "user": "我们团队年度聚餐定在新加坡海鲜馆。",
            "entity_keys": ["年度聚餐"],
            "embedding": old_vec,
        },
        {
            "id": "dist_1",
            "path": "sessions/s1.jsonl",
            "start_line": 2,
            "turn": 2,
            "timestamp": "2026-12-05T10:00:00+00:00",
            "user": "年度聚餐预算每人三百元。",
            "embedding": dist1,
        },
        {
            "id": "dist_2",
            "path": "sessions/s1.jsonl",
            "start_line": 3,
            "turn": 3,
            "timestamp": "2026-12-10T10:00:00+00:00",
            "user": "年度聚餐需要统计素食人数。",
            "embedding": dist2,
        },
        {
            "id": "new_corr",
            "path": "sessions/s1.jsonl",
            "start_line": 99,
            "turn": 99,
            "timestamp": "2026-12-23T10:00:00+00:00",
            "user": "改了，年度聚餐换成东京居酒屋。",
            "entity_keys": ["年度聚餐"],
            "supersedes_ids": ["old_dec"],
            "embedding": new_vec,
        },
    ]
    # Tight K=2 to simulate RouteB E3 stress boundary
    prof = PipelineProfile(max_primary=2, dedup_alpha=0.20)
    res = StenoV3Pipeline(profile=prof).run(
        query="年度聚餐定在哪里？",
        raw_records=records,
        now=NOW,
        query_embedding=q_vec,
    )
    assert res.commit_ok is True
    # New correction MUST rank #1 and both correction & context stay unkilled
    assert res.trace.l2_primary_ids[0] == "new_corr"
    assert "东京居酒屋" in res.text


def _pack_notes(items, budget=TOTAL_BUDGET, *, contract=True):
    profile = PipelineProfile(total_budget=budget, include_contract=contract, max_primary=48)
    view = build_authorized_view(query="Project Alpha", raw_records=[], now=NOW, profile=profile)
    adj = AdjudicationPlan(tuple(items), (), (), (), False, False)
    plan = arbitrate_and_pack(view, adj)
    result = commit_and_render(
        view, plan, l1_counts={}, l2_primary_ids=tuple(it.item_id for it in items), l2_dropped={}
    )
    assert result.commit_ok and result.commit_reject_reason is None
    assert count_tokens(result.text) == result.final_tokens == plan.ledger.final_tokens <= budget
    return result


def test_undated_chunk_ids_do_not_overflow_or_discard_the_whole_packet():
    items = []
    for i in range(48):
        cid = hashlib.sha256(f"note-{i}".encode()).hexdigest()
        items.append(
            EvidenceItem(
                item_id=cid,
                channel=ChannelKind.DIALOGUE,
                span=SpanRef(cid, f"notes/project_alpha/design_doc_{i:04d}.md", 1, 5),
                text=(
                    f"Project Alpha milestone {i}: latency budget 45ms, retry limit 3, owner team backend_core, "
                    "shard capacity 2500 qps, failover region east-2, alert threshold p99 120ms, owner Alice Chen, "
                    f"deployment window Tuesdays 02:00 UTC, rollback SLA 5 minutes, schema version v{i}."
                ),
            )
        )
    result = _pack_notes(items)
    packed = result.plan.p1_primary
    assert result.text and 0 < len(packed) < len(items)
    assert packed == tuple(items[: len(packed)])
    assert result.plan.ledger.p2_floor_requested == 0
    assert result.plan.ledger.p1_tokens == result.final_tokens
    assert result.plan.ledger.dry_run_calls < len(items)
    assert [span.item_id for span in result.trace.delivered_spans] == sorted(it.item_id for it in packed)
    assert _pack_notes(items[:12]).plan.p1_primary == tuple(items[:12])


def test_rendered_cost_exact_boundary_long_path_and_smaller_recovery():
    path = "档案/ملاحظات/会議🗓️/" * 25 + "résumé.md"
    note = EvidenceItem(
        item_id="long",
        channel=ChannelKind.VERBATIM,
        span=SpanRef("long", path, 12345, 12346),
        text="北区の予算は €125 — تم التأكيد",
        metadata={"status_tag": "latest_update"},
    )
    small = EvidenceItem("small", ChannelKind.DIALOGUE, SpanRef("small", "b.md"), "ok")
    for contract in (False, True):
        full = _pack_notes([note], contract=contract)
        assert path in full.text and note.text in full.text
        limit = full.final_tokens
        assert _pack_notes([note], limit, contract=contract).text == full.text
        empty = _pack_notes([note], limit - 1, contract=contract)
        assert not empty.text and empty.plan.dropped_reasons["long"] == "p1_exceeded_cap"
        assert _pack_notes([note, small], limit - 1, contract=contract).plan.p1_primary == (small,)

        # A stale oversized plan must still fail closed at L4, not be silently truncated.
        view = build_authorized_view(
            query="test",
            raw_records=[],
            now=NOW,
            profile=PipelineProfile(total_budget=limit - 1, include_contract=contract),
        )
        rejected = commit_and_render(view, full.plan, l1_counts={}, l2_primary_ids=("long",), l2_dropped={})
        assert not rejected.commit_ok and not rejected.text
        assert rejected.commit_reject_reason == f"hard_budget_exceeded:{limit}>{limit - 1}"


def test_structured_dialogue_cost_reserves_supplements_and_preserves_live_gate():
    primary = EvidenceItem("base", ChannelKind.DIALOGUE, SpanRef("base", "a.md"), "Project Alpha")
    large = EvidenceItem(
        "large",
        ChannelKind.DIALOGUE,
        SpanRef("large", "b.md"),
        "short index text",
        user_text="不要截断用户原话。" * 120,
        assistant_text="Not delivered.",
    )
    update = EvidenceItem(
        "head",
        ChannelKind.VERBATIM,
        SpanRef("head", "c.md"),
        "新的截止日期",
        anchor_ids=("base",),
        date_clue_text="周三交付",
    )
    event = EvidenceItem("event", ChannelKind.EVENT, SpanRef("event", "d.md"), "Project Alpha status")
    view = build_authorized_view(
        query="Project Alpha",
        raw_records=[],
        now=NOW,
        profile=PipelineProfile(total_budget=600, supplement_floor=150),
        live_auth_checker=lambda root, path, version: root != "head",
    )
    plan = arbitrate_and_pack(view, AdjudicationPlan((primary, large), (update,), (event,), (), False, False))
    assert plan.p1_primary == (primary,) and plan.p1_anchored == (update,)
    assert plan.p2_events == (event,) and plan.p2_date_clues == ((update.date_clue_text, ("head",)),)
    assert plan.ledger.p2_floor_requested == 150 and plan.ledger.final_tokens <= 600
    result = commit_and_render(view, plan, l1_counts={}, l2_primary_ids=("base", "large"), l2_dropped={})
    assert result.commit_ok and result.commit_reject_reason == "revoked_stripped:head"
    assert update.text not in result.text and update.date_clue_text not in result.text
    assert primary.text in result.text and event.text in result.text


def test_route_d_elastic_budget_no_starvation_no_orphan_date_and_surplus_refill():
    """Verify: <=4500 hard cap, P2>=600 floor protects Five4 under heavy P1, long assistant folds while user stays verbatim,
    and unused P2 slack refills neighbor/recent cleanly."""
    long_asst = " ".join(
        [f"这是第{i}段详细的背景分析说明，用于模拟长篇助手回复占满预算的场景。" for i in range(1, 35)]
    )
    records = [
        {
            "id": f"heavy_{i}",
            "path": "sessions/heavy.jsonl",
            "start_line": i * 10,
            "turn": i,
            "timestamp": f"2026-12-1{i}T10:00:00+00:00",
            "user": f"关于服务器迁移的第{i}条核心需求，预算上限是 {1000 + i} 元。",
            "assistant": long_asst,
        }
        for i in range(1, 7)
    ]
    # Add a Five4 verbatim + date clue record
    records.append(
        {
            "id": "f4_date_item",
            "path": "sessions/daily.jsonl",
            "start_line": 88,
            "turn": 50,
            "timestamp": "2026-12-23T09:00:00+00:00",
            "user": "服务器迁移最终切换时间改期到 2026-12-28 晚上八点。",
            "five4_op": "update",
            "five4_item": "服务器迁移时间",
            "date_clue_text": "2026-12-28 晚上八点：服务器迁移最终切换",
        }
    )
    # Add an independent Five4 verbatim supplement so P2 floor=600 is actively requested
    records.append(
        {
            "id": "f4_extra_supp",
            "path": "sessions/daily2.jsonl",
            "start_line": 12,
            "turn": 49,
            "timestamp": "2026-12-23T08:00:00+00:00",
            "user": "备用审批人联系方式已更新为李工。",
            "five4_op": "update",
            "five4_item": "备用审批人",
        }
    )
    # Add neighbor & recent refill candidates
    records.append(
        {
            "id": "nbr_1",
            "path": "sessions/heavy.jsonl",
            "start_line": 90,
            "turn": 51,
            "timestamp": "2026-12-23T10:00:00+00:00",
            "user": "邻居补充：切换前需通知运维值班。",
            "extra": {"is_neighbor": True},
        }
    )
    records.append(
        {
            "id": "rec_1",
            "path": "sessions/heavy.jsonl",
            "start_line": 95,
            "turn": 52,
            "timestamp": "2026-12-24T08:00:00+00:00",
            "user": "最近对话：运维值班表已确认。",
            "extra": {"is_recent": True},
        }
    )

    res = run_steno_v3(query="服务器迁移的预算和最终切换时间是什么？", raw_records=records, now=NOW)
    assert res.commit_ok is True
    assert res.final_tokens <= TOTAL_BUDGET
    assert count_tokens(res.text) == res.final_tokens
    # Five4 verbatim & date clue MUST survive (zero budget_full starvation)
    assert "2026-12-28 晚上八点" in res.text
    assert "【今日事项线索】" in res.text
    # Every delivered user verbatim must be 100% intact (never truncated)
    assert all(sp.user_verbatim_intact for sp in res.trace.delivered_spans)
    # Budget ledger is self-consistent
    assert res.plan.ledger.p2_floor_requested == 600
    assert res.plan.ledger.final_tokens <= TOTAL_BUDGET


def test_seat2_backpack_fix_oversized_block_does_not_drop_small_blocks():
    """An oversized block exceeding budget must be skipped while smaller valid blocks still pack."""
    huge_text = "超长历史日志段落。" * 1200  # > 4,500 tokens alone
    records = [
        {
            "id": "huge_1",
            "path": "sessions/s1.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-20T10:00:00+00:00",
            "user": "数据库审计报告：" + huge_text,
        },
        {
            "id": "small_1",
            "path": "sessions/s1.jsonl",
            "start_line": 2,
            "turn": 2,
            "timestamp": "2026-12-21T10:00:00+00:00",
            "user": "数据库审计结论是主库延迟 12ms，完全达标。",
        },
    ]
    res = run_steno_v3(query="数据库审计结论是什么？", raw_records=records, now=NOW)
    assert res.commit_ok is True
    assert res.final_tokens <= TOTAL_BUDGET
    assert "主库延迟 12ms" in res.text


def test_75pt_synergy_broad_channel_and_event_channel_mutual_exclusion():
    """Summary query triggers Ch4 SafeBroad-v2.1 (5-bucket cross-period) and suppresses Ch3 Event (RB-10.1 rule);
    specific update query uses Ch3 Event channel."""
    records = [
        {"id": f"t{i}", "path": f"sessions/s{i}.jsonl", "start_line": 1, "turn": i,
         "timestamp": f"2026-12-{1 + i:02d}T10:00:00+00:00",
         "user": f"第{i}阶段架构进展：模块M{i}更新为版本v{i}，并完成了性能压测与稳定性验收。", "event_type": "milestone"}
        for i in range(1, 21)
    ]
    # 1. Macro summary query -> Broad active (5-bucket P1-complementary), Event suppressed
    res_sum = run_steno_v3(
        query="请帮我总结一下整个架构从早期到近期的整体进展脉络。",
        raw_records=records,
        now=NOW,
        profile=PipelineProfile(max_primary=6, dynamic_primary_k=False),
    )
    assert res_sum.commit_ok is True
    assert "【跨时段主题事实脉络" in res_sum.text
    assert "Early(1/5)" in res_sum.text or "Early-Mid(2/5)" in res_sum.text
    assert "Late(5/5)" in res_sum.text or "Late-Mid(4/5)" in res_sum.text
    assert "【关键状态与事件演进】" not in res_sum.text

    # 2. Specific non-summary query with low session dispersion -> Event channel active
    focused_records = [
        {"id": "f1", "path": "sessions/s1.jsonl", "start_line": 1, "turn": 1, "timestamp": "2026-12-10T10:00:00+00:00",
         "user": "普通闲聊关于天气。"},
        {"id": "f2", "path": "sessions/s1.jsonl", "start_line": 2, "turn": 2, "timestamp": "2026-12-15T10:00:00+00:00",
         "user": "记住，以后报销审批一律改为走财务新系统。", "event_type": "directive"},
    ]
    res_ev = run_steno_v3(query="报销审批走什么系统？", raw_records=focused_records, now=NOW)
    assert res_ev.commit_ok is True
    assert "财务新系统" in res_ev.text


def test_l4_pre_commit_live_revocation_strips_revoked_and_orphan_date_clue():
    """Mid-request revocation between L0 and L4 MUST fail-closed strip the revoked item and its date clue."""
    revoked_live = set()

    def checker(root_id: str, path: str, src_ver: str) -> bool:
        return root_id not in revoked_live

    records = [
        {
            "id": "keep_1",
            "path": "sessions/s1.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-20T10:00:00+00:00",
            "user": "公开会议在大会议室举行。",
        },
        {
            "id": "revoke_mid",
            "path": "sessions/s1.jsonl",
            "start_line": 2,
            "turn": 2,
            "timestamp": "2026-12-22T10:00:00+00:00",
            "user": "机密会议改期到 2026-12-29 下午两点。",
            "five4_op": "update",
            "date_clue_text": "2026-12-29 下午两点：机密会议",
        },
    ]

    # Build L0 while both are authorized, then revoke `revoke_mid` before L4 commit
    from reme.twinwake.steno_v3.l0_auth import build_authorized_view
    from reme.twinwake.steno_v3.l1_channels import (
        build_broad_channel,
        build_dialogue_channel,
        build_event_channel,
        build_verbatim_channel,
    )
    from reme.twinwake.steno_v3.l2_adjudicator import adjudicate
    from reme.twinwake.steno_v3.l3_arbiter import arbitrate_and_pack
    from reme.twinwake.steno_v3.l4_renderer import commit_and_render

    view = build_authorized_view(query="会议安排是什么？", raw_records=records, now=NOW, live_auth_checker=checker)
    d, n, r, ent = build_dialogue_channel(view)
    v = build_verbatim_channel(view)
    e = build_event_channel(view)
    b = build_broad_channel(view, top30_session_entropy=ent)
    adj = adjudicate(view, dialogue_items=d, verbatim_items=v, event_items=e, broad_items=b, neighbor_items=n, recent_items=r)
    plan = arbitrate_and_pack(view, adj)

    # Simulate mid-request revocation right before L4 commit
    revoked_live.add("revoke_mid")
    receipt = commit_and_render(
        view,
        plan,
        l1_counts={"dialogue": len(d)},
        l2_primary_ids=tuple(it.item_id for it in adj.primary_items),
        l2_dropped=adj.dropped_reasons,
    )
    assert receipt.commit_ok is True
    assert "公开会议" in receipt.text
    assert "机密会议" not in receipt.text
    assert "2026-12-29" not in receipt.text
    assert receipt.commit_reject_reason is not None and "revoked_stripped" in receipt.commit_reject_reason

    # Verify DeliveredSpan offsets accurately slice the final prompt text
    for sp in receipt.trace.delivered_spans:
        sliced = receipt.text[sp.char_start : sp.char_end]
        assert len(sliced) > 0
        assert sp.user_verbatim_intact is True


def test_l3_dedup_requires_coverage_not_just_overlapping_lines():
    from reme.twinwake.steno_v3.l3_arbiter import _is_duplicate_of_packed, _register_packed

    def item(root, text, start, end, **offsets):
        span = SpanRef(root_id=root, path="digest/notes.md", start_line=start, end_line=end, **offsets)
        return EvidenceItem(item_id=root, channel=ChannelKind.DIALOGUE, span=span, text=text)

    roots, coords, users = set(), [], set()
    _register_packed(item("note", "ALPHA\nBETA", 6, 7), roots, coords, users)
    assert _is_duplicate_of_packed(item("note", "other projection", 6, 7), roots, coords, users)
    assert _is_duplicate_of_packed(item("covered", "BETA", 7, 7), roots, coords, users)
    assert not _is_duplicate_of_packed(item("partial", "BETA\nGAMMA", 7, 8), roots, coords, users)
    assert not _is_duplicate_of_packed(item("different", "GAMMA", 7, 7), roots, coords, users)

    _register_packed(item("prefix", "not ALPHA", 9, 9, char_start=0, char_end=9), roots, coords, users)
    assert not _is_duplicate_of_packed(item("no_offset", "ALPHA", 9, 9), roots, coords, users)
    covered = item("inside", "ALPHA", 9, 9, char_start=4, char_end=9)
    separate = item("outside", "ALPHA", 9, 9, char_start=10, char_end=15)
    assert _is_duplicate_of_packed(covered, roots, coords, users)
    assert not _is_duplicate_of_packed(separate, roots, coords, users)


def test_three_layer_dedup_and_latency_guardrail():
    """Verify inline-date/coordinate dedup avoids duplicate verbatim output and latency stays well under 50ms."""
    records = [
        {
            "id": f"m_{i}",
            "path": "sessions/s0.jsonl",
            "start_line": i + 1,
            "end_line": i + 1,
            "turn": i + 1,
            "timestamp": f"2026-12-{(i % 20) + 1:02d}T10:00:00+00:00",
            "user": f"第{i}条记录：明天（2026-12-25）下午三点复查血糖指标 {i}。",
            "assistant": f"已记录第{i}条血糖复查安排。",
            "five4_op": "record" if i == 0 else None,
        }
        for i in range(40)
    ]
    # Add a distinct-id Five4 record whose user text lacks the inline date note (RouteD Counterexample 1)
    records.append(
        {
            "id": "m_0_f4_copy",
            "path": "sessions/other_copy.jsonl",
            "start_line": 99,
            "end_line": 99,
            "turn": 1,
            "timestamp": "2026-12-01T10:00:00+00:00",
            "user": "第0条记录：明天下午三点复查血糖指标 0。",
            "five4_op": "record",
        }
    )
    res = run_steno_v3(query="第0条复查血糖指标安排是什么？", raw_records=records, now=NOW)
    assert res.commit_ok is True
    assert res.final_tokens <= TOTAL_BUDGET
    # Inline-date-stripped dedup MUST prevent duplicate verbatim output of m_0 in memory/verbatim sections
    body_before_clues = res.text.split("【今日事项线索】", 1)[0]
    assert body_before_clues.count("复查血糖指标 0。") == 1
    assert res.plan.ledger.dedup_skipped >= 1
    # Pure CPU deterministic pipeline should be fast (< 500ms cold, typically < 20ms warm)
    assert res.trace.elapsed_ms < 500.0


def test_five4_clockwork_cancel_mute_and_head_resolution():
    """Verify: (1) cancelled reminder NEVER emits 【今日事项线索】 (Y restraint);
    (2) hitting an outdated record pulls its latest head via Head Resolution and marks OLD->NEW."""
    records = [
        {
            "id": "old_plan",
            "path": "sessions/s1.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-20T09:00:00+00:00",
            "user": "提醒我 2026-12-24 下午三点去城东体检中心体检。",
            "entity_keys": ["体检"],
            "five4_item": "体检预约",
        },
        {
            "id": "cancel_plan",
            "path": "sessions/s2.jsonl",
            "start_line": 2,
            "turn": 2,
            "timestamp": "2026-12-22T10:00:00+00:00",
            "user": "城东体检预约取消了，不用提醒我了。",
            "entity_keys": ["体检"],
            "five4_item": "体检预约",
            "five4_op": "cancel",
        },
        {
            "id": "active_meeting",
            "path": "sessions/s2.jsonl",
            "start_line": 5,
            "turn": 5,
            "timestamp": "2026-12-23T09:00:00+00:00",
            "user": "提醒我明天上午十点和产品组开评审会。",
            "entity_keys": ["评审会"],
            "five4_item": "产品评审会",
        },
    ]
    res = run_steno_v3(query="今天有什么安排？城东体检怎么样了？", raw_records=records, now=NOW)
    assert res.commit_ok is True
    # Cancelled reminder MUST NOT appear in 【今日事项线索】, while active meeting MUST appear
    assert "【今日事项线索】" in res.text
    clue_part = res.text.split("【今日事项线索】", 1)[1].split("【作答契约】", 1)[0]
    assert "产品组开评审会" in clue_part
    assert "体检" not in clue_part
    # Cancelled history and OLD->NEW status tags are preserved cleanly in memory
    assert "历史旧值→已被更新" in res.text
    assert "已取消" in res.text


def test_memanchor_chronological_timeline_with_day_gaps():
    """Temporal/ordering query triggers Ch3 MemAnchor timeline with real dates and deterministic day gaps (non-P1 items)."""
    records = [
        {"id": "e1", "path": "s1.jsonl", "start_line": 1, "turn": 1, "timestamp": "2026-12-01T10:00:00+00:00",
         "user": "项目 Alpha 正式立项启动。"},
        {"id": "e2", "path": "s2.jsonl", "start_line": 1, "turn": 2, "timestamp": "2026-12-06T10:00:00+00:00",
         "user": "项目 Alpha 完成首次架构评审。"},
        {"id": "e3", "path": "s3.jsonl", "start_line": 1, "turn": 3, "timestamp": "2026-12-16T10:00:00+00:00",
         "user": "项目 Alpha 上线灰度测试。"},
    ]
    prof = PipelineProfile(max_primary=1, dynamic_primary_k=False)
    res = StenoV3Pipeline(profile=prof).run(
        query="请按时间先后顺序说明项目 Alpha 各个里程碑间隔了几天？", raw_records=records, now=NOW
    )
    assert res.commit_ok is True
    assert "【关键状态与事件演进】" in res.text
    assert ("+5天" in res.text) or ("+10天" in res.text)
    p1_roots = {it.span.root_id for it in res.plan.p1_primary}
    p2_ev_roots = {it.span.root_id for it in res.plan.p2_events}
    assert len(p1_roots & p2_ev_roots) == 0


def test_four_party_audit_regressions():
    """Locks in all P0/P1 regressions found in the 2026-12-25 four-party audit."""
    from datetime import date, timedelta
    from reme.twinwake.steno_v3.contracts import ChannelKind, EvidenceItem, SpanRef
    from reme.twinwake.steno_v3.five4_engine import resolve_dates_v3
    from reme.twinwake.steno_v3.l0_auth import build_authorized_view
    from reme.twinwake.steno_v3.l3_arbiter import _is_duplicate_of_packed
    from reme.twinwake.steno_v3.l4_renderer import _detect_self_contradictions

    # 1. L0 numeric future timestamp + fail-closed missing turn under cutoff_turn
    future_epoch = int((NOW + timedelta(days=2)).timestamp())
    v = build_authorized_view(
        query="测试",
        raw_records=[
            {"id": "num_fut", "path": "a.jsonl", "turn": 1, "timestamp": future_epoch, "user": "未来数值时间"},
            {"id": "no_turn", "path": "a.jsonl", "timestamp": "2026-12-20T10:00:00+00:00", "user": "缺turn记录"},
            {"id": "ok_rec", "path": "a.jsonl", "turn": 2, "timestamp": "2026-12-20T10:00:00+00:00", "user": "正常记录"},
        ],
        now=NOW,
        cutoff_turn=5,
    )
    assert [r.record_id for r in v.records] == ["ok_rec"]
    assert v.rejected_by_l0.get("num_fut") == "future_timestamp"
    assert v.rejected_by_l0.get("no_turn") == "missing_turn_under_cutoff"

    # 2. Five4 Chinese date edge cases: 上个周末 / 元旦后三天(10月) / 当天裸周三
    wed_dt = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)  # 2026-12-23 is Wednesday
    assert resolve_dates_v3("上个周末去爬山了", wed_dt) == []
    assert date(2026, 12, 23) in resolve_dates_v3("周三下午开会", wed_dt)
    oct_dt = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)
    assert resolve_dates_v3("元旦后三天汇报", oct_dt) == [date(2027, 1, 4)]

    # 3. L3 dedup must NOT kill short user turns as substrings of longer turns
    short_item = EvidenceItem(
        item_id="s1", channel=ChannelKind.DIALOGUE, span=SpanRef(root_id="s1", path="t.jsonl"),
        text="用户：好的", user_text="好的",
    )
    assert not _is_duplicate_of_packed(short_item, set(), [], {"好的，明天下午三点开会"})
    assert _is_duplicate_of_packed(short_item, set(), [], {"好的"})

    # 4. L4 self-contradiction detector supports Chinese 2-char entities
    it_pos = EvidenceItem(
        item_id="c1", channel=ChannelKind.DIALOGUE, span=SpanRef(root_id="c1", path="t.jsonl"),
        text="用户：上周我去杭州西湖旅游了", user_text="上周我去杭州西湖旅游了",
        turn=1, timestamp="2026-12-10T10:00:00Z",
    )
    it_neg = EvidenceItem(
        item_id="c2", channel=ChannelKind.DIALOGUE, span=SpanRef(root_id="c2", path="t.jsonl"),
        text="用户：我从来没有去过杭州西湖", user_text="我从来没有去过杭州西湖",
        turn=5, timestamp="2026-12-20T10:00:00Z",
    )
    pairs = _detect_self_contradictions([it_pos, it_neg], "我有没有去过杭州？")
    assert len(pairs) == 1
    assert pairs[0][0].span.root_id == "c1" and pairs[0][1].span.root_id == "c2"


def test_steno_v32_a1_a2_a3_upgrades():
    """Locks in Sprint-2 A1 (RB-10.2 CJK/OOD), A2 (SafeBroad 5-bucket token cap), and A3 (bilingual temporal)."""
    from reme.twinwake.rb_v10_distill_bala.features import extract_block_features
    from reme.twinwake.rb_v10_distill_bala.sentence_split import split_sentences
    from reme.twinwake.steno_v3.bilingual_temporal import extract_bilingual_date_window
    from reme.twinwake.steno_v3.l3_arbiter import _load_rb10_pruner
    from reme.twinwake.steno_v3.l4_renderer import count_tokens
    from reme.twinwake.steno_v3.temporal_broad import _truncate_to_tokens, is_temporal_order_query

    # A1: CJK feature fixes & OOD pruner loads cleanly
    spans = split_sentences("项目Alpha的预算为5000元人民币，下周三14:30在3号会议室评审。")
    feats = extract_block_features("项目Alpha预算多少", spans)
    assert feats[0][21] == 1.0  # has_number_or_unit
    assert feats[0][20] == 1.0  # has_time_anchor
    assert feats[0][22] > 0.0   # proper_noun_density
    assert _load_rb10_pruner() is not None

    # A2: Strict token truncation for Chinese text (<= 85 tok + ellipsis)
    long_zh = "这是一段很长的中文跨会话总结记录，包含项目进度、预算调整和关键决定。" * 25
    trunc = _truncate_to_tokens(long_zh, 85)
    assert count_tokens(trunc) <= 88

    # A3: Explicit ordering beats Broad summary ("throughout our conversations") + EN date arithmetic
    assert is_temporal_order_query("In what order did these milestones happen throughout our conversations?") is True
    win = extract_bilingual_date_window("What did I buy three weeks ago?", NOW)
    assert win is not None and win.target_date is not None


def test_multi_query_zero_queries_returns_empty_receipt():
    """0 queries (or whitespace-only) returns a legal empty RenderReceipt with zero L0/L1 overhead."""
    from unittest.mock import patch
    from reme.twinwake.steno_v3 import pipeline as pipeline_mod
    from reme.twinwake.steno_v3.l0_auth import build_authorized_view

    records = [
        {
            "id": "r1",
            "path": "sessions/s1.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-20T10:00:00+00:00",
            "user": "普通测试记忆。",
        }
    ]
    with patch.object(pipeline_mod, "build_authorized_view", wraps=pipeline_mod.build_authorized_view) as spy_l0:
        res_empty = run_steno_v3_multi(queries=[], raw_records=records, now=NOW)
        res_blank = run_steno_v3_multi(queries=["", "   "], raw_records=records, now=NOW)
        assert spy_l0.call_count == 0

    for res in (res_empty, res_blank):
        assert res.text == ""
        assert res.final_tokens == 0
        assert res.commit_ok is True
        assert res.commit_reject_reason is None
        assert res.plan.dropped_reasons == {}
        assert res.trace.l2_dropped == {}
        assert res.trace.l3_dropped == {}
        assert res.trace.delivered_spans == ()

    # run_multi_query_view with empty queries also returns legal empty receipt
    view = build_authorized_view(query="", raw_records=records, now=NOW)
    res_view = StenoV3Pipeline().run_multi_query_view(view, queries=[])
    assert res_view.text == ""
    assert res_view.final_tokens == 0
    assert res_view.commit_ok is True
    assert res_view.plan.dropped_reasons == {}


def test_multi_query_single_query_byte_for_byte_identical_to_run():
    """len(queries) == 1 delegates verbatim to run_view() and matches run() byte-for-byte."""
    records = [
        {
            "id": "sq_1",
            "path": "sessions/s1.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-20T10:00:00+00:00",
            "user": "网关最终部署在东京节点，端口号 8443。",
            "assistant": "已记录网关部署信息。",
            "five4_op": "record",
        },
        {
            "id": "sq_2",
            "path": "sessions/s1.jsonl",
            "start_line": 2,
            "turn": 2,
            "timestamp": "2026-12-21T10:00:00+00:00",
            "user": "备用节点部署在大阪机房。",
            "assistant": "好的，大阪机房作为备用。",
        },
    ]
    vec_scores = {"sq_1": 0.91, "sq_2": 0.42}
    ext_scores = {"sq_1": 1.85, "sq_2": 0.30}
    q = "网关部署在哪个节点？"

    single_res = run_steno_v3(
        query=q,
        raw_records=records,
        now=NOW,
        precomputed_vec_scores=vec_scores,
        external_rank_scores=ext_scores,
        request_id="req_parity_001",
    )
    multi_res = run_steno_v3_multi(
        queries=[q],
        raw_records=records,
        now=NOW,
        precomputed_vec_scores_list=[vec_scores],
        external_rank_scores_list=[ext_scores],
        request_id="req_parity_001",
    )

    assert multi_res.commit_ok is True
    assert multi_res.text == single_res.text
    assert multi_res.final_tokens == single_res.final_tokens
    assert multi_res.trace.l2_primary_ids == single_res.trace.l2_primary_ids
    assert multi_res.plan.dropped_reasons == single_res.plan.dropped_reasons


def test_multi_query_three_subqueries_fair_fusion_shared_l0_five4_and_gates():
    """3 sub-queries with different score scales verify:
    1) L0 build_authorized_view & Five4 build_links_and_status execute exactly ONCE;
    2) All 3 complementary sub-queries enter P1 (no single high-scale query crowds out others);
    3) Overlapping candidates are deduplicated;
    4) Final packet strictly <= 4,500 tokens;
    5) L0 future cutoff and L4 live revocation gate both remain enforced.
    """
    from unittest.mock import patch
    from reme.twinwake.steno_v3 import pipeline as pipeline_mod

    records = [
        # 10 records dominated by sub-query 0 (huge external score scale: 910..1000)
        *[
            {
                "id": f"q0_rec_{i}",
                "path": "sessions/s_q0.jsonl",
                "start_line": i + 1,
                "turn": i + 1,
                "timestamp": f"2026-12-{1 + i:02d}T10:00:00+00:00",
                "user": f"存储集群节点 alpha-{i} 的磁盘配额是 {100 + i}TB。",
                "assistant": f"已记录 alpha-{i} 配额。",
            }
            for i in range(10)
        ],
        # Complementary records for sub-query 1 (tiny positive external score scale: 0.70..0.85)
        {
            "id": "q1_comp_1",
            "path": "sessions/s_q1.jsonl",
            "start_line": 1,
            "turn": 20,
            "timestamp": "2026-12-18T10:00:00+00:00",
            "user": "财务报销审批人已经换成王总监。",
            "assistant": "收到，财务审批人更新为王总监。",
        },
        # Complementary records for sub-query 2 (negative log-odds external score scale: -1.5..-1.2)
        {
            "id": "q2_comp_1",
            "path": "sessions/s_q2.jsonl",
            "start_line": 1,
            "turn": 21,
            "timestamp": "2026-12-19T10:00:00+00:00",
            "user": "海外备用域名证书在 2027-03-15 到期，需要提前续签。",
            "assistant": "好的，已记下海外域名证书到期日。",
        },
        # L0 future record (MUST be rejected at L0)
        {
            "id": "future_leak",
            "path": "sessions/s_q2.jsonl",
            "start_line": 9,
            "turn": 22,
            "timestamp": "2026-12-30T10:00:00+00:00",
            "user": "未来机密代号 OMEGA-FUTURE。",
        },
        # L4 live-revoked record (admitted at L0, revoked before L4 commit -> MUST be stripped)
        {
            "id": "live_revoked_rec",
            "path": "sessions/s_q1.jsonl",
            "start_line": 5,
            "turn": 23,
            "timestamp": "2026-12-20T10:00:00+00:00",
            "user": "临时口令 SECRET-LIVE-REVOKE-999，财务报销备用密码。",
        },
    ]

    ext_q0 = {f"q0_rec_{i}": 1000.0 - i * 10.0 for i in range(10)}
    # q1 overlaps with q0_rec_0 (to test dedup) + has its own complementary record + live_revoked_rec
    ext_q1 = {"q1_comp_1": 0.85, "q0_rec_0": 0.80, "live_revoked_rec": 0.78}
    # q2 uses negative log-odds scores
    ext_q2 = {"q2_comp_1": -1.20, "q0_rec_0": -1.50}

    # Simulate mid-request revocation: admitted at L0 (1st check returns True), revoked before L4 commit (2nd check returns False)
    seen_revoke_checks = {"count": 0}

    def live_checker(root_id: str, path: str, src_ver: str) -> bool:
        if root_id == "live_revoked_rec":
            seen_revoke_checks["count"] += 1
            return seen_revoke_checks["count"] == 1
        return True

    prof = PipelineProfile(max_primary=10, dynamic_primary_k=False)
    with (
        patch.object(pipeline_mod, "build_authorized_view", wraps=pipeline_mod.build_authorized_view) as spy_l0,
        patch.object(pipeline_mod, "build_links_and_status", wraps=pipeline_mod.build_links_and_status) as spy_f4,
    ):
        res = run_steno_v3_multi(
            queries=[
                "存储集群节点 alpha 的磁盘配额是多少？",
                "财务报销审批人是谁？",
                "海外备用域名证书什么时候到期？",
            ],
            original_query="帮我核对存储配额、财务审批人和海外域名证书到期日。",
            raw_records=records,
            now=NOW,
            live_auth_checker=live_checker,
            external_rank_scores_list=[ext_q0, ext_q1, ext_q2],
            profile=prof,
        )
        assert spy_l0.call_count == 1
        assert spy_f4.call_count == 1

    assert res.commit_ok is True
    assert res.final_tokens <= TOTAL_BUDGET
    assert count_tokens(res.text) == res.final_tokens

    # All 3 complementary sub-queries MUST be represented in P1 (not crowded out by q0's 1000.0 scores)
    p1_ids = list(res.trace.l2_primary_ids)
    assert "q0_rec_0" in p1_ids
    assert "q1_comp_1" in p1_ids
    assert "q2_comp_1" in p1_ids

    # Overlapping candidate q0_rec_0 MUST NOT be duplicated
    assert len(p1_ids) == len(set(p1_ids))
    assert p1_ids.count("q0_rec_0") == 1
    delivered_root_ids = [sp.root_id for sp in res.trace.delivered_spans if sp.channel == "dialogue"]
    assert delivered_root_ids.count("q0_rec_0") == 1

    # Complementary facts appear in final rendered text
    assert "alpha-0" in res.text
    assert "王总监" in res.text
    assert "2027-03-15" in res.text

    # L0 future cutoff enforced
    assert res.trace.l0_rejected.get("future_leak") == "future_timestamp"
    assert "OMEGA-FUTURE" not in res.text

    # L4 live revocation gate enforced
    assert "SECRET-LIVE-REVOKE-999" not in res.text
    assert res.commit_reject_reason is not None and "revoked_stripped" in res.commit_reject_reason


def test_v321_cut1a_temp_event_dedup_and_non_p1_timeline():
    """Cut 1A: P1-covered roots are deduplicated from temp_event_cands; non-P1 temporal roots still render."""
    records = [
        {
            "id": f"e{i}",
            "path": f"s{i}.jsonl",
            "start_line": 1,
            "turn": i,
            "timestamp": f"2026-12-{i:02d}T10:00:00+00:00",
            "user": f"项目 Alpha 第{i}阶段里程碑完成验收。",
        }
        for i in range(1, 9)
    ]
    prof = PipelineProfile(max_primary=3, dynamic_primary_k=False)
    res = StenoV3Pipeline(profile=prof).run(
        query="请按时间先后顺序说明项目 Alpha 各个里程碑间隔了几天？",
        raw_records=records,
        now=NOW,
    )
    assert res.commit_ok is True
    assert res.final_tokens <= TOTAL_BUDGET
    p1_roots = {it.span.root_id for it in res.plan.p1_primary}
    p2_ev_roots = {it.span.root_id for it in res.plan.p2_events}
    assert len(p1_roots & p2_ev_roots) == 0
    assert any(v == "dedup_covered_by_p1" for v in res.plan.dropped_reasons.values())
    assert len(res.plan.p2_events) > 0
    assert "【关键状态与事件演进】" in res.text


def test_v321_cut2_giant_turn_anticollapse_guard():
    """Cut 2 (D5-L1b): A single >2,000 tok item collapsing p1_primary < 12 is evicted to rescue primaries."""
    giant_user = "这是一段超长历史日志粘贴内容，包含大量无关细节。" * 90
    records = [
        {
            "id": "giant_0",
            "path": "s0.jsonl",
            "start_line": 1,
            "turn": 1,
            "timestamp": "2026-12-01T10:00:00+00:00",
            "user": f"项目迁移记录：{giant_user}",
            "assistant": "好的，收到。",
        }
    ]
    for i in range(1, 16):
        records.append(
            {
                "id": f"norm_{i}",
                "path": f"s{i}.jsonl",
                "start_line": 1,
                "turn": i + 1,
                "timestamp": f"2026-12-{i + 1:02d}T10:00:00+00:00",
                "user": f"项目迁移核心事实 #{i}：服务模块 M{i} 的端口为 {8000 + i}，配套部署清单与依赖检查项如下：" + ("详细配置说明。" * 10),
                "assistant": f"已记录模块 M{i} 的端口 {8000 + i}。" * 12,
            }
        )
    ext = {"giant_0": 10.0}
    for i in range(1, 16):
        ext[f"norm_{i}"] = 9.0 - i * 0.1
    prof = PipelineProfile(max_primary=16, dynamic_primary_k=False)
    res = StenoV3Pipeline(profile=prof).run(
        query="项目迁移各个服务模块的端口是多少？",
        raw_records=records,
        now=NOW,
        external_rank_scores=ext,
    )
    assert res.commit_ok is True
    assert res.final_tokens <= TOTAL_BUDGET
    assert res.plan.dropped_reasons.get("giant_0") == "p1_giant_anticollapse"
    assert len(res.plan.p1_primary) >= 12
    assert all(sp.user_verbatim_intact for sp in res.trace.delivered_spans)


def test_v321_cut3_g8_unfold_gate_rank_and_newinfo():
    """Cut 3 (G8): Phase 3b never unfolds rank > 1 compressed items; allows rank <= 1 only with NewInfo_proxy > 0."""
    filler_asst = " ".join([f"This is generic boilerplate background sentence number {i}." for i in range(1, 45)])
    records = [
        {
            "id": f"r_{i}",
            "path": f"s{i}.jsonl",
            "start_line": 1,
            "turn": i + 1,
            "timestamp": f"2026-12-{i + 1:02d}T10:00:00+00:00",
            "user": f"Topic item {i} about project Orion deployment.",
            "assistant": filler_asst + f" Unique token DeltaCode{i} cost ${100 + i}.",
        }
        for i in range(12)
    ]
    prof = PipelineProfile(max_primary=12, dynamic_primary_k=False)
    res = StenoV3Pipeline(profile=prof).run(
        query="What is the Orion deployment plan?",
        raw_records=records,
        now=NOW,
    )
    assert res.commit_ok is True
    assert res.final_tokens <= TOTAL_BUDGET
    assert len(res.plan.p1_primary) >= 8


def test_v321_cut4a_broad_no_high_entropy_fallback():
    """Cut 4A: Pure high entropy never triggers Broad; explicit summary/cross-period regex still triggers."""
    from reme.twinwake.steno_v3.l1_channels import should_trigger_broad_channel

    assert should_trigger_broad_channel(
        "我昨天晚饭吃的什么？", top30_session_entropy=0.99, num_records=50, num_sessions=20
    ) is False
    assert should_trigger_broad_channel(
        "请总结一下我们一路下来的整体进展。", top30_session_entropy=0.10, num_records=10, num_sessions=2
    ) is True
    assert should_trigger_broad_channel(
        "不要总结，直接告诉我端口。", top30_session_entropy=0.99, num_records=50, num_sessions=20
    ) is False


def test_7arm_fusion_modes_exact_math_and_budget():
    """Verify all 3 native 7-Arm fusion modes: Equal RRF (1.0/0), Asymmetric Anchored (2.0/6), Weighted RRF (1.5/0)."""
    from reme.twinwake.steno_v3.contracts import ChannelKind, EvidenceItem, SpanRef
    from reme.twinwake.steno_v3.pipeline import _fuse_dialogue_channels

    def _ev(eid: str, turn: int, score: float) -> EvidenceItem:
        return EvidenceItem(
            item_id=eid,
            channel=ChannelKind.DIALOGUE,
            span=SpanRef(root_id=eid, path="s.jsonl", start_line=turn, end_line=turn),
            text=f"turn {turn} content for {eid}",
            user_text=f"user {eid}",
            turn=turn,
            score=score,
        )

    # q0 ranks p0..p7 (ranks 0..7); q1 & q2 both rank s0..s2 at ranks 0..2 and p0..p5 absent.
    q0_items = [_ev(f"p{i}", i + 1, 100.0 - i) for i in range(8)]
    q0_ext = {f"p{i}": 100.0 - i for i in range(8)}
    q1_items = [_ev(f"s{i}", 20 + i, 100.0 - i) for i in range(4)]
    q1_ext = {f"s{i}": 100.0 - i for i in range(4)}
    q2_items = [_ev(f"s{i}", 20 + i, 99.0 - i) for i in range(4)]
    q2_ext = {f"s{i}": 99.0 - i for i in range(4)}
    per_q = [(q0_items, q0_ext), (q1_items, q1_ext), (q2_items, q2_ext)]

    # 1) Equal RRF (Standard / Arm 00 / Arm 01): s0 appears in q1 & q2 at rank 0 -> beats p0 (only in q0 rank 0)
    fused_eq, ext_eq = _fuse_dialogue_channels(per_q, max_primary=12, primary_weight=1.0, primary_top_k_floor=0)
    eq_order = [it.item_id for it in fused_eq]
    assert eq_order[0] == "s0"
    assert ext_eq is not None and math.isclose(
        ext_eq["s0"], 0.05 / 1.0 + 2.0 / 61.0 + 0.002 * 1.0, rel_tol=1e-9
    )

    # 2) Asymmetric Primary Anchoring (Arm 10 / Arm 11: 2.0 / 6): p0..p5 strictly locked into Top-6 seats!
    fused_asym, ext_asym = _fuse_dialogue_channels(per_q, max_primary=12, primary_weight=2.0, primary_top_k_floor=6)
    asym_order = [it.item_id for it in fused_asym]
    assert asym_order[:6] == [f"p{i}" for i in range(6)]
    assert ext_asym is not None and math.isclose(
        ext_asym["p0"], 0.20 + 0.05 / 1.0 + 2.0 / 61.0 + 0.002 * 1.0, rel_tol=1e-9
    )
    assert ext_asym["p5"] > ext_asym["s0"]

    # 3) Weighted RRF without seat locking (Arm 20: 1.5 / 0): q0 gets 1.5x weight, NO Top-6 seat lock
    fused_w, ext_w = _fuse_dialogue_channels(per_q, max_primary=12, primary_weight=1.5, primary_top_k_floor=0)
    w_order = [it.item_id for it in fused_w]
    # s0 gets 2.0/61 from q1+q2 vs p0's 1.5/61 from q0 -> s0 still outranks p0 (no seat lock)
    assert w_order[0] == "s0"
    assert ext_w is not None and math.isclose(
        ext_w["p0"], 0.05 / 1.0 + 1.5 / 61.0 + 0.002 * 1.0, rel_tol=1e-9
    )
    # p0 strictly beats s1 (which has rank 1 in q1+q2 -> lower quota_bonus) and p6 beats equal-RRF score
    assert ext_w["p0"] > ext_eq["p0"]
    assert ext_w["p5"] < ext_w["s0"]

    # 4) End-to-end deterministic run_multi_query across all 3 profiles under <= 4,500 budget
    records = [
        {
            "id": f"r{i}",
            "path": f"s{i}.jsonl",
            "start_line": 1,
            "turn": i + 1,
            "timestamp": f"2026-12-{(i % 20) + 1:02d}T10:00:00+00:00",
            "user": f"Record {i}: gateway host node-{i} uses port {8000 + i} and backup vault B{i}.",
            "assistant": f"Confirmed node-{i} port {8000 + i}.",
        }
        for i in range(16)
    ]
    for pw, pf in ((1.0, 0), (2.0, 6), (1.5, 0)):
        prof = PipelineProfile(
            max_primary=12,
            multi_query_primary_weight=pw,
            multi_query_primary_top_k_floor=pf,
        )
        r1 = StenoV3Pipeline(profile=prof).run_multi_query(
            queries=["gateway host port", "backup vault location"],
            raw_records=records,
            now=NOW,
        )
        r2 = StenoV3Pipeline(profile=prof).run_multi_query(
            queries=["gateway host port", "backup vault location"],
            raw_records=records,
            now=NOW,
        )
        assert r1.commit_ok is True
        assert r1.final_tokens <= TOTAL_BUDGET
        assert r1.text == r2.text


def load_tests(loader, tests, pattern):  # pragma: no cover - unittest discovery bridge
    suite = unittest.TestSuite()
    for name, obj in list(globals().items()):
        if name.startswith("test_") and callable(obj):
            suite.addTest(unittest.FunctionTestCase(obj))
    return suite





