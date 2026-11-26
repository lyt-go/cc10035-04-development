"""取样签收单领域测试：库区隔离、服务端审定、解绑冲突、回查与异常补领。"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.routers import sampling_receipt as receipt_router
from app.schemas import SamplingCreatePayload, SamplingLineIdsPayload
from app.seed import SEED_ROWS
from app.services.sampling_receipt import (
    LINE_CLAIMABLE,
    LINE_SIGNED,
    LINE_WITHDRAWN,
    sampling_receipt_service,
)
from app.services.tag_binding import TagBindingService
from app.store import store

WINDOW = ("2026-11-23T00:00:00+08:00", "2026-11-27T00:00:00+08:00")


@pytest.fixture(autouse=True)
def reset_domains():
    """每个用例前重置签收场景相关表，保证解绑/补领等用例互不干扰。"""
    for table in ("tag_binding", "probe", "probe_reading", "sampling_receipt"):
        store.rows(table)[:] = [dict(row) for row in SEED_ROWS[table]]
    yield


def _create(zone: str, labels: list[str], window=WINDOW):
    return sampling_receipt_service.create_receipt(zone, labels, window[0], window[1])


def _line_ids(receipt, status=None, probe=None):
    return [
        line["line_id"] for line in receipt["lines"]
        if (status is None or line["行状态"] == status)
        and (probe is None or line["探头编号"] == probe)
    ]


# ==================== 1. 服务端审定与库区隔离 ====================

def test_options_only_expose_active_bindings():
    data = sampling_receipt_service.options()
    assert data["ok"]
    assert set(data["zones"]) == {"A库", "B库"}
    labels_a = {item["标签"] for item in data["zone_labels"]["A库"]}
    assert {"A1", "A2", "A3"} <= labels_a
    labels_b = {item["标签"] for item in data["zone_labels"]["B库"]}
    assert labels_b == {"A1"}


def test_create_receipt_admits_two_lines_per_tag_within_zone():
    """A1、A2 各两个有效探头；窗口内每探头至少一行（A1 的 PROB-A1-01 另有第二条读数）。"""
    result = _create("A库", ["A1", "A2"])
    assert result["ok"]
    receipt = result["receipt"]
    assert len(receipt["lines"]) == 5
    probes = {line["探头编号"] for line in receipt["lines"]}
    assert probes == {"PROB-A1-01", "PROB-A1-02", "PROB-A2-01", "PROB-A2-02"}
    assert all(line["库区"] == "A库" for line in receipt["lines"])
    assert all(line["行状态"] == LINE_CLAIMABLE for line in receipt["lines"])
    # 同一探头两条时段读数各自成行
    a101_lines = [line for line in receipt["lines"] if line["探头编号"] == "PROB-A1-01"]
    assert len(a101_lines) == 2
    # 建单即冻结绑定快照，支持历史回查
    for line in receipt["lines"]:
        assert line["关系编号"].startswith("TAG-")
        assert line["标签版本"] == "1"
        assert line["绑定时间"]


def test_same_named_tag_in_zone_b_cannot_expand_delivery():
    """同名标签 A1 出现在 B 库，选 A 库签收时 B 库探头一律不纳入。"""
    result = _create("A库", ["A1"])
    assert result["ok"]
    receipt = result["receipt"]
    assert all("PROB-B1" not in line["探头编号"] for line in receipt["lines"])
    assert all(line["库区"] == "A库" for line in receipt["lines"])


def test_unlicensed_probe_rows_are_excluded_not_delivered():
    """无绑定/失效/标签不匹配的探头只能出现在 excluded，不能进入交付行。"""
    result = _create("A库", ["A1", "A2"])
    receipt = result["receipt"]
    excluded_ids = {item["探头编号"] for item in receipt["excluded"]}
    assert "PROB-A-NOBIND" in excluded_ids       # 无标签绑定
    assert "PROB-A1-DISABLED" in excluded_ids    # 探头失效
    admitted = {line["探头编号"] for line in receipt["lines"]}
    assert "PROB-A-NOBIND" not in admitted
    assert "PROB-A1-DISABLED" not in admitted


def test_readings_outside_window_are_not_admitted():
    """时段外读数不纳入：A3 只有窗口外读数，建单应失败并给出原因。"""
    result = _create("A库", ["A3"])
    assert not result["ok"]
    assert any(item["探头编号"] == "PROB-A3-01" for item in result["excluded"])

    # 扩大窗口后 A3 读数可以纳入
    widened = _create("A库", ["A3"], ("2026-11-14T00:00:00+08:00", "2026-11-16T00:00:00+08:00"))
    assert widened["ok"]
    assert widened["receipt"]["lines"][0]["探头编号"] == "PROB-A3-01"


def test_invalid_params_rejected():
    assert sampling_receipt_service.create_receipt("", ["A1"], *WINDOW)["ok"] is False
    assert sampling_receipt_service.create_receipt("A库", [], *WINDOW)["ok"] is False
    assert sampling_receipt_service.create_receipt(
        "A库", ["A1"], "2026-11-26T00:00:00+08:00", "2026-11-20T00:00:00+08:00"
    )["ok"] is False
    assert sampling_receipt_service.create_receipt("C库", ["A1"], *WINDOW)["ok"] is False


# ==================== 2. 签收与解绑冲突 ====================

def test_sign_and_unbind_conflict_keeps_authorized_scope():
    """建单后 A1 解绑：冲突签收时 A1 行退出、A2 行正常签收；旧链接刷新结果一致。"""
    receipt = _create("A库", ["A1", "A2"])["receipt"]
    receipt_id = receipt["id"]

    # 准备签收期间 A1 两个探头先后解绑（模拟页面超时的并发冲突）
    tag_service = TagBindingService()
    unbind_1 = tag_service.unbind_tag("TAG-0004")  # PROB-A1-01
    unbind_2 = tag_service.unbind_tag("TAG-0005")  # PROB-A1-02
    assert unbind_1["ok"] and unbind_2["ok"]

    all_ids = _line_ids(receipt)
    result = sampling_receipt_service.sign_lines(receipt_id, all_ids)
    assert result["ok"]
    assert result["conflict"] is True

    refreshed = sampling_receipt_service.get_receipt(receipt_id)
    a1_ids = _line_ids(refreshed, probe="PROB-A1-01") + _line_ids(refreshed, probe="PROB-A1-02")
    a2_ids = _line_ids(refreshed, probe="PROB-A2-01") + _line_ids(refreshed, probe="PROB-A2-02")
    assert all(
        line["行状态"] == LINE_WITHDRAWN and line["退出原因"]
        for line in refreshed["lines"] if line["line_id"] in a1_ids
    )
    assert all(
        line["行状态"] == LINE_SIGNED and line["签收时间"]
        for line in refreshed["lines"] if line["line_id"] in a2_ids
    )
    assert refreshed["状态"] == "部分签收"
    assert set(result["signed"]) == set(a2_ids)
    assert {item["line_id"] for item in result["withdrawn"]} == set(a1_ids)


def test_signed_lines_remain_valid_after_later_unbind_and_are_reviewable():
    """先取得有效签收再解绑：签收行保持有效，且可回查签收时点与当时绑定快照。"""
    receipt = _create("A库", ["A1"])["receipt"]
    receipt_id = receipt["id"]
    line_ids = _line_ids(receipt)
    signed = sampling_receipt_service.sign_lines(receipt_id, line_ids)
    assert signed["ok"] and not signed["conflict"]

    TagBindingService().unbind_tag("TAG-0004")
    TagBindingService().unbind_tag("TAG-0005")

    refreshed = sampling_receipt_service.get_receipt(receipt_id)
    assert refreshed["状态"] == "签收完成"
    for line in refreshed["lines"]:
        assert line["行状态"] == LINE_SIGNED
        assert line["签收时间"]
        # 当时的绑定依据仍可回查，不被后续解绑覆盖
        assert line["关系编号"] in {"TAG-0004", "TAG-0005"}
        assert line["标签版本"] == "1"
        assert line["绑定时间"].startswith("2026-11-01")


def test_old_link_returns_authoritative_current_scope():
    """旧链接重复刷新：已退出不复活、已签收不回退，内容与实际获准范围一致。"""
    receipt = _create("A库", ["A1", "A2"])["receipt"]
    receipt_id = receipt["id"]
    TagBindingService().unbind_tag("TAG-0004")

    first = sampling_receipt_service.get_receipt(receipt_id)
    withdrawn_once = {
        line["line_id"]: line["退出原因"]
        for line in first["lines"] if line["行状态"] == LINE_WITHDRAWN
    }
    assert withdrawn_once
    second = sampling_receipt_service.get_receipt(receipt_id)
    withdrawn_twice = {
        line["line_id"]: line["退出原因"]
        for line in second["lines"] if line["行状态"] == LINE_WITHDRAWN
    }
    assert withdrawn_once == withdrawn_twice
    assert all(line["行状态"] != LINE_SIGNED for line in second["lines"] if line["line_id"] in withdrawn_once)


# ==================== 3. 异常补领 ====================

def test_reissue_restores_withdrawn_line_when_binding_recreated():
    receipt = _create("A库", ["A1"])["receipt"]
    receipt_id = receipt["id"]
    TagBindingService().unbind_tag("TAG-0004")
    refreshed = sampling_receipt_service.get_receipt(receipt_id)
    withdrawn = _line_ids(refreshed, LINE_WITHDRAWN, probe="PROB-A1-01")
    assert withdrawn

    # 资格仍缺失时补领被拒绝
    denied = sampling_receipt_service.reissue_lines(receipt_id, withdrawn)
    assert denied["ok"] is False
    assert denied["rejected"]

    # 重新绑定（新版本）后补领通过，快照刷新，行回到可领取并可再次签收
    rebound = TagBindingService().bind_tag("PROB-A1-01", "qc_label", "A1", source="reissue")
    assert rebound["ok"]
    allowed = sampling_receipt_service.reissue_lines(receipt_id, withdrawn)
    assert allowed["ok"]
    assert allowed["restored"] == withdrawn
    again = sampling_receipt_service.get_receipt(receipt_id)
    for line in again["lines"]:
        if line["line_id"] in withdrawn:
            assert line["行状态"] == LINE_CLAIMABLE
            assert line["补领次数"] == 1
            assert line["标签版本"] == "2"
            assert "异常补领" in line["备注"]
    sign = sampling_receipt_service.sign_lines(receipt_id, withdrawn)
    assert sign["ok"]


def test_reissue_only_accepts_withdrawn_lines():
    receipt = _create("A库", ["A2"])["receipt"]
    receipt_id = receipt["id"]
    claimable = _line_ids(receipt, LINE_CLAIMABLE)
    result = sampling_receipt_service.reissue_lines(receipt_id, claimable)
    assert result["ok"] is False
    assert result["rejected"][0]["原因"].startswith("仅已退出行可补领")


# ==================== 4. 历史回查与下载 ====================

def test_history_list_and_detail_review():
    receipt = _create("A库", ["A2"])["receipt"]
    listing = sampling_receipt_service.list_receipts()
    assert listing["total"] >= 1
    assert any(item["id"] == receipt["id"] for item in listing["items"])
    detail = sampling_receipt_service.get_receipt(receipt["id"])
    assert detail["单据编号"] == receipt["单据编号"]
    assert detail["统计"]["total"] == 2  # A2 两探头各一条窗口内读数


def test_download_csv_matches_authorized_scope_only():
    receipt = _create("A库", ["A1", "A2"])["receipt"]
    receipt_id = receipt["id"]
    TagBindingService().unbind_tag("TAG-0004")
    packaged = sampling_receipt_service.receipt_csv(receipt_id)
    assert packaged is not None
    filename, content = packaged
    assert filename == f"{receipt['单据编号']}.csv"
    assert "PROB-B1-01" not in content          # B 库始终没有交付
    assert "PROB-A-NOBIND" not in content       # 未经许可的探头行不交付
    assert "PROB-A1-DISABLED" not in content
    assert "PROB-A1-01" in content              # 退出的行仍可审计，带已退出状态
    assert LINE_WITHDRAWN in content


# ==================== 5. HTTP 路由契约 ====================

def test_http_endpoints_full_flow():
    options = receipt_router.receipt_options()
    assert "A库" in options["zones"]

    created = receipt_router.create_receipt(SamplingCreatePayload(
        zone="A库", labels=["A1", "A2"],
        time_start=WINDOW[0], time_end=WINDOW[1],
    ))
    receipt = created["receipt"]
    rid = receipt["id"]
    line_ids = [line["line_id"] for line in receipt["lines"]]

    detail = receipt_router.get_receipt(rid)
    assert detail["ok"]

    packaged = receipt_router.download_receipt(rid)
    assert packaged.media_type.startswith("text/csv")

    sign = receipt_router.sign_receipt(rid, SamplingLineIdsPayload(line_ids=line_ids))
    assert sign["signed"]

    history = receipt_router.list_receipts()
    assert any(item["id"] == rid for item in history["items"])


def test_http_conflict_returns_409_when_nothing_signed():
    created = _create("A库", ["A1"])
    receipt = created["receipt"]
    TagBindingService().unbind_tag("TAG-0005")  # PROB-A1-02 退出
    target = _line_ids(receipt, probe="PROB-A1-02")
    with pytest.raises(HTTPException) as exc:
        receipt_router.sign_receipt(
            receipt["id"], SamplingLineIdsPayload(line_ids=target))
    assert exc.value.status_code == 409
    assert "资格" in exc.value.detail


def test_http_not_found_and_bad_request():
    with pytest.raises(HTTPException) as exc:
        receipt_router.get_receipt(99999)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        receipt_router.create_receipt(SamplingCreatePayload(zone="A库", labels=[]))
    assert exc.value.status_code == 400
