#!/usr/bin/env bash
# 用 Bash、curl 7.76+ 和 jq 1.6+ 复测 prepare_150.py 生成的一窗。
# 设置 MAAS_BASE_URL 为 MaaS 入口根地址，运行 bash run_maas_window.sh input/8.json。
# 默认读脚本旁的 request.json。交互输入推理 Key、重定向单行 Key 文件或设置 MAAS_API_KEY。
# 每次发出一个计量请求。只检查流完整性，不评判视频标注质量。
set -euo pipefail
body=${1:-"$(dirname "$0")/request.json"}
: "${MAAS_BASE_URL:?请设置 MaaS 业务入口根地址}"
model=Qwen4-35B-A3B-Lite-EDL
jq -e --arg model "$model" '(.model == "qwen4-35b-a3b-ud-q4-k-xl" or .model == $model) and .stream == true and .store == false
       and (.input[0].content[1].type == "input_image")' "$body" >/dev/null
if [[ -z ${MAAS_API_KEY:-} ]]; then
    # 单行文件末尾没有换行时，read 已赋值但因读到 EOF 返回 1。
    read -rs -p 'MaaS 推理 Key: ' MAAS_API_KEY || :
    if [[ -t 0 ]]; then echo >&2; fi
fi
MAAS_API_KEY=${MAAS_API_KEY%$'\r'}
: "${MAAS_API_KEY:?推理 Key 不能为空}"

echo '正在请求 MaaS，流结束后显示结果…' >&2
printf 'Authorization: Bearer %s\n' "$MAAS_API_KEY" |
    curl -q -sSN --fail-with-body --connect-timeout 10 --max-time 600 \
        -H @- -H 'Content-Type: application/json' --data-binary "@$body" \
        "${MAAS_BASE_URL%/}/maas/v1/responses" |
    jq -Rne --arg model "$model" '
        [inputs | if startswith("{") then error(.) else . end
         | select(startswith("data:")) | .[5:] | fromjson
         | if .type == "error" or .type == "response.failed" or .type == "response.incomplete"
           then error(tostring) else . end] as $events |
        if any($events[]; .response != null and .response.model != $model)
        then error("Responses 事件模型 ID 与预期不符") else . end |
        [$events[] | select(.type == "response.completed") | .response] as $done |
        if ($done | length) != 1 or $done[0].status != "completed" then
            error("未收到唯一的完成事件，请核对收据后再决定是否重试")
        else
            ([$events[] | select(.type == "response.output_text.delta") | .delta] | join("")) as $text |
            ([$done[0].output[].content[]? | select(.type == "output_text") | .text] | join("")) as $final |
            if $text == "" or $text != $final then error("流式正文与最终正文不一致")
            else {model: $done[0].model, usage: $done[0].usage, result: ($text | fromjson)} end
        end'
