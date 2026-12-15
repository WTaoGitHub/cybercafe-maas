"""Collect numeric expert and KV events for a bounded GPUStack diagnostic run.

Use the cache ID from the same model's [server] engine log line. See README.md.
The original server remains PID 1. Only selected numeric fields are copied.
"""
import argparse
import re
import shlex


SERVER = ["/opt/basalt/bin/basalt", "serve"]
FILTER = r"""
NR<=n || NR>end {next}
function emit(field, message, count,    j, values) {
    values = ""
    for (j=0; j<count; j++) {
        if (!match(message, /[0-9]+([.][0-9]+)?/)) return
        values = values " " substr(message,RSTART,RLENGTH)
        message = substr(message,RSTART+RLENGTH)
    }
    print "Q4DYN " NR, stamp, field values
}
{
    stamp = substr($0,7,8)
    if (stamp !~ /^[0-9][0-9]:[0-9][0-9]:[0-9][0-9]$/) stamp="--"
    sub(/^[0-9][0-9]-[0-9][0-9] [0-9:]+ /, "")
    if (!sub(/^basalt( generate| serve| batch| batch adapt| kv)?: /, "")) next
    sub(/^warning: /,"")
}
/^FileExpertSource: allocating .* cache complement/ { emit("allocated_GiB",$0,1) }
/^FileExpertSource: .* free places for the adaptive swaps/ { emit("spares_count_sizes_MiB",$0,3) }
/^FileExpertSource: .* cache complement ready: resident / { emit("resident_pinned_GiB",$0,2) }
/^FileExpertSource: .* lendable slots keep their experts in RAM/ { emit("backed_lendable",$0,2) }
/^resident RAM mode: / { emit("resident_GiB_gpu_count",$0,2) }
/^RAM top-up: / { emit("topup_GiB_count_total_GiB",$0,3) }
/^RAM floor / { emit("floor_cache_free_file_target_GiB",$0,5) }
/^elastic KV: .*cells backed per session/ { emit("kv_plan",$0,3); next }
/^elastic KV: .*cells backed .*MiB.*expert cache/ { emit("kv_grow",$0,5); next }
/^elastic KV: .*cells backed, the expert cache/ { emit("kv_trim",$0,5); next }
/^elastic KV: slot .* grows/ { emit("kv_pressure",$0,5); next }
/^expert cache [0-9]+ slots,/ { emit("slots_GiB",$0,2); next }
/prompt path borrows/ { sub(/CUDA0 /,""); emit("prompt_slots_GiB",$0,2); next }
/^a read keeps its buffers/ { emit("own_GiB",$0,1); next }
/^a read lends cache slots/ { emit("loan_tokens_chunk_need_free_floor",$0,5); next }
/^async loan return: restored/ { emit("restored",$0,2); next }
/^async loan return:/ { emit("return",$0,2); next }
/^VRAM: .* experts moved/ { emit("to_ram",$0,2); next }
/^VRAM: .* RAM homes released/ { emit("release",$0,3); next }
/^window [0-9]+: .* swaps in/ { emit("adapt",$0,6); next }
/routed experts in the cache/ { emit("moved",$0,3); next }
/the expert cache .* -> / { emit("resize",$0,3); next }
/^RAM .*GiB free/ { emit("free_GiB",$0,1); next }
/^prompt path warmed/ { emit("warm",$0,2); next }
"""

WATCH = r"""
(
    file="$HOME/.cache/basalt/$1/engine.log"
    start=0
    if [ -f "$file" ]; then start=$(awk 'END{print NR+0}' "$file"); fi
    i=0
    while [ "$i" -lt 1500 ]; do
        if [ $((i%15)) -eq 0 ]; then date '+Q4CLOCK %s %H:%M:%S'; fi
        if [ -s "$file" ]; then
            end=$(wc -l <"$file")
            if [ "$end" -gt "$start" ]; then
                awk -v n="$start" -v end="$end" @FILTER@ "$file"
                start=$end
            fi
        fi
        sleep 1
        i=$((i+1))
    done
) </dev/null &
shift
exec "$@"
"""


def entrypoint(cache_id):
    if not re.fullmatch(r"[a-f0-9]{16}", cache_id):
        raise ValueError("Expected the 16-character model cache ID")
    script = WATCH.replace("@FILTER@", shlex.quote(FILTER))
    return shlex.join(["/bin/sh", "-c", script, "q4dyn", cache_id, *SERVER])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache_id")
    print(entrypoint(parser.parse_args().cache_id))
