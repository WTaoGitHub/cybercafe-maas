#!/usr/bin/env bash
# 用 Bash、curl 7.76+、jq 1.6+ 测试 9B 文本 Chat。预期回复为 1536（128 × 12）。
# 导出 MAAS_BASE_URL 和 MAAS_API_KEY 后运行 bash run.sh。每次发送一个计量请求。
set -euo pipefail
cd "$(dirname "$0")"
: "${MAAS_BASE_URL:?请设置 MaaS 入口根地址}"
: "${MAAS_API_KEY:?请先导出 MaaS 推理 Key}"

printf 'Authorization: Bearer %s\n' "$MAAS_API_KEY" |
    curl -q -sS --fail-with-body --connect-timeout 10 --max-time 120 \
        -H @- -H 'Content-Type: application/json' --data-binary @request.json \
        "${MAAS_BASE_URL%/}/maas/v1/chat/completions" | jq .
