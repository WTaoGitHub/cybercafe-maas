# MiniMax H3 FL2VA on GPUStack

The pilot uses Tela v0.5.18 with CUDA 12.8, the FL2VA W4A8 checkpoint and the AnyFlow 2.0 T2VA four-step adapter. It runs a single replica with a 14 GiB Tela VRAM budget on a CUDA worker with the verified Tela cache.

## Build and deploy

1. Obtain the pinned [Tela Linux CUDA 12.8 archive](https://github.com/sfumato-ai/tela/releases/tag/v0.5.18). Extract the pinned FFmpeg build from the verified cache's `SOURCES` provenance with `xz -dc ffmpeg.tar.xz > ffmpeg.tar`. Place `tela.tar.gz`, `ffmpeg.tar` and the [Dockerfile](Dockerfile) in the build context. The build verifies both input digests.
2. Publish the Linux AMD64 image to the private worker registry. Set `version_configs.v0.5.18-cu128.image_name` in [backend.yaml](backend.yaml) to the registry manifest digest.
3. Present the FL2VA checkpoint, Qwen3-VL text encoder, and audio and video VAEs under `/srv/maas/model-cache/tela-v0.5.18-fl2va/models` on the selected worker. Preserve the existing Tela subdirectories and verified `SHA256SUMS` marker. Put the pinned [AnyFlow T2VA adapter](https://huggingface.co/sfumato-ai/AnyFlow2-H3-safetensors/blob/307aed09492004934638de633180ac1b718b82fb/anyflow2_h3_t2va_33b_4step_bf16.safetensors) in `models/loras/` and check its SHA-256 `22234786c8abab54e06c4dabfc848ab0815b4b06f298be05184a053f563d5f9e`. Hard-link files from the Tela cache when both paths share a filesystem. Verify that UID 10001 can read the model bundle.
4. Apply the [FL2VA deployment](fl2va-model.yaml) at zero replicas. Set the cluster ID and select the exact GPU on the worker that has the local bundle. For an existing deployment, wait for the previous instance to exit before updating the backend parameters. Set the generic proxy route named after the checkpoint stem to `authed` to allow authenticated users whose API keys permit the model. For an existing route, update its access policy in GPUStack. GPUStack V2.2.3 can rewrite the request's `model` field from this route name.

## Acceptance and cleanup

Use the GPUStack route prefix `/model/proxy/<route_id>`. Verify that `/readyz` denies anonymous access and returns `ready: true` with an inference key that permits the model. Submit a text prompt with `size=864x480` and `frames=73` to `/v1/videos`. Poll the returned job ID and download its `/content` as MP4. Verify the video and audio streams, then delete the job. A status timeout requires checking the original job ID before resubmitting.

The pilot writes media to the model container's dedicated temporary work directory. Save the downloaded file under the operator's local `/tmp`. `DELETE /v1/videos/<id>` removes the artifact after the local copy is verified. The server also has a 30-minute job TTL and a completed-artifact storage cap. Confirm `/content` returns 404 after deletion. To disable the pilot, stop submissions, finish or clear the active job, and set replicas to zero through GPUStack. The verified weights can be reused.

To roll back to the eight-step profile, scale the deployment to zero and wait for the instance to exit. Apply the [original backend parameters](https://github.com/WTaoGitHub/cybercafe-maas/blob/a9589a34/deploy/tela-h3/fl2va-model.yaml) with the cached FL2VA turbo adapter, then bring up one replica.

## Test deployment

The initial eight-step pilot on 2026-12-09 used registry manifest `sha256:aaf2a011de644dba18cdeab6af8b1819f10b523884a91052b179b48eda62e702`. GPUStack v2.2.3 brought one replica to Ready on a dedicated RTX 4080 SUPER. Through the operator-only proxy, an anonymous readiness request returned 401, and an authenticated readiness request returned 200. Submission returned 202 and produced a decodable 864×480 MP4 with 73 frames at 24 fps and a 32 kHz stereo track. Time from acceptance to download was 90.85 seconds. Deletion returned success, the subsequent content request returned 404, and the job directory contained no video files.

For the 15-second comparison at 768p, the original 14 GiB, eight-step profile took 509.18 seconds from acceptance to download. AnyFlow at 14 GiB took 328.34 seconds. The prompt and seed were identical and both exports had 360 frames at 24 fps with stereo audio. The AnyFlow clip showed the washer opening later than requested, so check shot timing when choosing the faster profile.

The AnyFlow deployment reused the model and restricted route. Its 73-frame acceptance render took 124.84 seconds from acceptance to download. Tela reported four denoising steps. Local decode succeeded for 864×480 video at 24 fps and 32 kHz stereo audio. After deletion, the content endpoint returned 404.

On 2026-12-10 the existing route switched to `authed`. Anonymous readiness returned 401 and an all-models inference key returned 200. The same key submitted two 864×480 videos with 73 frames, seed 42, the same prompt and the four-step AnyFlow adapter. Supply the opening PNG as multipart `first-frame` for I2VA and add `last-frame` for FL2VA. The inputs showed a laundromat and a close-up of a lighthouse inside a washer door. Both videos decoded at 24 fps with 32 kHz stereo audio, and both content endpoints returned 404 after deletion.

For this image pair, decoded first-frame luma SSIM was 0.927 for both jobs. Last-frame SSIM against the closing image was 0.949 with the closing image supplied and 0.319 with only the opening image supplied. The two input images scored 0.285 against each other. To repeat the measurement on a 73-frame output, run `bash tests/deploy/tela_h3/compare_frame.sh video.mp4 0 start.png` and repeat with `72 end.png`. The [comparison script](../../tests/deploy/tela_h3/compare_frame.sh) requires FFmpeg and equal image and video dimensions.

The current GPUStack custom runtime marked the container privileged. The Tela process ran as UID/GID 10001 with no effective capabilities, and that user could read the weight files with write access denied. The initial pilot used an operator-only grant. [Pilot issue #112](https://github.com/WTaoGitHub/cybercafe-maas/issues/112)
