# MiniMax H3 FL2VA on GPUStack

The pilot uses Tela v0.5.18 with CUDA 12.8 and the FL2VA W4A8 checkpoint. It runs a single replica on a CUDA worker with the verified Tela cache. The custom backend can be reused for another model deployment with its own checkpoint, adapter and route.

## Build and deploy

1. Obtain the pinned [Tela Linux CUDA 12.8 archive](https://github.com/sfumato-ai/tela/releases/tag/v0.5.18). Extract the pinned FFmpeg build from the verified cache's `SOURCES` provenance with `xz -dc ffmpeg.tar.xz > ffmpeg.tar`. Place `tela.tar.gz`, `ffmpeg.tar` and the [Dockerfile](Dockerfile) in the build context. The build verifies both input digests.
2. Publish the Linux AMD64 image to the private worker registry. Set `version_configs.v0.5.18-cu128.image_name` in [backend.yaml](backend.yaml) to the registry manifest digest.
3. Present the FL2VA checkpoint, Qwen3-VL text encoder, audio and video VAEs, and FL2VA turbo adapter under `/srv/maas/model-cache/tela-v0.5.18-fl2va/models` on the selected worker. Preserve their Tela subdirectories and the verified `SHA256SUMS` marker. Files on the same filesystem as the existing Tela cache can be hard-linked. Verify the worker and model container can read the bundle as UID 10001.
4. Create the [FL2VA deployment](fl2va-model.yaml) at zero replicas. Set the cluster ID and select the exact GPU on the worker that has the local bundle. Create an authorized-principals generic proxy route with the model's checkpoint stem as its name. Grant the pilot operator before enabling one replica. GPUStack V2.2.3 can rewrite the request's `model` field from this route name.

## Acceptance and cleanup

Use the GPUStack route prefix `/model/proxy/<route_id>`. Verify that `/readyz` denies anonymous access and returns `ready: true` with the operator key. Submit a text prompt with `size=864x480` and `frames=73` to `/v1/videos`. Poll the returned job ID and download its `/content` as MP4. Verify the video and audio streams, then delete the job. A status timeout requires checking the original job ID before resubmitting.

The pilot writes media to the model container's dedicated temporary work directory. Save the downloaded file under the operator's local `/tmp`. `DELETE /v1/videos/<id>` removes the artifact after the local copy is verified. The server also has a 30-minute job TTL and a completed-artifact storage cap. Confirm `/content` returns 404 after deletion. To disable the pilot, stop submissions, finish or clear the active job, and set replicas to zero through GPUStack. The verified weights can be reused.

## Test deployment

The 2026-12-09 pilot used registry manifest `sha256:aaf2a011de644dba18cdeab6af8b1819f10b523884a91052b179b48eda62e702`. GPUStack v2.2.3 brought one replica to Ready on a dedicated RTX 4080 SUPER. Through the operator-only proxy, an anonymous readiness request returned 401, and an authenticated readiness request returned 200. Submission returned 202 and produced a decodable 864×480 MP4 with 73 frames at 24 fps and a 32 kHz stereo track. Time from acceptance to download was 90.85 seconds. Deletion returned success, the subsequent content request returned 404, and the job directory contained no video files.

The current GPUStack custom runtime marked the container privileged. The Tela process ran as UID/GID 10001 with no effective capabilities, and that user could read the weight files with write access denied. The deployed route uses the operator-only grant. [Pilot issue #112](https://github.com/WTaoGitHub/cybercafe-maas/issues/112)
