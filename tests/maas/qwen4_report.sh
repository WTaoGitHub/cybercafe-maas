#!/usr/bin/env bash
# Qwen4 单图表格提取。需 Bash、base64、jq、curl 7.76+ 和有模型权限的 MaaS 推理 Key。
# 从仓库运行 bash tests/maas/qwen4_report.sh，或将脚本和
# tests/ovisocr3/fixtures/service-report.png 放在同一目录运行。
# 设置 MAAS_BASE_URL 为业务入口根地址。未设置 MAAS_API_KEY 时交互输入。
# --prepare 只输出请求 JSON。默认发起一次推理，任一字段不符则退出非零。
set -euo pipefail
cd "$(dirname "$0")"
image=service-report.png
if [[ ! -f "$image" ]]; then
    image=../ovisocr3/fixtures/service-report.png
fi

model=Qwen4-35B-A3B-Lite-EDL
request=$(base64 < "$image" | tr -d '\r\n' | jq -Rs --arg model "$model" '{
    model: $model,
    messages: [{role: "user", content: [
        {type: "text", text: "读取季度服务报告表格，返回 JSON。report_id 和 status 保留原文及大小写，ticket_count 为工单数，average_minutes 为平均处理时长（整数分钟）。"},
        {type: "image_url", image_url: {url: ("data:image/png;base64," + .)}}
    ]}],
    temperature: 0, max_tokens: 256, stream: false,
    response_format: {type: "json_schema", json_schema: {
        name: "service_report", strict: true,
        schema: {
            type: "object", additionalProperties: false,
            properties: {
                report_id: {type: "string"}, ticket_count: {type: "integer"},
                average_minutes: {type: "integer"}, status: {type: "string"}
            },
            required: ["report_id", "ticket_count", "average_minutes", "status"]
        }
    }}
}')
if [[ $# == 1 && $1 == --prepare ]]; then
    printf '%s\n' "$request"
    exit 0
elif (( $# )); then
    echo "Usage: $0 [--prepare]" >&2
    exit 2
fi

: "${MAAS_BASE_URL:?请设置 MaaS 业务入口根地址}"
if [[ -z ${MAAS_API_KEY:-} ]]; then
    read -rs -p 'MaaS 推理 Key: ' MAAS_API_KEY
    echo >&2
fi
: "${MAAS_API_KEY:?推理 Key 不能为空}"
printf '%s' "$request" |
    curl -q -sS --fail-with-body --connect-timeout 10 --max-time 180 \
        -H @<(printf 'Authorization: Bearer %s\n' "$MAAS_API_KEY") \
        -H 'Content-Type: application/json' --data-binary @- \
        "${MAAS_BASE_URL%/}/maas/v1/chat/completions" |
    jq -e --arg model "$model" '
        if .model != $model then error("模型 ID 与预期不符") else . end |
        if .choices[0].finish_reason != "stop" then error(tostring) else . end |
        (.choices[0].message.content | fromjson) as $actual |
        {report_id: "QSR-2026-0410", ticket_count: 128, average_minutes: 12, status: "Complete"} as $expected |
        {actual: $actual, usage, passed: ($actual == $expected)},
        (if $actual != $expected then error("Expected: " + ($expected | tostring)) else empty end)
    '
