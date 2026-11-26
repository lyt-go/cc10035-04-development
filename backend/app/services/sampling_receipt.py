"""取样签收单领域服务：批量导出工作台下，按库区 + 探头标签 + 时段发起质检交付。

核心业务规则：
1. 交付范围由服务端审定：只纳入指定库区内、与所选标签存在有效绑定、探头本身有效、
   且时段内存在读数的探头行；同名标签出现在其他库区不能扩大交付范围。
2. 建单时冻结绑定快照（关系编号、标签版本、绑定时间），历史签收可回查签收时点与
   当时的绑定依据。
3. 签收/刷新时重新审定资格：标签解绑、探头失效等资格缩小时，未签收行转为「已退出」，
   已签收行保持有效；原单据仍可继续签收仍有资格的数据。
4. 已退出行支持异常补领：重新审定通过后回到「可领取」并刷新快照与补领记录。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.store import store

CST = timezone(timedelta(hours=8))

QC_TAG_KEY = "qc_label"
LINE_CLAIMABLE = "可领取"
LINE_SIGNED = "已签收"
LINE_WITHDRAWN = "已退出"
RECEIPT_STATES = ["待签收", "部分签收", "签收完成"]


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _parse_dt(value: str) -> datetime:
    """解析 ISO 时间字符串，兼容带时区与不带时区（按东八区处理）。"""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CST)
    return parsed


class SamplingReceiptService:
    """取样签收单服务；数据落在 store 的 probe / probe_reading / tag_binding /
    sampling_receipt 四张表中。"""

    # ---------- 基础查询 ----------

    def options(self) -> dict[str, Any]:
        """页面初始化选项：库区列表，以及每个库区内当前有效绑定的探头标签。"""
        probes = store.rows("probe")
        bindings = store.rows("tag_binding")

        zones = sorted({row["库区"] for row in probes})
        zone_labels: dict[str, list[dict[str, str]]] = {zone: [] for zone in zones}
        seen: set[tuple[str, str, str]] = set()
        for binding in bindings:
            if binding.get("status") != "已绑定" or binding.get("标签键") != QC_TAG_KEY:
                continue
            probe = self._find_probe(binding.get("设备编号", ""))
            if probe is None:
                continue
            zone = probe["库区"]
            key = (zone, binding.get("标签值", ""), probe["探头编号"])
            if key in seen:
                continue
            seen.add(key)
            zone_labels.setdefault(zone, []).append({
                "标签": binding.get("标签值", ""),
                "探头编号": probe["探头编号"],
                "探头状态": probe.get("探头状态", ""),
                "关系编号": binding.get("关系编号", ""),
            })
        for zone in zone_labels:
            zone_labels[zone].sort(key=lambda item: (item["标签"], item["探头编号"]))
        return {"ok": True, "zones": zones, "zone_labels": zone_labels}

    def list_receipts(self) -> dict[str, Any]:
        """历史签收单回查列表，最新单据在前。"""
        receipts = sorted(
            store.rows("sampling_receipt"),
            key=lambda item: int(item.get("id", 0)),
            reverse=True,
        )
        summary = [
            {
                "id": item["id"],
                "单据编号": item["单据编号"],
                "库区": item["库区"],
                "标签列表": item["标签列表"],
                "时间开始": item["时间开始"],
                "时间结束": item["时间结束"],
                "状态": item["状态"],
                "创建时间": item["创建时间"],
                "签收时间": item.get("签收时间", ""),
                "统计": item["统计"],
            }
            for item in receipts
        ]
        return {"ok": True, "items": summary, "total": len(summary)}

    def get_receipt(self, receipt_id: int) -> dict[str, Any] | None:
        receipt = self._find_receipt(receipt_id)
        if receipt is None:
            return None
        # 旧链接刷新：对仍可领取的行重新审定，资格缩小（解绑/失效/标签变更）即时体现。
        self._refresh_eligibility(receipt)
        return receipt

    # ---------- 建单：服务端审定成员范围 ----------

    def create_receipt(
        self,
        zone: str,
        labels: list[str],
        time_start: str = "",
        time_end: str = "",
    ) -> dict[str, Any]:
        zone = (zone or "").strip()
        labels = [label.strip() for label in labels if label and label.strip()]
        if not zone:
            return {"ok": False, "message": "必须指定库区"}
        if not labels:
            return {"ok": False, "message": "至少选择一个探头标签"}

        end_dt = _parse_dt(time_end) if time_end else datetime.now(CST)
        start_dt = _parse_dt(time_start) if time_start else end_dt - timedelta(days=7)
        if end_dt < start_dt:
            return {"ok": False, "message": "结束时间不能早于开始时间"}
        start, end = (
            start_dt.isoformat(timespec="seconds"),
            end_dt.isoformat(timespec="seconds"),
        )

        probes = store.rows("probe")
        if not any(row["库区"] == zone for row in probes):
            return {"ok": False, "message": f"库区 {zone} 不存在"}

        label_set = set(labels)
        lines: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        unmatched_labels = list(labels)

        # 1) 候选探头：库区内与所选标签存在有效 qc_label 绑定的探头。
        candidate_probe_ids: set[str] = set()
        for probe in probes:
            if probe["库区"] != zone:
                continue
            binding = self._active_binding(probe["探头编号"])
            if binding and binding.get("标签值") in label_set:
                candidate_probe_ids.add(probe["探头编号"])
                if binding.get("标签值") in unmatched_labels:
                    unmatched_labels.remove(binding["标签值"])

        # 2) 候选探头逐一审定：探头有效 + 时段内有读数，方可进入交付。
        line_seq = 0
        for probe in probes:
            if probe["探头编号"] not in candidate_probe_ids:
                continue
            binding = self._active_binding(probe["探头编号"])
            readings = self._readings_in_window(
                probe["探头编号"], start_dt, end_dt)
            if probe.get("探头状态") != "有效":
                excluded.append({
                    "探头编号": probe["探头编号"], "库区": zone,
                    "标签": binding.get("标签值", "") if binding else "",
                    "原因": "探头已失效，不具备交付资格",
                })
                continue
            if not readings:
                excluded.append({
                    "探头编号": probe["探头编号"], "库区": zone,
                    "标签": binding.get("标签值", "") if binding else "",
                    "原因": "所选时段内无有效读数",
                })
                continue
            for reading in readings:
                line_seq += 1
                lines.append(self._build_line(line_seq, probe, binding, reading))

        # 3) 审计：库区内时段内有读数、但未获准交付的探头（无绑定/标签不匹配/失效）。
        admitted_probe_ids = {line["探头编号"] for line in lines}
        excluded_probe_ids = {item["探头编号"] for item in excluded}
        for probe in probes:
            if (probe["库区"] != zone
                    or probe["探头编号"] in admitted_probe_ids
                    or probe["探头编号"] in excluded_probe_ids):
                continue
            readings = self._readings_in_window(
                probe["探头编号"], start_dt, end_dt)
            if not readings:
                continue
            binding = self._active_binding(probe["探头编号"])
            if binding is None:
                reason = "无有效标签绑定，未经许可不得交付"
            elif binding.get("标签值") not in label_set:
                reason = f"当前标签为 {binding.get('标签值')}，不在所选标签范围内"
            elif probe.get("探头状态") != "有效":
                reason = "探头已失效，不具备交付资格"
            else:
                continue
            excluded.append({
                "探头编号": probe["探头编号"], "库区": zone,
                "标签": binding.get("标签值", "") if binding else "",
                "原因": reason,
            })

        if not lines:
            return {
                "ok": False,
                "message": "审定后无可交付的探头读数，请调整标签或时间段",
                "excluded": excluded,
                "unmatched_labels": unmatched_labels,
            }

        table = store.rows("sampling_receipt")
        next_id = max((int(row.get("id", 0)) for row in table), default=0) + 1
        receipt = {
            "id": next_id,
            "单据编号": f"SCR-{next_id:04d}",
            "库区": zone,
            "标签列表": labels,
            "时间开始": start,
            "时间结束": end,
            "创建时间": _now(),
            "签收时间": "",
            "状态": RECEIPT_STATES[0],
            "lines": lines,
            "excluded": excluded,
            "unmatched_labels": unmatched_labels,
            "统计": self._count_lines(lines),
        }
        table.append(receipt)
        return {
            "ok": True,
            "message": f"取样签收单 {receipt['单据编号']} 已创建，审定通过 {len(lines)} 行",
            "receipt": receipt,
        }

    # ---------- 签收：与解绑等资格变更相交时的冲突处理 ----------

    def sign_lines(self, receipt_id: int, line_ids: list[int]) -> dict[str, Any]:
        receipt = self._find_receipt(receipt_id)
        if receipt is None:
            return {"ok": False, "message": f"签收单 {receipt_id} 不存在"}
        if not line_ids:
            return {"ok": False, "message": "未选择任何签收行"}

        signed: list[int] = []
        withdrawn: list[dict[str, Any]] = []
        skipped: list[int] = []
        not_found: list[int] = []
        for line in receipt["lines"]:
            line_id = int(line["line_id"])
            if line_id not in line_ids:
                continue
            if line["行状态"] == LINE_SIGNED:
                skipped.append(line_id)
                continue
            if line["行状态"] == LINE_WITHDRAWN:
                withdrawn.append({"line_id": line_id, "原因": line.get("退出原因", "")})
                continue
            eligible, reason = self._revalidate(line)
            if eligible:
                line["行状态"] = LINE_SIGNED
                line["签收时间"] = _now()
                signed.append(line_id)
            else:
                line["行状态"] = LINE_WITHDRAWN
                line["退出时间"] = _now()
                line["退出原因"] = reason
                withdrawn.append({"line_id": line_id, "原因": reason})
        existing = {int(line["line_id"]) for line in receipt["lines"]}
        not_found = [lid for lid in line_ids if lid not in existing]

        self._refresh_eligibility(receipt)
        self._apply_receipt_state(receipt)

        conflict = bool(withdrawn)
        if signed:
            message = f"成功签收 {len(signed)} 行"
            if conflict:
                message += f"；{len(withdrawn)} 行因资格变化已退出，请刷新页面核对"
            ok = True
        else:
            message = "所选行均不具备签收资格，未产生有效签收"
            ok = False
        return {
            "ok": ok,
            "conflict": conflict,
            "message": message,
            "signed": signed,
            "withdrawn": withdrawn,
            "skipped": skipped,
            "not_found": not_found,
            "receipt": receipt,
        }

    # ---------- 异常补领 ----------

    def reissue_lines(self, receipt_id: int, line_ids: list[int]) -> dict[str, Any]:
        receipt = self._find_receipt(receipt_id)
        if receipt is None:
            return {"ok": False, "message": f"签收单 {receipt_id} 不存在"}
        if not line_ids:
            return {"ok": False, "message": "未选择任何补领行"}

        restored: list[int] = []
        rejected: list[dict[str, Any]] = []
        not_found: list[int] = []
        existing = {int(line["line_id"]): line for line in receipt["lines"]}
        for line_id in line_ids:
            line = existing.get(line_id)
            if line is None:
                not_found.append(line_id)
                continue
            if line["行状态"] != LINE_WITHDRAWN:
                rejected.append({
                    "line_id": line_id,
                    "原因": f"仅已退出行可补领，当前状态为 {line['行状态']}",
                })
                continue
            eligible, reason = self._revalidate(line)
            if not eligible:
                rejected.append({"line_id": line_id, "原因": reason})
                continue
            binding = self._active_binding(line["探头编号"])
            line["行状态"] = LINE_CLAIMABLE
            line["退出时间"] = ""
            line["退出原因"] = ""
            line["补领次数"] = int(line.get("补领次数", 0)) + 1
            line["备注"] = (
                f"异常补领通过（第 {line['补领次数']} 次），"
                f"绑定快照刷新为 {binding.get('关系编号', '')} / 版本 {binding.get('标签版本', '')}"
            )
            self._apply_binding_snapshot(line, binding)
            restored.append(line_id)

        self._apply_receipt_state(receipt)
        return {
            "ok": bool(restored),
            "message": f"补领通过 {len(restored)} 行，未通过 {len(rejected)} 行",
            "restored": restored,
            "rejected": rejected,
            "not_found": not_found,
            "receipt": receipt,
        }

    # ---------- 下载：内容以实际获准范围为准 ----------

    def receipt_csv(self, receipt_id: int) -> tuple[str, str] | None:
        """返回 (文件名, CSV 文本)；行状态列保证旧链接内容与实际获准签收一致。"""
        receipt = self._find_receipt(receipt_id)
        if receipt is None:
            return None
        self._refresh_eligibility(receipt)
        header = [
            "行号", "单据编号", "库区", "标签", "探头编号", "读数编号",
            "时段开始", "时段结束", "读数均值", "读数单位",
            "绑定关系编号", "标签版本", "绑定时间", "行状态", "签收时间",
            "退出原因", "补领次数", "备注",
        ]
        lines = [",".join(header)]
        for line in receipt["lines"]:
            row = [
                line["line_id"], receipt["单据编号"], receipt["库区"], line["标签"],
                line["探头编号"], line["读数编号"], line["时段开始"], line["时段结束"],
                line.get("读数均值", ""), line.get("读数单位", ""),
                line.get("关系编号", ""), line.get("标签版本", ""),
                line.get("绑定时间", ""), line["行状态"], line.get("签收时间", ""),
                line.get("退出原因", ""), line.get("补领次数", 0), line.get("备注", ""),
            ]
            lines.append(",".join(self._csv_cell(value) for value in row))
        return f"{receipt['单据编号']}.csv", "\n".join(lines) + "\n"

    # ---------- 内部工具 ----------

    def _find_receipt(self, receipt_id: int) -> dict[str, Any] | None:
        for row in store.rows("sampling_receipt"):
            if int(row.get("id", 0)) == int(receipt_id):
                return row
        return None

    def _find_probe(self, probe_id: str) -> dict[str, Any] | None:
        for row in store.rows("probe"):
            if row.get("探头编号") == probe_id:
                return row
        return None

    def _active_binding(self, probe_id: str) -> dict[str, Any] | None:
        """探头当前有效的质检标签绑定；已解绑/待确认均不视为有效。"""
        for row in store.rows("tag_binding"):
            if (row.get("设备编号") == probe_id
                    and row.get("标签键") == QC_TAG_KEY
                    and row.get("status") == "已绑定"):
                return row
        return None

    def _readings_in_window(
        self, probe_id: str, start_dt: datetime, end_dt: datetime
    ) -> list[dict[str, Any]]:
        result = []
        for row in store.rows("probe_reading"):
            if row.get("探头编号") != probe_id:
                continue
            try:
                period_start = _parse_dt(row["时段开始"])
            except (KeyError, ValueError, TypeError):
                continue
            if start_dt <= period_start <= end_dt:
                result.append(row)
        return sorted(result, key=lambda item: item["时段开始"])

    def _build_line(
        self,
        line_id: int,
        probe: dict[str, Any],
        binding: dict[str, Any],
        reading: dict[str, Any],
    ) -> dict[str, Any]:
        line = {
            "line_id": line_id,
            "库区": probe["库区"],
            "探头编号": probe["探头编号"],
            "标签": binding.get("标签值", ""),
            "读数编号": reading.get("读数编号", ""),
            "时段开始": reading.get("时段开始", ""),
            "时段结束": reading.get("时段结束", ""),
            "读数均值": reading.get("读数均值", ""),
            "读数单位": reading.get("读数单位", ""),
            "行状态": LINE_CLAIMABLE,
            "签收时间": "",
            "退出时间": "",
            "退出原因": "",
            "补领次数": 0,
            "备注": "",
        }
        self._apply_binding_snapshot(line, binding)
        return line

    @staticmethod
    def _apply_binding_snapshot(line: dict[str, Any], binding: dict[str, Any]) -> None:
        line["关系编号"] = binding.get("关系编号", "")
        line["标签键"] = binding.get("标签键", QC_TAG_KEY)
        line["标签值"] = binding.get("标签值", "")
        line["标签版本"] = binding.get("标签版本", "")
        line["绑定时间"] = binding.get("绑定时间", "")

    def _revalidate(self, line: dict[str, Any]) -> tuple[bool, str]:
        """签收/补领前重新审定：库区、探头有效性、有效绑定、标签归属均须保持。"""
        probe = self._find_probe(line["探头编号"])
        if probe is None:
            return False, "探头档案已不存在"
        if probe["库区"] != line["库区"]:
            return False, f"探头已转移至 {probe['库区']}，超出本单库区范围"
        if probe.get("探头状态") != "有效":
            return False, "探头已失效，交付资格收回"
        binding = self._active_binding(line["探头编号"])
        if binding is None:
            return False, "探头标签已解绑，交付资格收回"
        if binding.get("标签值") != line["标签"]:
            return False, (
                f"探头标签已由 {line['标签']} 变更为 {binding.get('标签值')}，"
                "交付资格收回"
            )
        return True, ""

    def _refresh_eligibility(self, receipt: dict[str, Any]) -> None:
        """旧链接刷新/每次操作后重审：仅处理可领取行，已签收行冻结为历史事实。"""
        for line in receipt["lines"]:
            if line["行状态"] != LINE_CLAIMABLE:
                continue
            eligible, reason = self._revalidate(line)
            if not eligible:
                line["行状态"] = LINE_WITHDRAWN
                line["退出时间"] = _now()
                line["退出原因"] = reason
        self._apply_receipt_state(receipt)

    @staticmethod
    def _count_lines(lines: list[dict[str, Any]]) -> dict[str, int]:
        return {
            LINE_CLAIMABLE: sum(1 for line in lines if line["行状态"] == LINE_CLAIMABLE),
            LINE_SIGNED: sum(1 for line in lines if line["行状态"] == LINE_SIGNED),
            LINE_WITHDRAWN: sum(1 for line in lines if line["行状态"] == LINE_WITHDRAWN),
            "total": len(lines),
        }

    def _apply_receipt_state(self, receipt: dict[str, Any]) -> None:
        """按行状态统一回写单据头状态：存在退出/可领取行时不允许提前完成。"""
        receipt["统计"] = self._count_lines(receipt["lines"])
        stats = receipt["统计"]
        if stats[LINE_SIGNED] == 0:
            receipt["状态"] = RECEIPT_STATES[0]
        elif stats[LINE_SIGNED] == stats["total"]:
            # 全部行均已取得有效签收：完成态不因后续刷新而降级
            receipt["状态"] = RECEIPT_STATES[2]
            if not receipt.get("签收时间"):
                receipt["签收时间"] = _now()
        else:
            # 资格缩小后原单据仍可继续：部分签收（含已退出场景）
            receipt["状态"] = RECEIPT_STATES[1]

    @staticmethod
    def _csv_cell(value: Any) -> str:
        text = str(value if value is not None else "")
        if any(char in text for char in (",", '"', "\n")):
            text = '"' + text.replace('"', '""') + '"'
        return text


sampling_receipt_service = SamplingReceiptService()
