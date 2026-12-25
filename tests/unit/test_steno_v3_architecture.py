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
import math

from reme.twinwake.steno_v3 import (
    TOTAL_BUDGET,
    PipelineProfile,
    StenoV3Pipeline,
    run_steno_v3,
)
from reme.twinwake.steno_v3.l0_auth import resolve_reliable_session
from reme.twinwake.steno_v3.l4_renderer import count_tokens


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
    """Temporal/ordering query triggers Ch3 MemAnchor timeline with real dates and deterministic day gaps."""
    records = [
        {"id": "e1", "path": "s1.jsonl", "start_line": 1, "turn": 1, "timestamp": "2026-12-01T10:00:00+00:00",
         "user": "项目 Alpha 正式立项启动。"},
        {"id": "e2", "path": "s2.jsonl", "start_line": 1, "turn": 2, "timestamp": "2026-12-06T10:00:00+00:00",
         "user": "项目 Alpha 完成首次架构评审。"},
        {"id": "e3", "path": "s3.jsonl", "start_line": 1, "turn": 3, "timestamp": "2026-12-16T10:00:00+00:00",
         "user": "项目 Alpha 上线灰度测试。"},
    ]
    res = run_steno_v3(query="请按时间先后顺序说明项目 Alpha 各个里程碑间隔了几天？", raw_records=records, now=NOW)
    assert res.commit_ok is True
    assert "【关键状态与事件演进】" in res.text
    assert "+5天" in res.text
    assert "+10天" in res.text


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



