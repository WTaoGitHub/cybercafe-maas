#!/usr/bin/env bash
# 用 Bash、curl 7.76+、jq 1.6+ 复测 Qwen4 视频标注。保留素材来源与许可。
# 在私有目录运行 ./run.sh --prepare < 原Responses请求.json > request.json（脚本复制为 run.sh）。
# 导出 MAAS_BASE_URL 和 MAAS_API_KEY 后运行 ./run.sh，或传入 Chat 请求文件路径。
# 每次发送一个计量请求，检查流结束和正文 JSON，不评估标注质量。
set -euo pipefail
if [[ ${1:-} == --prepare ]]; then
    # prepare_150.py 使用的 seed 和 store 不属于 MaaS Chat 参数。
    jq -ce '
        if .model != "qwen4-35b-a3b-ud-q4-k-xl" or .text.format.type != "json_schema"
        then error("需要 Qwen4 视频标注 Responses 请求") else . end |
        {
            model, temperature, top_p, chat_template_kwargs,
            max_tokens: .max_output_tokens, stream: true, stream_options: {include_usage: true},
            messages: [.input[] | {role, content: [.content[] |
                if .type == "input_text" then {type: "text", text}
                elif .type == "input_image" then {type: "image_url", image_url: {url: .image_url}}
                else error("不支持的输入类型") end
            ]}],
            response_format: {type: "json_schema", json_schema: (.text.format | del(.type))}
        }'
    exit 0
fi

body=${1:-"$(dirname "$0")/request.json"}
: "${MAAS_BASE_URL:?请设置 MaaS 业务入口根地址}"
if [[ -z ${MAAS_API_KEY:-} ]]; then
    read -rs -p 'MaaS 推理 Key: ' MAAS_API_KEY || :
    if [[ -t 0 ]]; then echo >&2; fi
fi
MAAS_API_KEY=${MAAS_API_KEY%$'\r'}
: "${MAAS_API_KEY:?推理 Key 不能为空}"

echo '正在请求 MaaS，流结束后显示标注和用量…' >&2
printf 'Authorization: Bearer %s\n' "$MAAS_API_KEY" |
    curl -q -sSN --fail-with-body --connect-timeout 10 --max-time 600 \
        -H @- -H 'Content-Type: application/json' --data-binary "@$body" \
        "${MAAS_BASE_URL%/}/maas/v1/chat/completions" |
    jq -Rne '
        [inputs | if startswith("{") then error(.) else . end |
            select(startswith("data:")) | sub("^data: *"; "") | rtrimstr("\r") |
            if . == "[DONE]" then . else fromjson |
                if .error then error(.error | tostring) else . end
            end] as $events |
        if $events[-1] != "[DONE]" then error("流未正常结束，请先核对收据") else . end |
        $events[:-1] as $chunks |
        [$chunks[].choices[]] as $choices |
        if [$choices[].finish_reason | select(. != null)] != ["stop"]
        then error("生成被截断或缺少正常结束标记") else . end |
        {model: $chunks[0].model, usage: ([$chunks[].usage | select(. != null)] | last),
         result: ([$choices[].delta.content // ""] | join("") | fromjson)}'
