#!/usr/bin/env bash
# Compare one decoded video frame to a same-size input image using luma SSIM.
# Usage: bash compare_frame.sh VIDEO ZERO_BASED_FRAME INPUT_IMAGE
# Requires FFmpeg with the ssim filter. Set FFMPEG to override its path.
set -euo pipefail
if [[ $# != 3 || ! $2 =~ ^[0-9]+$ ]]; then
  echo "Usage: $0 VIDEO ZERO_BASED_FRAME INPUT_IMAGE" >&2
  exit 2
fi
"${FFMPEG:-ffmpeg}" -v error -i "$1" -i "$3" -filter_complex \
  "[0:v:0]select=eq(n\\,$2),setpts=PTS-STARTPTS,format=rgb24,format=yuv444p[frame];[1:v:0]format=rgb24,format=yuv444p[reference];[frame][reference]ssim=stats_file=-:shortest=1" \
  -frames:v 1 -f null - |
  awk '/^n:1 / {print; found=1} END {if (!found) {print "No matching video frame" > "/dev/stderr"; exit 1}}'
