#!/usr/bin/env bash
# Qwen4 单图报表，需 Bash、jq 1.6+、curl 7.76+。从本目录运行
# bash ../../qwen4_report.sh --prepare | ./run.sh --prepare > request.json
# 复用 Chat 样本。导出 MAAS_BASE_URL 和 MAAS_API_KEY 后运行 ./run.sh，每次计量一次。
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# == 1 && $1 == --prepare ]]; then
    jq -e '{
        model,
        input: [{role: "user", content: [
            {type: "input_text", text: .messages[0].content[0].text},
            {type: "input_image", image_url: .messages[0].content[1].image_url.url}
        ]}],
        text: {format: ({type: "json_schema"} + .response_format.json_schema)},
        temperature, max_output_tokens: .max_tokens, stream: false, store: false
    }'
    exit 0
elif (( $# )); then
    echo "Usage: $0 [--prepare]" >&2
    exit 2
fi

: "${MAAS_BASE_URL:?请设置 MaaS 入口根地址}"
: "${MAAS_API_KEY:?请先导出 MaaS 推理 Key}"
printf 'Authorization: Bearer %s\n' "$MAAS_API_KEY" |
    curl -q -sS --fail-with-body --connect-timeout 10 --max-time 180 \
        -H @- -H 'Content-Type: application/json' --data-binary @request.json \
        "${MAAS_BASE_URL%/}/maas/v1/responses" |
    jq -e '
        if .status != "completed" then error(tostring) else . end |
        ([.output[] | select(.type == "message") | .content[] |
            select(.type == "output_text") | .text] | join("") | fromjson) as $actual |
        {report_id: "QSR-2026-0410", ticket_count: 128, average_minutes: 12, status: "Complete"} as $expected |
        {actual: $actual, usage, passed: ($actual == $expected)},
        (if $actual != $expected then error("Expected: " + ($expected | tostring)) else empty end)
    '
