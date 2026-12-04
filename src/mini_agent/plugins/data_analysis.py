from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from html import escape
from pathlib import Path
from typing import Any

from ..tools.base import Tool, tool
from .base import Plugin, PluginPermissions, safe_export_filename, safe_resolve_path


def _resolve_table_file(permissions: PluginPermissions, user_path: str) -> Path:
    for base in (permissions.workspace_root, permissions.exports_dir, permissions.workspace_root / "uploads"):
        try:
            candidate = safe_resolve_path(base, user_path)
            if candidate.exists() and candidate.is_file():
                return candidate
        except ValueError:
            continue
    raise FileNotFoundError(f"Table file not found: {user_path}")


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


class DataAnalysisPlugin(Plugin):
    id = "data_analysis"
    name = "数据分析与可视化"
    description = "分析 CSV / JSON / Excel 表格统计特征、分组聚合，并生成可直接预览下载的 SVG 图表。"
    category = "analytics"

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        @tool(
            name="analyze_table",
            description="Compute summary statistics, missing counts, and optional group-by aggregation on a CSV, JSON, or XLSX table.", risk="read")
        def analyze_table(
            path: str,
            sheet_name: str | None = None,
            group_by: str | None = None,
            agg_column: str | None = None,
            preview_rows: int = 5,
        ) -> dict[str, Any]:
            target = _resolve_table_file(permissions, path)
            suffix = target.suffix.lower()
            headers: list[str] = []
            records: list[dict[str, Any]] = []

            if suffix == ".csv":
                with target.open("r", encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    headers = list(reader.fieldnames or [])
                    records = [dict(row) for row in reader]
            elif suffix == ".json":
                raw = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(raw, list) and raw and isinstance(raw[0], dict):
                    headers = list(raw[0].keys())
                    records = raw
                else:
                    raise ValueError("JSON file must contain a non-empty list of objects.")
            elif suffix in (".xlsx", ".xlsm"):
                import openpyxl

                wb = openpyxl.load_workbook(target, data_only=True, read_only=True)
                try:
                    ws = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active
                    rows = list(ws.iter_rows(values_only=True))
                    if rows:
                        headers = [str(h if h is not None else f"col_{i}") for i, h in enumerate(rows[0])]
                        for row in rows[1:]:
                            records.append(
                                {headers[i]: (row[i] if i < len(row) else None) for i in range(len(headers))}
                            )
                finally:
                    wb.close()
            else:
                raise ValueError(f"Unsupported table format: {suffix}")

            col_stats: dict[str, Any] = {}
            for col in headers:
                vals = [r.get(col) for r in records]
                missing = sum(1 for v in vals if v is None or str(v).strip() == "")
                nums = [n for n in (_to_float(v) for v in vals) if n is not None]
                stat: dict[str, Any] = {"non_null": len(vals) - missing, "missing": missing}
                if nums and len(nums) >= max(1, (len(vals) - missing) // 2):
                    stat["type"] = "numeric"
                    stat["min"] = min(nums)
                    stat["max"] = max(nums)
                    stat["mean"] = round(statistics.mean(nums), 4)
                    stat["median"] = round(statistics.median(nums), 4)
                    stat["sum"] = round(sum(nums), 4)
                else:
                    stat["type"] = "categorical"
                    stat["unique"] = len({str(v) for v in vals if v is not None and str(v).strip() != ""})
                col_stats[col] = stat

            grouped: list[dict[str, Any]] | None = None
            if group_by and group_by in headers:
                buckets: dict[str, list[float]] = defaultdict(list)
                counts: dict[str, int] = defaultdict(int)
                for r in records:
                    key = str(r.get(group_by) or "(empty)")
                    counts[key] += 1
                    if agg_column and agg_column in headers:
                        num = _to_float(r.get(agg_column))
                        if num is not None:
                            buckets[key].append(num)
                grouped = []
                for k, cnt in sorted(counts.items(), key=lambda x: x[1], reverse=True)[:25]:
                    entry: dict[str, Any] = {group_by: k, "count": cnt}
                    if agg_column and buckets[k]:
                        entry[f"{agg_column}_sum"] = round(sum(buckets[k]), 4)
                        entry[f"{agg_column}_mean"] = round(statistics.mean(buckets[k]), 4)
                    grouped.append(entry)

            return {
                "file": target.name,
                "row_count": len(records),
                "columns": headers,
                "column_stats": col_stats,
                "group_by_result": grouped,
                "preview": records[: max(1, min(20, preview_rows))],
            }

        tools = [analyze_table]
        if permissions.file_access != "readonly":

            @tool(
                name="generate_chart_svg",
                description="Generate a clean Material-styled SVG bar chart into exports_dir.", risk="write")
            def generate_chart_svg(
                filename: str,
                title: str,
                labels: list[str],
                values: list[float],
            ) -> dict[str, Any]:
                permissions.exports_dir.mkdir(parents=True, exist_ok=True)
                safe_name = safe_export_filename(filename, ".svg")
                out_path = permissions.exports_dir / safe_name

                pairs = list(zip(labels, values))
                width = max(480, 120 + len(pairs) * 68)
                height = 320
                pad_l, pad_r, pad_t, pad_b = 56, 24, 52, 56
                plot_w = width - pad_l - pad_r
                plot_h = height - pad_t - pad_b
                max_val = max([abs(v) for _, v in pairs] or [1.0]) or 1.0

                bars: list[str] = []
                step = plot_w / max(1, len(pairs))
                bar_w = min(40.0, step * 0.58)
                for idx, (lbl, val) in enumerate(pairs):
                    bar_h = (max(0.0, val) / max_val) * plot_h
                    x = pad_l + idx * step + (step - bar_w) / 2
                    y = pad_t + (plot_h - bar_h)
                    bars.append(
                        f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" rx="6" fill="#4285f4" />'
                        f'<text x="{x + bar_w / 2:.1f}" y="{y - 6:.1f}" text-anchor="middle" font-size="11" fill="#444746">{val:g}</text>'
                        f'<text x="{x + bar_w / 2:.1f}" y="{pad_t + plot_h + 18:.1f}" text-anchor="middle" font-size="11" fill="#444746">{escape(str(lbl)[:12])}</text>'
                    )

                svg = (
                    f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
                    f'<rect width="100%" height="100%" rx="16" fill="#f8fafd" />'
                    f'<text x="{pad_l}" y="30" font-family="sans-serif" font-size="16" font-weight="600" fill="#1f1f1f">{escape(title)}</text>'
                    f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{width - pad_r}" y2="{pad_t + plot_h}" stroke="#dde3ea" stroke-width="1.5" />'
                    + "".join(bars)
                    + "</svg>"
                )
                out_path.write_text(svg, encoding="utf-8")
                return {
                    "filename": safe_name,
                    "saved_path": str(out_path),
                    "download_url": f"/api/files/exports/{safe_name}",
                    "points": len(pairs),
                }

            tools.append(generate_chart_svg)
        return tools
