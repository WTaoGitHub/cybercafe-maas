"""Render a self-contained, aggregate-only HTML report for the Chat load client."""
from datetime import datetime
from html import escape


STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f1f5f7;color:#172e3e;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;
     font-variant-numeric:tabular-nums}
main{max-width:1060px;margin:auto;padding:40px 24px}
header{border-top:5px solid #126a69;padding-top:20px}
h1{font-size:28px;line-height:1.3;margin:4px 0 12px}
h2{font-size:18px;margin:28px 0 10px}
p{margin:6px 0;color:#435e6e}
.status{color:#00675c;font-weight:700}
.warning{color:#a23b19}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:22px 0}
section,.table{background:white;border:1px solid #d9e4ea;border-radius:10px}
section{padding:16px;color:#466072}
strong{display:block;color:#133547;font-size:24px;line-height:1.5}
.table{overflow-x:auto}
table{border-collapse:collapse;width:100%;white-space:nowrap}
th,td{text-align:right;padding:11px 13px;border-bottom:1px solid #e4ebed}
th{background:#e2eeef;color:#264955;font-size:13px}
th:first-child,td:first-child{text-align:left}
tr:last-child td{border:0}
footer{margin-top:24px;font-size:13px;overflow-wrap:anywhere}
@media(max-width:760px){main{padding:20px 12px}.stats{grid-template-columns:repeat(2,1fr)}strong{font-size:20px}}
@media print{body{background:white}main{padding:0}.table{overflow:visible}th,td{padding:6px;font-size:11px}
             tr,section{break-inside:avoid}h2{break-after:avoid}}
"""


def duration_text(seconds):
    hours, rem = divmod(round(seconds), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def number(value):
    return "—" if value is None else f"{value:,.2f}"


def render_report(plan, reports):
    short = plan["duration_s"] == 0
    formal = reports.get("formal")
    summary = formal or reports["warmup"]
    stage = "短测" if short else ("正式压测" if formal else "预热")
    complete = summary["complete"] and not summary["failed"]
    status = "完成" if complete else "提前停止"
    target = "每路一笔" if short else duration_text(plan["duration_s"])
    started = datetime.fromtimestamp(summary["started_at"]).astimezone()
    sent = summary["sent"]
    rate = f"{summary['passed'] / sent:.2%}" if sent else "—"
    stats = [
        ("协议成功率", rate), ("成功窗 / 分钟", number(summary["windows_min"])),
        ("首字 P95（秒）", number(summary["first_p95_s"])),
        ("整窗 P95（秒）", number(summary["latency_p95_s"])),
    ]
    cards = "".join(f"<section>{label}<strong>{value}</strong></section>" for label, value in stats)
    errors = "、".join(f"{escape(reason)} × {count}" for reason, count in summary["errors"].items())
    note = ""
    if not complete:
        reason = errors or "收到停止信号"
        note = f'<p class="warning">停止原因　{reason}</p>'
    warmup = reports["warmup"]
    if formal:
        note += f'<p>预热通过 {warmup["passed"]} 窗，耗时 {warmup["elapsed_s"]:.2f} 秒，单独统计。</p>'
    elif not short:
        note += "<p>正式压测尚未开始。以下数据来自预热。</p>"

    rows = []
    for i, row in enumerate(summary.get("by_start_hour", []), 1):
        rows.append(metric_row(f"第 {i} 小时", row))
    rows.append(metric_row(stage + "合计", summary))

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Qwen4 压测报告 · {stage}{status}</title><style>{STYLE}</style></head>
<body><main>
<header><div class="status {'' if complete else 'warning'}">{stage}{status}</div>
<h1>Qwen4 多图压测报告</h1>
<p>{escape(plan['api'])} Chat · {escape(plan['model'])} · {plan['concurrency']} 路并发 · 每轮 {plan['windows']} 窗 / {plan['images']} 图次</p>
<p>{stage}开始于 {started.isoformat(' ', timespec='seconds')}　计划 {target}　实际用时 {summary['elapsed_s']:,.2f} 秒（含收尾）</p>
{note}</header>
<div class="stats">{cards}</div>
<h2>请求与延迟</h2>
<div class="table"><table><thead><tr><th>阶段</th><th>时长（秒）</th><th>发出</th><th>成功</th>
<th>失败</th><th>窗/分钟</th><th>首字 P95（秒）</th><th>整窗 P95（秒）</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<h2>用量与结束情况</h2>
<p>输入 {summary['input_tokens']:,} token　输出 {summary['output_tokens']:,} token　
达到输出上限 {summary['length_stops']:,} 次　无正文 {summary['no_content']:,} 次</p>
<footer>
<p>成功按流式协议完成情况判定。延迟和用量统计成功请求，首字延迟仅统计有正文的请求。无样本时显示“—”。</p>
<p>按请求发起时间分小时，末段按实际发压时长计算。合计吞吐包含等待在途请求结束的时间。</p>
<p>测试集 SHA-256　{escape(plan['sha256'])}</p>
</footer></main></body></html>
"""


def metric_row(label, row):
    return (f"<tr><td>{label}</td><td>{number(row['elapsed_s'])}</td>"
            f"<td>{row['sent']:,}</td><td>{row['passed']:,}</td><td>{row['failed']:,}</td>"
            f"<td>{number(row['windows_min'])}</td><td>{number(row['first_p95_s'])}</td>"
            f"<td>{number(row['latency_p95_s'])}</td></tr>")
