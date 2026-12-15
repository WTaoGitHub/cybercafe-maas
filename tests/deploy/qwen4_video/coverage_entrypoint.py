"""Print a temporary GPUStack backend entrypoint for Basalt-Ada v0.7.3-ada.2.

Use the cache ID from the same model's [server] engine log line. See README.md.
The original server remains PID 1. Only selected numeric startup fields are copied.
"""
import argparse
import re
import shlex


SERVER = ["/opt/basalt/bin/basalt", "serve"]
FILTER = r"""
NR<=n {next}
function emit(field, message, count,    j, values) {
    values = ""
    for (j=0; j<count; j++) {
        if (!match(message, /[0-9]+([.][0-9]+)?/)) return
        values = values " " substr(message,RSTART,RLENGTH)
        message = substr(message,RSTART+RLENGTH)
    }
    print "Q4MEM " field values
}
{
    sub(/^[0-9][0-9]-[0-9][0-9] [0-9:]+ /, "")
    if (!sub(/^basalt( generate| serve)?: /, "")) next
}
/^FileExpertSource: allocating .* cache complement/ { emit("allocated_GiB",$0,1) }
/^FileExpertSource: .* free places for the adaptive swaps/ { emit("spares_count_sizes_MiB",$0,3) }
/^FileExpertSource: .* cache complement ready: resident / { emit("resident_pinned_GiB",$0,2) }
/^FileExpertSource: .* lendable slots keep their experts in RAM/ { emit("backed_lendable",$0,2) }
/^resident RAM mode: / { emit("resident_GiB_gpu_count",$0,2) }
/^RAM top-up: / { emit("topup_GiB_count_total_GiB",$0,3) }
/^RAM floor / { emit("floor_cache_free_file_target_GiB",$0,5) }
"""

WATCH = r"""
(
    file="$HOME/.cache/basalt/$1/engine.log"
    if ! command -v awk >/dev/null || ! command -v sleep >/dev/null; then
        echo 'Q4MEM missing_tools'
        exit 1
    fi
    start=0
    if [ -f "$file" ]; then start=$(awk 'END{print NR+0}' "$file"); fi
    echo 'Q4MEM watching'
    i=0
    while [ "$i" -lt 360 ]; do
        sleep 2
        i=$((i+1))
        if [ -s "$file" ] && awk -v n="$start" 'NR>n && /resident RAM mode:|cache complement ready:/{ok=1} END{exit !ok}' "$file"; then
            sleep 8
            awk -v n="$start" @FILTER@ "$file"
            echo 'Q4MEM complete'
            exit 0
        fi
    done
    echo 'Q4MEM timeout'
) </dev/null &
shift
exec "$@"
"""


def entrypoint(cache_id):
    if not re.fullmatch(r"[a-f0-9]{16}", cache_id):
        raise ValueError("Expected the 16-character model cache ID")
    script = WATCH.replace("@FILTER@", shlex.quote(FILTER))
    return shlex.join(["/bin/sh", "-c", script, "q4mem", cache_id, *SERVER])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache_id")
    print(entrypoint(parser.parse_args().cache_id))
