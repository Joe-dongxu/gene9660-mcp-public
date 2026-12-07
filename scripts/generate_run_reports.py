"""Create two evidence-based reports and matplotlib plots of a recorded run.

This is an offline reader: it never connects hardware or changes source journals.
Use --final only after the controller process has finished. Missing MCP evidence
is explicitly reported as not supplied, never silently counted as passing.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import re

from analyze_functional_trial import (
    TEMPERATURE_FIELDS, analyze, analyze_fluorescence, analyze_native_fluorescence, describe_program, read_journal, timestamp,
)


LOCAL_ZONE = timezone(timedelta(hours=8), "Asia/Shanghai")
LABELS = {
    "left_temperature_c": "左侧传感器", "middle_temperature_c": "中部传感器",
    "right_temperature_c": "右侧传感器", "cover_temperature_c": "热盖传感器",
    "target_temperature_c": "模块目标值",
}
CHECK_LABELS = {
    "normal_d_packet_body1_0x30": "收到正常程序结束包（d，body[1]=0x30）",
    "native_stop_reason_completed": "原厂控制器停止原因为 Completed",
    "native_run_state_code_2": "原厂运行状态码为 2（完成）",
    "native_run_returned": "运行调用已返回",
    "actual_program_metadata_valid": "实际程序元数据有效",
    "exactly_one_run_invocation": "日志中只有一次运行调用",
    "all_programmed_targets_observed": "全部程序目标温度均已出现",
    "preheat_stage_observed": "恒温段有真实温度包",
    "all_cycle_steps_observed": "每个循环的每个步骤均有真实温度包",
    "programmed_cycle_count_reported": "仪器报告的总循环数与程序一致",
    "native_completed_functional_run": "原厂宿主最终完成检查通过",
    "no_stop_requested": "没有中途请求停止",
    "no_run_error": "运行调用没有异常",
    "no_reported_native_fault": "原厂控制器故障值为 None",
    "no_raw_fault_reports": "没有收到原始故障上报包",
    "no_instrumentation_errors": "观察、记录和关闭未报错",
    "temperature_packets_decoded": "收到温度包且全部可解析",
    "no_unfinished_journal_line": "原始日志末行完整",
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local_time(value: str | None) -> str:
    return timestamp(value).astimezone(LOCAL_ZONE).strftime("%Y-%m-%d %H:%M:%S") if value else "未记录"


def number(value, decimals=1) -> str:
    return f"{value:.{decimals}f}" if isinstance(value, (int, float)) and not isinstance(value, bool) else "未记录"


def safe_cell(value) -> str:
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return str(value).replace("|", "\\|").replace("\n", " ")


def packet_accounting(summary: dict) -> str:
    counts = summary.get("packet_command_counts", {})
    labels = {"t": "温度 t", "l": "荧光原始 l", "d": "结束 d"}
    parts = " + ".join(f"{count} 个{labels.get(command, command)}包" for command, count in counts.items())
    return (f"运行调用后的原始接收总包数：{summary.get('received_packet_count', '未记录')} = {parts or '无接收包'}。"
            f"宿主 observed_packets 为全部命令包计数（本次 {summary.get('native_observed_packet_count', '未记录')}），"
            "温度 CSV 仅使用有效 t 包，荧光数据单独从 l 包解析；结束 d 包不计为测量。")


def evidence_cell(value) -> str:
    """Condense only the known, large native runtime/result structure."""
    if isinstance(value, dict) and isinstance(value.get("host_summary"), dict):
        host = value["host_summary"]
        if {"raw_packet_count", "decoded_value_count", "observed_cycle_indices", "observed_channel_indices"}.issubset(host) and "independent_wire_audit" in value:
            wire, sidecar = value.get("independent_wire_audit", {}), value.get("native_values_file_audit", {})
            matching = bool(wire.get("decoded_record_fingerprints")) and wire.get("decoded_record_fingerprints") == sidecar.get("decoded_record_fingerprints")
            return safe_cell(f"真实 l 包 {host['raw_packet_count']}；原始槽值 {host['decoded_value_count']}；循环 {len(host['observed_cycle_indices'])}；原始通道 {host['observed_channel_indices']}；"
                             f"独立解码与侧存档指纹一致 {matching}；[原始侧存档](fluorescence.raw.jsonl) SHA256 {value.get('raw_values_file_sha256', '未记录')}。"
                             "[完整 MCP 审计](mcp_test.json)。")
        if {"capture_succeeded", "processed_data_return_verified", "record_count", "value_count", "run_flr_intensity_version_end"}.issubset(host) and "output_file_sha256" in value:
            return safe_cell(f"原厂处理后记录 {value.get('record_count', host['record_count'])}；Intensity 值 {value.get('value_count', host['value_count'])}；"
                             f"版本 {host['run_flr_intensity_version_end']}；处理后链验证 {host['processed_data_return_verified']}；"
                             f"[原厂模型快照](fluorescence.native.json) SHA256 {value['output_file_sha256']}。"
                             "[完整 MCP 审计](mcp_test.json)。")
    if isinstance(value, dict) and set(value) == {"expected_cycles", "expected_channels", "observed_cycles", "observed_channels"}:
        return safe_cell(f"观测/预期循环数 {len(value['observed_cycles'])}/{len(value['expected_cycles'])}；"
                         f"实际通道 {value['observed_channels']}，预期 {value['expected_channels']}；[完整循环索引](mcp_test.json)。")
    runtime_keys = {"run_invoked", "run_returned", "observed_packets", "run_state", "wire_runtime"}
    if isinstance(value, dict) and runtime_keys.issubset(value) and len(json.dumps(value, ensure_ascii=False)) > 600:
        wire = value.get("wire_runtime") or {}
        text = (f"状态 {value.get('run_state')}；调用返回 {value.get('run_returned')}；"
                f"停止原因 {value.get('stop_reason')}；故障 {value.get('fault')}；"
                f"接收总包 {value.get('observed_packets')}；"
                f"模块左/中/右 {wire.get('left_temperature_c', '未知')}/{wire.get('middle_temperature_c', '未知')}/{wire.get('right_temperature_c', '未知')}℃；"
                f"目标 {wire.get('target_temperature_c', '未知')}℃；循环索引 {wire.get('cycle_index', '未知')}，总循环 {wire.get('cycle_count', '未知')}")
        if "completed_functional_run" in value:
            text += f"；宿主完成判定 {value['completed_functional_run']}"
        return safe_cell(text + "。全字段见 mcp_test.json。")
    return safe_cell(value)


def normalized_checks(evidence: dict) -> list[dict]:
    checks = evidence.get("checks", [])
    if isinstance(checks, list):
        return [item if isinstance(item, dict) else {"name": str(item), "status": "未分类"} for item in checks]
    if isinstance(checks, dict):
        return [dict(value, name=name) if isinstance(value, dict) else
                {"name": name, "status": "passed" if value is True else "failed" if value is False else value}
                for name, value in checks.items()]
    return []


def deployment_evidence(invocation: dict, mcp: dict) -> dict:
    """Use fingerprints returned by the actual prepare tool, bound to this run."""
    preparation = mcp.get("preparation")
    if isinstance(preparation, dict) and isinstance(preparation.get("deployment"), dict):
        expected_id, expected_program = invocation.get("prepared_id"), invocation.get("program_sha256")
        if expected_id is not None and preparation.get("prepared_id") != expected_id:
            raise ValueError("MCP preparation id differs from the actual run invocation")
        if expected_program is not None and preparation.get("program_sha256") != expected_program:
            raise ValueError("MCP preparation program hash differs from the actual run invocation")
        deployment = preparation["deployment"]
        return {
            "source": "实际 MCP prepare_thermal_run 响应 preparation.deployment（见 mcp_test.json）",
            "prepared_id": preparation.get("prepared_id"),
            "program_sha256": preparation.get("program_sha256"),
            "executable": deployment.get("executable"),
            "executable_sha256": deployment.get("executable_sha256"),
            "source_sha256": deployment.get("source_sha256"),
            "shadow_manifest_sha256": deployment.get("shadow_manifest_sha256"),
            "shadow_info_sha256": deployment.get("shadow_info_sha256"),
            "verified_input_file_count": len(deployment.get("verified_input_files", [])),
        }
    return {
        "source": "原始 invocation.json（旧版宿主记录）",
        "executable_sha256": invocation.get("executable_sha256"),
        "source_sha256": invocation.get("source_sha256"),
        "verified_input_file_count": None,
    }


def optional_preparation_snapshot(invocation: dict) -> tuple[Path | None, bytes | None]:
    """Resolve only an ID-derived prepared path inside this repository."""
    prepared_id = invocation.get("prepared_id")
    if not isinstance(prepared_id, str) or not re.fullmatch(r"[0-9a-f]{32}", prepared_id):
        return None, None
    root = Path(__file__).resolve().parents[1]
    path = (root / "runtime/thermal_runs/prepared" / prepared_id / "preparation.json").resolve()
    if not path.is_relative_to(root):
        raise ValueError("Prepared metadata path resolves outside the project")
    if not path.is_file():
        return None, None
    content = path.read_bytes()
    document = json.loads(content.decode("utf-8-sig"))
    if document.get("prepared_id") != prepared_id or document.get("program_sha256") != invocation.get("program_sha256"):
        raise ValueError("Prepared metadata does not match this run invocation")
    return path, content


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def make_plots(rows: list[dict], summary: dict, output: Path, historical: bool) -> list[str]:
    # Deliberately require a standard scientific plotting package; do not replace
    # real observations with an illustration when the dependency is unavailable.
    os.environ.setdefault("MPLCONFIGDIR", str(Path(__file__).resolve().parents[1] / "runtime/matplotlib_report_cache"))
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.font_manager import FontProperties

    if not rows:
        return []
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc"
    if font_path.exists():
        font = FontProperties(fname=str(font_path))
        plt.rcParams["font.family"] = font.get_name()
    plt.rcParams.update({"axes.unicode_minus": False, "font.size": 10,
                         "svg.fonttype": "path", "axes.spines.top": False,
                         "axes.spines.right": False})
    figure, axes = plt.subplots(3, 1, figsize=(13.2, 10), gridspec_kw={"height_ratios": [2.2, 1, 1.4]})
    x = [row["elapsed_seconds"] / 60 for row in rows]
    colors = ("#226cbd", "#d47a22", "#29956d")
    for field, color in zip(TEMPERATURE_FIELDS[:3], colors):
        axes[0].plot(x, [r[field] for r in rows], label=LABELS[field], color=color, linewidth=1.0, alpha=.9)
    axes[0].step(x, [r["target_temperature_c"] for r in rows], where="post", color="#4c566a", linestyle="--", linewidth=1.0, label="模块目标值")
    axes[0].set(ylabel="仪器上报温度 / ℃", title="模块温度与程序目标（真实接收数据）")
    axes[0].legend(loc="lower right", ncol=4, frameon=False)
    axes[1].plot(x, [r["cover_temperature_c"] for r in rows], color="#ad5898", linewidth=1.1, label="热盖传感器")
    program = summary.get("program") or {}
    cover = program.get("cover_temperature_c", program.get("cover_c"))
    if isinstance(cover, (int, float)):
        axes[1].axhline(cover, color="#696969", linestyle="--", linewidth=.9, label=f"热盖设定 {cover:g}℃")
    axes[1].set(ylabel="热盖上报温度 / ℃", xlabel="自运行调用开始的时间 / 分钟")
    axes[1].legend(loc="best", frameon=False)
    final_index = (summary.get("program_requirements") or {}).get("cycles", 1) - 1
    detail = [r for r in rows if r["stage_raw"] == 1 and r["cycle_index"] == final_index]
    if detail:
        anchor = detail[0]["elapsed_seconds"]
        detail_x = [r["elapsed_seconds"] - anchor for r in detail]
        for field, color in zip(TEMPERATURE_FIELDS[:3], colors):
            axes[2].plot(detail_x, [r[field] for r in detail], color=color, label=LABELS[field], linewidth=1.2)
        axes[2].step(detail_x, [r["target_temperature_c"] for r in detail], where="post", color="#4c566a", linestyle="--", label="模块目标值")
        axes[2].set(title=f"第 {final_index + 1} 个循环的真实观测", xlabel="自该循环首个数据包开始 / 秒", ylabel="模块温度 / ℃")
    else:
        axes[2].text(.5, .5, "尚无末循环数据，不绘制预测曲线", ha="center", va="center", transform=axes[2].transAxes)
    for axis in axes:
        axis.grid(alpha=.2)
    label = "历史离线验证" if historical else "本次仪器运行"
    figure.suptitle(f"{label} · {summary['instrument'].get('serial_no', '序列号未记录')}\n"
                   + describe_program(summary.get("program")), fontsize=13)
    figure.text(.015, .012, "仅内部温度传感器观测；荧光另见独立图表；无 Ct/扩增判定；连线不代表额外测量。" if summary.get("fluorescence", {}).get("requested") else "仅内部温度传感器观测；无荧光采集、无 Ct/扩增判定；各曲线连线不代表额外测量。", fontsize=9, color="#555")
    figure.tight_layout(rect=(0, .035, 1, .94))
    paths = []
    for suffix in ("png", "svg"):
        path = output / f"temperature.{suffix}"
        figure.savefig(path, dpi=180, metadata={"Description": "Instrument-reported temperature observations; no fluorescence data"} if suffix == "svg" else None)
        paths.append(path.name)
    plt.close(figure)
    return paths


def make_fluorescence_outputs(packets: list[dict], summary: dict, output: Path, historical: bool) -> list[str]:
    """Export all observed ADC readings and plot explicitly labelled summaries."""
    fluorescence = summary["fluorescence"]
    if not fluorescence["requested"] and not fluorescence["received_l_packet_count"]:
        return []
    packet_fields = ["packet_index", "source_event_index", "observed_at", "elapsed_seconds", "stage_raw", "cycle_index", "channel_raw", "temperature_c", "channel_temperature_c", "body_length", "body_sha256", "well_count", "samples_per_well", "gain_raw", "coefficient_k_raw", "raw_adc_value_count", "raw_adc_minimum", "raw_adc_maximum"]
    write_csv(output / "fluorescence_packets.csv", packets, packet_fields)
    write_csv(output / "fluorescence_coverage.csv", fluorescence["expected_channel_cycle_points"], ["program_stage_index", "stage_raw", "cycle_index", "channel_raw", "requested_step_indices", "observed_packet_count", "observed"])

    def adc_rows():
        for packet in packets:
            for well_index, values in enumerate(packet["raw_readings"]):
                for sample_index, value in enumerate(values):
                    yield {**{field: packet[field] for field in ("packet_index", "source_event_index", "observed_at", "stage_raw", "cycle_index", "channel_raw", "gain_raw", "coefficient_k_raw")},
                           "well_index_raw": well_index, "well_label": packet["well_labels"][well_index] if packet["well_labels"] else "",
                           "sample_index_raw": sample_index, "raw_adc_value": value}
    write_csv(output / "fluorescence_adc.csv", adc_rows(), ["packet_index", "source_event_index", "observed_at", "stage_raw", "cycle_index", "channel_raw", "well_index_raw", "well_label", "sample_index_raw", "raw_adc_value", "gain_raw", "coefficient_k_raw"])
    wells = []
    for packet in packets:
        for well_index, values in enumerate(packet["raw_readings"]):
            wells.append({**{field: packet[field] for field in ("packet_index", "observed_at", "stage_raw", "cycle_index", "channel_raw", "gain_raw", "coefficient_k_raw")},
                          "well_index_raw": well_index, "well_label": packet["well_labels"][well_index] if packet["well_labels"] else "",
                          "observed_sample_count": len(values), "raw_adc_mean": sum(values) / len(values),
                          "raw_adc_minimum": min(values), "raw_adc_maximum": max(values)})
    write_csv(output / "fluorescence_well_summary.csv", wells, ["packet_index", "observed_at", "stage_raw", "cycle_index", "channel_raw", "well_index_raw", "well_label", "observed_sample_count", "raw_adc_mean", "raw_adc_minimum", "raw_adc_maximum", "gain_raw", "coefficient_k_raw"])
    if not packets:
        return []
    import numpy as np
    from matplotlib import pyplot as plt
    groups = sorted({(packet["stage_raw"], packet["channel_raw"]) for packet in packets})
    figure, axes = plt.subplots(4, 3, figsize=(15, 12.5))
    axes = axes.ravel()
    channel_labels = fluorescence["configuration"].get("channel_labels", {})
    for group_index, (stage, channel) in enumerate(groups):
        group = [packet for packet in packets if packet["stage_raw"] == stage and packet["channel_raw"] == channel]
        expected_cycles = [point["cycle_index"] for point in fluorescence["expected_channel_cycle_points"] if point["stage_raw"] == stage and point["channel_raw"] == channel]
        cycles = list(range(min([packet["cycle_index"] for packet in group] + expected_cycles), max([packet["cycle_index"] for packet in group] + expected_cycles) + 1))
        x = np.asarray(cycles) + 1
        label = channel_labels.get(str(channel), channel_labels.get(channel, f"原始通道 {channel}"))
        color = plt.get_cmap("tab10")(group_index % 10)
        for slot in range(11):
            medians, minima, maxima = [], [], []
            for cycle in cycles:
                matches = [packet for packet in group if packet["cycle_index"] == cycle]
                if len(matches) == 1:
                    values = [readings[slot] for readings in matches[0]["raw_readings"]]
                    medians.append(float(np.median(values)))
                    minima.append(min(values))
                    maxima.append(max(values))
                else:
                    medians.append(np.nan)
                    minima.append(np.nan)
                    maxima.append(np.nan)
                    # Preserve repeated acquisitions as separate observed dots.
                    for packet in matches:
                        values = [readings[slot] for readings in packet["raw_readings"]]
                        axes[slot].scatter([cycle + 1], [float(np.median(values))], marker="x", color=color)
            axis = axes[slot]
            axis.fill_between(x, minima, maxima, color=color, alpha=.16)
            axis.plot(x, medians, "o-", color=color, markersize=2.6, linewidth=1.1, label=f"{label}/raw {channel}/stage {stage}")
            axis.set(title=f"原始采样槽 sample_index = {slot}", xlabel="循环编号（从 1 开始）", ylabel="原始槽值（整数，非 RFU）")
            axis.grid(alpha=.2)
        axes[11].step([packet["cycle_index"] + 1 for packet in group], [packet["gain_raw"] for packet in group], where="post", color=color, label=f"{label} gain_raw")
        k_packets = [packet for packet in group if packet["coefficient_k_raw"] is not None]
        if k_packets:
            axes[11].step([packet["cycle_index"] + 1 for packet in k_packets], [packet["coefficient_k_raw"] for packet in k_packets], where="post", color=color, linestyle="--", label=f"{label} coefficient_k_raw")
    axes[0].legend(frameon=False, fontsize=8)
    axes[11].set(title="逐包增益 / k 原始字段", xlabel="循环编号（从 1 开始）", ylabel="原始字段数值")
    axes[11].legend(frameon=False, fontsize=8)
    axes[11].grid(alpha=.2)
    figure.suptitle(("历史离线验证 · " if historical else "") + "原始 11 采样槽诊断附图（槽含义未判定） · " + str(summary.get("instrument", {}).get("serial_no", "未知序列号")), fontsize=14)
    figure.text(.015, .012, "每槽单独统计跨孔中位数（点线）及最小—最大值（阴影）；不跨槽求均值作信号，不补零或插值。增益变化影响原始值。", fontsize=9, color="#555")
    figure.tight_layout(rect=(0, .04, 1, .955))
    paths = []
    for extension in ("png", "svg"):
        path = output / f"fluorescence.{extension}"
        figure.savefig(path, dpi=180)
        paths.append(path.name)
    plt.close(figure)
    return paths


def make_native_fluorescence_outputs(rows: list[dict], summary: dict, output: Path, historical: bool) -> list[str]:
    if not summary["fluorescence"].get("requested"):
        return []
    write_csv(output / "fluorescence_native.csv", rows, ["record_index", "stage_index", "cycle_index", "channel_index", "well_index_raw", "native_intensity", "native_raw_intensity_processed", "channel_temperature_c", "is_calibrated"])
    native = summary["fluorescence"].get("native_processed_data", {})
    write_csv(output / "fluorescence_native_coverage.csv", native.get("coverage", []), ["program_stage_index", "cycle_index", "channel_raw", "record_count", "observed"])
    if not rows:
        return []
    import numpy as np
    from matplotlib import pyplot as plt
    groups = sorted({(row["stage_index"], row["channel_index"]) for row in rows})
    figure, axes = plt.subplots(len(groups), 2, figsize=(14, 4.5 * len(groups)), squeeze=False)
    channel_labels = summary["fluorescence"]["configuration"].get("channel_labels", {})
    for group_index, (stage, channel) in enumerate(groups):
        group = [row for row in rows if row["stage_index"] == stage and row["channel_index"] == channel]
        well_indices = sorted({row["well_index_raw"] for row in group})
        expected_cycles = [point["cycle_index"] for point in native.get("coverage", []) if point["program_stage_index"] == stage and point["channel_raw"] == channel]
        cycles = list(range(min([row["cycle_index"] for row in group] + expected_cycles), max([row["cycle_index"] for row in group] + expected_cycles) + 1))
        for column, (field, title, color) in enumerate((("native_intensity", "原厂 Intensity", "#246a9c"), ("native_raw_intensity_processed", "原厂 RawIntensity（同属处理后值）", "#a36d2e"))):
            matrix = np.full((len(well_indices), len(cycles)), np.nan)
            for wi, well in enumerate(well_indices):
                for ci, cycle in enumerate(cycles):
                    matches = [row[field] for row in group if row["well_index_raw"] == well and row["cycle_index"] == cycle]
                    if len(matches) == 1:
                        matrix[wi, ci] = matches[0]
            x = np.asarray(cycles) + 1
            axis = axes[group_index, column]
            for values in matrix:
                axis.plot(x, values, color=color, alpha=.12, linewidth=.7)
            medians = [np.median(matrix[np.isfinite(matrix[:, i]), i]) if np.isfinite(matrix[:, i]).any() else np.nan for i in range(len(cycles))]
            axis.plot(x, medians, "o-", color=color, markersize=3.5, linewidth=1.3, label="孔值中位数；浅线为单孔")
            label = channel_labels.get(str(channel), channel_labels.get(channel, f"通道 {channel}"))
            axis.set(title=f"{label} / channel {channel} · 阶段 {stage}\n{title}", xlabel="循环编号（显示从 1 开始）", ylabel="原厂处理后数值（单位未确认）")
            axis.legend(frameon=False)
            axis.grid(alpha=.2)
    figure.suptitle(("历史离线验证 · " if historical else "") + "原厂处理后空载背景观测（非 ADC、非 RFU、非 Ct） · " + str(summary.get("instrument", {}).get("serial_no", "未知序列号")), fontsize=14)
    figure.text(.015, .012, "原厂运行算法及保存/平滑链返回的数值；不以 RawIntensities 名称将其解释为串口 ADC。缺失不补零或插值。", fontsize=9, color="#555")
    figure.tight_layout(rect=(0, .05, 1, .91))
    paths = []
    for extension in ("png", "svg"):
        path = output / f"fluorescence_native.{extension}"
        figure.savefig(path, dpi=180)
        paths.append(path.name)
    plt.close(figure)
    return paths


def fluorescence_report_lines(summary: dict) -> list[str]:
    data = summary.get("fluorescence", {})
    if not data.get("requested") and not data.get("received_l_packet_count"):
        return ["## 荧光采集", "", "本次关闭荧光采集，没有荧光测量或 Ct 结果。", ""]
    status = {"complete": "原始采集数据接收及覆盖已验证", "incomplete": "原始采集数据尚未满足全部独立判据", "in_progress": "采集中快照，尚不能给出最终采集结论", "not_requested": "未请求采集"}.get(data.get("status"), "未判定")
    configuration = data.get("configuration", {})
    lines = ["## 荧光采集与数据完整性", "", f"**{status}。** 温控完成与荧光采集分别判定。", "",
             f"程序请求采集：{data.get('requested')}；实际收到 l 包：{data.get('received_l_packet_count')}；成功独立解析：{data.get('decoded_packet_count')}；"
             f"原始 ADC 数值：{data.get('raw_adc_value_count')}。", "",
             f"预期原始通道：{configuration.get('expected_channels_raw', '未记录')}；通道名称映射：{safe_cell(configuration.get('channel_labels', {}))}；"
             f"实际通道：{data.get('observed_channels_raw')}。本次范围不扩展为所有六通道验收。", "",
             f"通道—循环覆盖：{data.get('covered_expected_point_count')}/{data.get('expected_point_count')}；"
             f"实际孔数：{data.get('observed_well_counts')}；每孔原始读数数：{data.get('observed_samples_per_well')}；"
             f"l 包长度：{data.get('observed_body_lengths')} 字节。", "",
             f"解析所用原厂特征：{safe_cell(data.get('native_profile'))}；没有依据包长猜测仪器特征。", "",
             f"配置快照阶段：{data.get('configuration_snapshot_phase', '未记录')}；观测时间：{local_time(data.get('configuration_observed_at'))}（Asia/Shanghai）。"
             "原始配置中的 hardware_acquisition_verified 记录该时点状态，最终数据返回结论使用下列独立终态判据。", "",
             f"逐包 gain_raw 观测值：{data.get('observed_gain_raw_values')}；coefficient_k_raw：{data.get('observed_coefficient_k_raw_values')}；"
             f"增益或 k 是否变化：{data.get('gain_or_k_changes_observed')}。ADC 随循环的趋势包含可能的增益变化，不作扩增或定量解释。", "",
             "| 独立采集判据 | 已满足 |", "|---|---|"]
    names = {"acquisition_requested_in_actual_program": "实际执行程序开启采集", "explicit_native_feature_profile": "原厂特征明确",
             "expected_channels_explicit": "采集通道明确", "stage_index_mapping_verified": "原始阶段到程序阶段映射有证据",
             "one_acquisition_step_per_stage_unambiguous": "每阶段只有一个采集步，可归属循环",
             "real_l_packet_received": "实际收到荧光原始包", "all_received_l_packets_decoded": "所有荧光包可解析",
             "valid_well_and_sample_dimensions": "孔数及每孔 11 值维度有效", "all_expected_channel_cycle_points_observed": "全部预期通道—循环有数据",
             "no_duplicate_channel_cycle_points": "没有重复通道—循环点", "no_unexpected_channel_cycle_points": "没有预期之外的通道—循环点"}
    for name, passed in data.get("checks", {}).items():
        lines.append(f"| {names.get(name, name)} | {'是' if passed else '否'} |")
    lines.append("")
    if data.get("decoded_packet_count"):
        raw_plot_lines = ["### 原始 11 采样槽诊断附图", "", "![原始11采样槽诊断](fluorescence.png)", "", "[采样槽诊断 SVG](fluorescence.svg) · [完整原始值 CSV](fluorescence_adc.csv) · [荧光包明细](fluorescence_packets.csv) · [跨槽算术摘要（不作信号）](fluorescence_well_summary.csv) · [采集覆盖](fluorescence_coverage.csv)", "",
                          "每个 sample_index 单独展示跨孔中位数及最小—最大值，不混合 11 槽求均值作信号；槽的物理含义未判定。增益/k 字段单独展示，缺失不补零、不插值。", ""]
    else:
        raw_plot_lines = ["", "尚无可解析的原始荧光测量，不绘制预测曲线。原始 l 包仍保留在来源日志中。", ""]
    lines += ["空载数据仅为背景观测。每孔 11 个串口原始槽值与原厂算法处理后的强度分别保留；不将跨槽均值称为荧光强度，不冒称 RFU。", "",
              "本次不计算扩增、熔解或 Ct，不验证样本、试剂或临床性能。FAM 默认参考增益及校准缺项以本报告原厂预检提示和实际准备响应为准；未修改厂家校准。", ""]
    native = data.get("native_processed_data", {})
    lines += ["### 原厂处理后数据链", "",
              f"独立核对结论：{'处理后数据返回及覆盖已验证' if native.get('processed_data_return_verified') else '尚未满足全部处理后数据判据'}；"
              f"原始包与原厂处理后链同时通过：{data.get('combined_acquisition_verified', False)}。", "",
              f"原厂记录：{native.get('valid_record_count', 0)}/{native.get('received_record_count', 0)}；"
              f"循环—通道覆盖：{native.get('covered_expected_point_count', 0)}/{native.get('expected_point_count', 0)}；"
              f"Intensity 值数：{native.get('native_intensity_value_count', 0)}；RawIntensity 处理后值数：{native.get('native_processed_raw_intensity_value_count', 0)}；"
              f"RunFlrIntensityVersion：{native.get('run_flr_intensity_version', '未取得')}。", "",
              "原厂 Process 经运行算法、保存及可能的平滑处理后返回这些值。RawIntensities 是其模型字段名称，不是串口 ADC；数值单位未确认，不冒称 RFU。", "",
              "| 原厂处理后数据判据 | 已满足 |", "|---|---|"]
    native_names = {"native_snapshot_present": "已取得原厂模型快照", "native_model_source_explicit": "处理后数据来源明确",
                    "native_capture_succeeded": "宿主记录模型导出成功", "native_snapshot_hash_matches_host_result": "模型快照 SHA256 与宿主完成记录一致",
                    "native_host_processed_data_return_verified": "宿主处理后数据判据已通过",
                    "all_native_records_valid": "全部模型记录维度和数值有效", "native_expected_channel_cycle_coverage": "全部预期循环—通道有处理后值",
                    "native_host_counts_match_snapshot": "模型记录及数值量与宿主记录一致",
                    "native_no_duplicate_points": "没有重复模型点", "native_no_unexpected_points": "没有额外模型点",
                    "native_version_progress_observed": "原厂处理版本计数有增加"}
    native_names["native_version_end_matches_snapshot"] = "最终处理版本与宿主完成记录一致"
    for name, passed in native.get("checks", {}).items():
        lines.append(f"| {native_names.get(name, name)} | {'是' if passed else '否'} |")
    if native.get("valid_record_count"):
        lines += ["", "### 荧光背景主图：原厂处理后数值", "", "![原厂处理后荧光背景主图](fluorescence_native.png)", "", "[原厂处理后 SVG](fluorescence_native.svg) · [原厂处理后 CSV](fluorescence_native.csv) · [处理后数据覆盖](fluorescence_native_coverage.csv) · [原厂模型快照](fluorescence.native.json)", ""]
    lines += raw_plot_lines
    return lines


def comparison_report_lines(summary: dict, metadata: dict) -> list[str]:
    previous = metadata.get("comparison")
    if not previous:
        return []
    return ["## 与上次无采集运行对照", "",
            f"[上次完整报告]({previous['html_relative_path']})；上次运行编号 `{previous['run_id']}`。原报告及来源文件保持原样。", "",
            "| 观测项 | 上次运行 | 本次运行 |", "|---|---|---|",
            f"| 温控完成 | {previous['thermal_completion_verified']} | {summary['physical_completion_verified']} |",
            f"| 运行时间 / 秒 | {previous['elapsed_run_seconds']} | {summary['elapsed_run_seconds']} |",
            f"| 温度包 | {previous['temperature_packet_count']} | {summary['temperature_packet_count']} |",
            f"| 荧光 l 包 | {previous['fluorescence_packet_count']} | {summary['fluorescence']['received_l_packet_count']} |",
            f"| 原始采集覆盖验证 | {previous['raw_acquisition_verified']} | {summary['fluorescence']['raw_acquisition_verified']} |", "",
            "两次均为空载功能观测，采集设置不同；此对照不用于判断试剂扩增或荧光通道准确度。", "",
            f"上次 summary.json SHA256：`{previous['summary_sha256']}`。", ""]


def instrument_report(summary: dict, invocation: dict, metadata: dict, historical: bool) -> str:
    status = {"completed": "本次温控程序的正常结束及循环完成链已验证", "incomplete": "本次温控程序未满足全部完成判据", "in_progress": "运行中快照，尚不能作完成结论"}[summary["status"]]
    instrument = summary["instrument"]
    program = summary.get("program") or {}
    requirements = summary.get("program_requirements") or {}
    introduction = "本次为用户指定的空机或空管功能运行，验证温控及 FAM 单通道原始/原厂处理后数据返回。未进行试剂或样本实验。" if summary.get("fluorescence", {}).get("requested") else "本次为用户指定的空机或空管功能运行，验证程序执行和温控数据返回。未进行试剂或样本实验。"
    lines = ["# 仪器运行实验报告", "", f"**{'历史离线验证；' if historical else ''}{status}。**", "",
             f"运行编号：`{metadata['run_id']}`。报告生成：{local_time(summary['report_generated_at'])}（Asia/Shanghai）。", "",
             "## 实验条件与程序", "", introduction, "",
             f"- 仪器序列号：{instrument.get('serial_no', '未记录')}；串口：{instrument.get('port', '未记录')}；设备报告通道数：{instrument.get('channel_count', '未记录')}。",
             f"- 程序名称：{program.get('name', '未记录')}。", f"- {describe_program(program)}",
             f"- 热盖设置：{program.get('cover_temperature_c', program.get('cover_c', '未记录'))}℃；程序模型管体积字段：{program.get('tube_volume_ul', '未记录')} μL（空载，不代表实际加液量）。",
             f"- 荧光采集：{'开启' if summary.get('fluorescence', {}).get('requested') else '关闭'}。", "",
             "## 实际运行观测", "",
             f"开始：{local_time(summary['run_invoked_at'])}；结束结果记录：{local_time(summary['result_observed_at'])}（Asia/Shanghai）。", "",
             f"实际运行调用至结果记录：{number(summary['elapsed_run_seconds'], 3)} 秒；设置的保温时间合计：{requirements.get('programmed_hold_seconds', '未知')} 秒。实际耗时包含升降温、准备及控制器处理。", "",
             f"有效且可解析的逐包温度观测：**{summary['temperature_packet_count']} 包**；重复运行快照 {summary['runtime_snapshot_count']} 条，不作为新增测量。", "",
             packet_accounting(summary), "",
             f"循环步骤覆盖：{sum(bool(s['observed']) for s in summary['expected_cycle_steps'])}/{len(summary['expected_cycle_steps'])}；"
             f"末次循环索引：{summary['maximum_observed_cycle_index']}（原始索引从 0 开始）。", "",
             "| 观测字段 | 最低值 / ℃ | 最高值 / ℃ | 最后观测 / ℃ |", "|---|---:|---:|---:|"]
    for field, values in summary["temperature_observations"].items():
        lines.append(f"| {LABELS[field]} | {number(values['minimum'])} | {number(values['maximum'])} | {number(values['last'])} |")
    lines += ["", "温度范围包含升降温过程，不能用全程最大偏差判断稳态控温精度。内部传感器观测不能证明 96 孔孔间均一性或计量校准合格。", "",
              "## 曲线与明细", "", "![仪器真实温度曲线](temperature.png)", "",
              "[SVG 矢量曲线](temperature.svg) · [逐包温度 CSV](temperature.csv) · [分段明细 CSV](phase_segments.csv) · [循环覆盖 CSV](cycle_steps.csv)", "",
              "## 温控完成判据与实际结果", "", "下列判据同时满足才认定本次温控程序完成；荧光采集另行判断。停止应答本身不等于自然完成。", "",
              "| 判据 | 本次观测 |", "|---|---|"]
    for name, passed in summary["completion_checks"].items():
        lines.append(f"| {CHECK_LABELS.get(name, name)} | {'已满足' if passed else '未满足'} |")
    lines += ["", f"包装器退出码：{invocation.get('exit_code', '未提供')}；设备锁释放记录：{invocation.get('device_lease_released', '未提供')}；"
              f"包装器物理完成字段：{invocation.get('physical_completion_verified', '未提供')}。", ""]
    lines += fluorescence_report_lines(summary)
    lines += comparison_report_lines(summary, metadata)
    lines += ["未提供厂家验收阈值和外部校准测量，厂家合格性结果保留为空。本次记录支持的功能范围以温控与采集的独立判据为准。", "",
              "## 来源与追溯", "", f"原始日志：`{summary['source']['path']}`。", "",
              f"日志快照 SHA256：`{summary['source']['snapshot_sha256']}`；{summary['source']['snapshot_bytes']} 字节，{summary['source']['parsed_events']} 条事件。", "",
              f"实际执行程序源文件：`{program.get('source_path', '旧版宿主未记录独立程序路径')}`；程序 SHA256：`{program.get('source_sha256', invocation.get('program_sha256', '未记录'))}`。", "",
              "[日志只读快照](source_journal.jsonl) · [调用元数据快照](invocation.json) · [机器可读结果](summary.json)", ""]
    if metadata.get("preparation_snapshot_sha256"):
        lines += [f"[准备元数据快照](preparation.json)，SHA256：`{metadata['preparation_snapshot_sha256']}`；宿主依赖指纹见 MCP 测试报告。", ""]
    for name, info in metadata.get("auxiliary_source_snapshots", {}).items():
        lines += [f"[{name}]({name})，SHA256：`{info['sha256']}`，{info['bytes']} 字节。", ""]
    if summary["native_preflight_messages"]:
        lines += ["原厂运行前提示：", ""] + [f"- {safe_cell(message)}" for message in summary["native_preflight_messages"]] + [""]
    return "\n".join(lines)


def mcp_report(summary: dict, invocation: dict, mcp: dict, metadata: dict, historical: bool) -> str:
    checks = normalized_checks(mcp)
    deployment = metadata.get("deployment_evidence") or deployment_evidence(invocation, mcp)
    mapping = {"passed": "通过", "failed": "失败", "not_tested": "未测试", "partial": "部分完成", True: "通过", False: "失败"}
    if mcp.get("scope") in {"real_stdio_mcp_authorized_empty_block_thermal_run", "real_stdio_mcp_authorized_empty_block_fluorescence_run", "real_stdio_mcp_authorized_empty_block_thermal_and_data_return_run"} and mcp.get("status") == "completed" and summary["physical_completion_verified"]:
        execution_description = "本次通过实际 stdio MCP 链路 prepare_thermal_run → start_thermal_run → get_thermal_run_status，观测至仪器自然完成；后台使用原厂控制器宿主。"
        replay_verified = any(item.get("status") == "passed" and isinstance(item.get("evidence"), dict) and
                              item["evidence"].get("replayed") is True and item["evidence"].get("run_id") == metadata["run_id"]
                              for item in checks)
        if replay_verified:
            execution_description += "相同幂等键复用同一作业，未重复启动。"
        execution_description += "通用 start_run/XML 接口与任意其他程序不在本次验证范围。"
    else:
        execution_description = "本报告分别记录已提供的 MCP 实测条目及仪器运行证据，未测试的接口保留未测试状态。"
    lines = ["# MCP 测试报告", "", f"{'历史离线验证。' if historical else ''}运行编号：`{metadata['run_id']}`。", "",
             f"报告生成：{local_time(summary['report_generated_at'])}（Asia/Shanghai）。", "",
             "## 结论与范围", "",
             f"MCP 测试记录总体状态：**{safe_cell(mcp.get('status', '未提供，不能判定通过'))}**。",
             f"温控程序完成：**{'已由本次日志验证' if summary['physical_completion_verified'] else '尚未验证'}**；"
             f"原始荧光采集：**{'数据接收及覆盖已验证' if summary.get('fluorescence', {}).get('raw_acquisition_verified') else '未请求采集' if not summary.get('fluorescence', {}).get('requested') else '尚未满足全部独立判据'}**。", "",
             execution_description, "",
             f"测试范围：{safe_cell(mcp.get('scope', '只报告已提供的 MCP 测试记录；未提供项目不推断为通过'))}。", "",
             "## MCP 实际测试条目", "", "| 测试项 | 结果 | 证据或说明 |", "|---|---|---|"]
    for item in checks:
        value = item.get("status", item.get("passed", "未记录"))
        status = mapping.get(value, str(value)) if isinstance(value, (str, bool)) else safe_cell(value)
        lines.append(f"| {safe_cell(item.get('name', item.get('id', '未命名')))} | {status} | {evidence_cell(item.get('evidence', item.get('detail', item.get('details', '未提供'))))} |")
    if not checks:
        lines.append("| 实际 MCP 测试条目 | 未提供 | 不把缺失证据当作通过 |")
    binding = mcp.get("run_id")
    lines += ["", f"MCP 记录与本次运行编号绑定：{'一致' if binding == metadata['run_id'] else '记录未提供 run_id，需由原始证据核对' if binding is None else '不一致，不能合并为本次通过证据'}。", "",
              "## 硬件运行证据", "", describe_program(summary.get("program")), "",
              f"收到有效温度包 {summary['temperature_packet_count']} 个；正常结束包：{'已观察' if summary['completion_checks']['normal_d_packet_body1_0x30'] else '未观察'}；"
              f"原厂停止原因：{summary['last_native_state'].get('stop_reason', '未知')}。", "",
              packet_accounting(summary), "",
              f"宿主指纹来源：{deployment['source']}。这些为运行准备时记录的指纹。", "",
              f"宿主可执行文件 SHA256：`{deployment.get('executable_sha256') or '未提供'}`。", "",
              f"宿主源文件 SHA256：`{deployment.get('source_sha256') or '未提供'}`。", "",
              f"运行准备响应中的已验证输入文件数：{deployment.get('verified_input_file_count') if deployment.get('verified_input_file_count') is not None else '未记录'}；"
              f"影子目录来源清单 SHA256：`{deployment.get('shadow_manifest_sha256') or '未提供'}`。", "",
              f"调用退出码：{invocation.get('exit_code', '未提供')}；设备锁已释放：{invocation.get('device_lease_released', '未提供')}。", ""]
    lines += fluorescence_report_lines(summary)
    lines += comparison_report_lines(summary, metadata)
    lines += ["## 未覆盖项目", "", "- 空载荧光为背景观测，不验证扩增、Ct、样本或试剂性能。" if summary.get("fluorescence", {}).get("requested") else "- 本次关闭荧光采集，不验证荧光、扩增和 Ct。",
              "- 自然完成程序不代表中途停止、故障恢复、断线重连或所有公开工具均已实测。",
              "- 实际覆盖范围以以下原始 MCP 测试 JSON 及条目为准。", ""]
    for limitation in mcp.get("limitations", []):
        lines.append(f"- {safe_cell(limitation)}")
    lines += ["", "## 原始来源与可复核性", "", "本报告离线读取已有记录，不连接设备，不修改原日志。", "",
              f"宿主事件日志 SHA256：`{summary['source']['snapshot_sha256']}`。", "",
              f"MCP 测试记录 SHA256：`{metadata.get('mcp_sha256', '未提供')}`。", "",
              "[MCP 测试记录完整快照](mcp_test.json) · [宿主调用元数据](invocation.json) · [仪器运行实验报告](仪器运行实验报告.md)", ""]
    if metadata.get("preparation_snapshot_sha256"):
        lines += [f"[准备元数据快照](preparation.json)，SHA256：`{metadata['preparation_snapshot_sha256']}`。", ""]
    for name, info in metadata.get("auxiliary_source_snapshots", {}).items():
        lines += [f"[{name}]({name})，SHA256：`{info['sha256']}`，{info['bytes']} 字节。", ""]
    return "\n".join(lines)


def simple_markdown(markdown: str) -> str:
    """Small self-contained renderer for the generated report subset only."""
    def inline(text: str) -> str:
        text = html.escape(text)
        text = re.sub(r"!\[([^]]*)\]\(([^)]+)\)", r'<img alt="\1" src="\2">', text)
        text = re.sub(r"\[([^]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        return re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    blocks, table, bullets, fence = [], [], [], None
    def flush():
        if table:
            head, *body = table
            blocks.append("<div class=table-wrap><table><thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>" for row in body) + "</tbody></table></div>")
            table.clear()
        if bullets:
            blocks.append("<ul>" + "".join(f"<li>{inline(line)}</li>" for line in bullets) + "</ul>")
            bullets.clear()
    for line in markdown.splitlines():
        if line.startswith("```"):
            flush()
            if fence is None:
                fence = []
            else:
                blocks.append("<pre>" + html.escape("\n".join(fence)) + "</pre>")
                fence = None
            continue
        if fence is not None:
            fence.append(line)
        elif line.startswith("|"):
            if not re.match(r"^\|[-:| ]+\|$", line):
                table.append([cell.strip() for cell in line.strip("|").split("|")])
        elif line.startswith("- "):
            if table:
                flush()
            bullets.append(line[2:])
        else:
            flush()
            if line.startswith("#"):
                level = len(line) - len(line.lstrip("#"))
                blocks.append(f"<h{level}>{inline(line[level:].strip())}</h{level}>")
            elif line.strip():
                blocks.append("<p>" + inline(line) + "</p>")
    flush()
    return "\n".join(blocks)


def write_html(output: Path, mcp_md: str, instrument_md: str, run_id: str, historical: bool) -> None:
    style = """body{margin:0;background:#f1f3f5;color:#223042;font:16px/1.75 'Microsoft YaHei',system-ui,sans-serif}header{background:#153c59;color:white;padding:24px max(24px,calc((100vw - 1180px)/2))}header p{margin:0;word-break:break-all}nav{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:12px 24px;display:flex;gap:24px;z-index:2}main{max-width:1180px;margin:24px auto;padding:0 20px}article{background:#fff;padding:28px 36px;margin:24px 0;border-radius:10px;scroll-margin-top:70px}h1{font-size:28px}h2{font-size:20px;margin-top:32px;border-top:1px solid #e6e9ed;padding-top:24px}a{color:#12659c}img{max-width:100%;height:auto}code,pre{font:13px/1.6 Consolas,monospace;overflow-wrap:anywhere}pre{overflow:auto;padding:18px;background:#f6f7f8}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;font-size:14px}td,th{text-align:left;vertical-align:top;padding:8px 10px;border-bottom:1px solid #e1e7eb}th{background:#edf3f7}p{overflow-wrap:anywhere}@media(max-width:650px){article{padding:20px 16px}nav{font-size:14px;gap:16px}}@media print{nav{position:static}article{break-before:page;box-shadow:none}body{background:white}article:first-child{break-before:auto}}"""
    fluorescence_links = "".join(f'<a href="{name}">{label}</a>' for name, label in (("fluorescence_native.svg", "荧光背景主图"), ("fluorescence.svg", "原始槽诊断附图")) if (output / name).exists())
    document = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PCR 运行报告 · {html.escape(run_id)}</title><style>{style}</style><header><h1>PCR 仪器运行与 MCP 测试报告</h1><p>{'历史离线验证 · ' if historical else ''}{html.escape(run_id)} · Asia/Shanghai</p></header><nav><a href="#instrument">仪器实验报告</a><a href="#mcp">MCP 测试报告</a><a href="temperature.csv">温度 CSV</a><a href="temperature.svg">温度曲线</a>{fluorescence_links}</nav><main><article id="instrument">{simple_markdown(instrument_md)}</article><article id="mcp">{simple_markdown(mcp_md)}</article></main></html>"""
    (output / "index.html").write_text(document, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--mcp-test", type=Path)
    parser.add_argument("--output-root", type=Path, default=Path("reports"))
    parser.add_argument("--final", action="store_true")
    parser.add_argument("--historical", action="store_true", help="Clearly label offline validation against an older run")
    parser.add_argument("--compare-run", type=Path, help="Existing report directory to link and compare without modifying it")
    args = parser.parse_args()
    journal = args.journal.resolve()
    if journal.is_dir():
        journal /= "trial.events.jsonl"
    events, source = read_journal(journal)
    summary, rows = analyze(events, source, args.final)
    fluorescence, fluorescence_packets = analyze_fluorescence(events, summary.get("program"), args.final)
    summary["fluorescence"] = fluorescence
    output = args.output_root.resolve() / journal.parent.name
    output.mkdir(parents=True, exist_ok=True)
    invocation_path = journal.parent / "invocation.json"
    invocation = json.loads(invocation_path.read_text(encoding="utf-8-sig")) if invocation_path.exists() else {}
    mcp = json.loads(args.mcp_test.read_text(encoding="utf-8-sig")) if args.mcp_test else {"status": "not_supplied", "checks": []}
    if args.mcp_test and mcp.get("run_id") is not None and mcp["run_id"] != journal.parent.name:
        raise ValueError("MCP evidence run_id differs from the instrument journal")
    metadata = {"run_id": journal.parent.name, "historical": args.historical,
                "mcp_source": str(args.mcp_test.resolve()) if args.mcp_test else None,
                "mcp_sha256": sha256(args.mcp_test) if args.mcp_test else None,
                "invocation_sha256": sha256(invocation_path) if invocation_path.exists() else None}
    metadata["deployment_evidence"] = deployment_evidence(invocation, mcp)
    preparation_path, preparation_bytes = optional_preparation_snapshot(invocation)
    metadata["preparation_source"] = str(preparation_path) if preparation_path else None
    metadata["preparation_snapshot_sha256"] = hashlib.sha256(preparation_bytes).hexdigest() if preparation_bytes else None
    if args.compare_run:
        comparison_dir = args.compare_run.resolve()
        comparison_path = comparison_dir / "summary.json"
        if not comparison_dir.is_relative_to(Path(__file__).resolve().parents[1]) or comparison_dir == output:
            raise ValueError("Comparison report must be a different existing directory inside the project")
        previous = json.loads(comparison_path.read_text(encoding="utf-8-sig"))
        metadata["comparison"] = {
            "run_id": comparison_dir.name, "summary_sha256": sha256(comparison_path),
            "summary_source_path": str(comparison_path),
            "html_relative_path": os.path.relpath(comparison_dir / "index.html", output).replace(os.sep, "/"),
            "thermal_completion_verified": previous.get("thermal_completion_verified", previous.get("physical_completion_verified")),
            "elapsed_run_seconds": previous.get("elapsed_run_seconds"), "temperature_packet_count": previous.get("temperature_packet_count"),
            "fluorescence_packet_count": previous.get("packet_command_counts", {}).get("l", 0),
            "raw_acquisition_verified": previous.get("fluorescence", {}).get("raw_acquisition_verified", False),
        }
    source_bytes = journal.read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != source["snapshot_sha256"]:
        raise ValueError("Journal changed during analysis; rerun to obtain one consistent snapshot")
    (output / "source_journal.jsonl").write_bytes(source_bytes)
    (output / "invocation.json").write_bytes(invocation_path.read_bytes() if invocation_path.exists() else b"{}")
    (output / "mcp_test.json").write_bytes(args.mcp_test.read_bytes() if args.mcp_test else json.dumps(mcp, ensure_ascii=False, indent=2).encode("utf-8"))
    if preparation_bytes:
        (output / "preparation.json").write_bytes(preparation_bytes)
    metadata["auxiliary_source_snapshots"] = {}
    for name in ("fluorescence.raw.jsonl", "fluorescence.native.json"):
        auxiliary_path = (journal.parent / name).resolve()
        if not auxiliary_path.is_relative_to(journal.parent):
            raise ValueError("Auxiliary run data resolves outside the run directory")
        if auxiliary_path.exists():
            content = auxiliary_path.read_bytes()
            (output / name).write_bytes(content)
            metadata["auxiliary_source_snapshots"][name] = {"source_path": str(auxiliary_path), "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
    native_document, native_parse_error = None, None
    if "fluorescence.native.json" in metadata["auxiliary_source_snapshots"]:
        try:
            native_document = json.loads((output / "fluorescence.native.json").read_text(encoding="utf-8-sig"))
        except (ValueError, TypeError) as error:
            native_parse_error = str(error)
    native_summary, native_rows = analyze_native_fluorescence(
        native_document, summary["fluorescence"], summary["last_native_state"].get("native_processed_data"),
        metadata["auxiliary_source_snapshots"].get("fluorescence.native.json", {}).get("sha256"), args.final)
    if native_parse_error:
        native_summary["errors"].append({"error": native_parse_error})
    summary["fluorescence"]["native_processed_data"] = native_summary
    summary["fluorescence"]["combined_acquisition_verified"] = bool(summary["fluorescence"]["raw_acquisition_verified"] and native_summary["processed_data_return_verified"])
    summary["fluorescence_function_verified"] = summary["fluorescence"]["combined_acquisition_verified"]
    channel_labels = summary["fluorescence"]["configuration"].get("channel_labels", {})
    single_fam = summary["fluorescence"]["configuration"].get("expected_channels_raw") == [0] and channel_labels.get("0", channel_labels.get(0)) == "FAM"
    summary["terminal_raw_FAM_packet_return_verified"] = bool(single_fam and summary["fluorescence"]["raw_acquisition_verified"])
    summary["terminal_native_FAM_processed_data_return_verified"] = bool(single_fam and native_summary["processed_data_return_verified"])
    summary["terminal_FAM_data_return_verified"] = bool(single_fam and summary["fluorescence"]["combined_acquisition_verified"])
    summary["data_return_verification_scope"] = {
        "channels_raw": summary["fluorescence"]["configuration"].get("expected_channels_raw", []),
        "channel_labels": channel_labels, "programmed_cycles": summary.get("program_requirements", {}).get("cycles"),
        "scope": "this_empty_block_run_raw_packet_and_native_processed_model_data_return_only",
        "fluorescence_calibration_verified": False, "RFU_units_verified": False, "amplification_or_Ct_verified": False,
    }
    write_csv(output / "temperature.csv", rows, ["observed_at", "elapsed_seconds", *TEMPERATURE_FIELDS, "stage_raw", "step_raw", "cycle_index", "cycle_count", "remaining_step_seconds", "cover_state_raw", "body_hex"])
    phases = [{**{key: value for key, value in phase.items() if key != "temperature_observations"},
               **{f"last_{field}": values["last"] for field, values in phase["temperature_observations"].items()}}
              for phase in summary["phase_segments"]]
    write_csv(output / "phase_segments.csv", phases, list(phases[0]) if phases else ["stage_raw", "step_raw", "cycle_index"])
    write_csv(output / "cycle_steps.csv", summary["expected_cycle_steps"], ["cycle_index", "step_raw", "target_temperature_c", "programmed_hold_seconds", "observed", "observed_packet_count"])
    plots = make_plots(rows, summary, output, args.historical)
    fluorescence_plots = make_fluorescence_outputs(fluorescence_packets, summary, output, args.historical)
    native_plots = make_native_fluorescence_outputs(native_rows, summary, output, args.historical)
    summary["report_metadata"] = metadata
    summary["artifacts"] = {"temperature_csv": "temperature.csv", "plots": plots, "fluorescence_plots": fluorescence_plots, "native_fluorescence_plots": native_plots,
                            "mcp_report": "MCP测试报告.md", "instrument_report": "仪器运行实验报告.md", "html": "index.html"}
    mcp_md = mcp_report(summary, invocation, mcp, metadata, args.historical)
    instrument_md = instrument_report(summary, invocation, metadata, args.historical)
    (output / "MCP测试报告.md").write_text(mcp_md, encoding="utf-8")
    (output / "仪器运行实验报告.md").write_text(instrument_md, encoding="utf-8")
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_html(output, mcp_md, instrument_md, metadata["run_id"], args.historical)
    (output / "artifact_hashes.json").write_text(json.dumps({p.name: sha256(p) for p in sorted(output.iterdir()) if p.is_file() and p.name != "artifact_hashes.json"}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": summary["status"], "temperature_packets": len(rows), "physical_completion_verified": summary["physical_completion_verified"], "mcp_status": mcp.get("status"), "output_dir": str(output), "historical": args.historical, "plots": plots}, ensure_ascii=False))


if __name__ == "__main__":
    main()
