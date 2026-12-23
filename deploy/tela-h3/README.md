# MiniMax H3 on GPUStack

The pilot uses Tela v0.5.18 with CUDA 12.8, the FL2VA W4A8 checkpoint and the AnyFlow 2.0 T2VA four-step adapter. It runs a single replica with a 14 GiB Tela VRAM budget on a CUDA worker with the verified Tela cache.

## Ref2VA with Pika H3 Flex

The [six-step deployment](ref2va-pika-model.yaml) uses the existing Tela v0.5.18 CUDA backend on one GPU selected by GPUStack. Set `cluster_id` to the cluster that mounts the shared model volume. GPUStack exposes the model as the authenticated route `minimax-h3-ref2va-int4-pika-6step`.

Publish the bundle under `/srv/maas/models/tela-h3-ref2va-pika-6step` on the shared model volume. Hard-link the existing Ref2VA W4A8 checkpoint as `models/diffusion_models/minimax-h3-ref2va-int4-pika-6step.safetensors` to match the route name. Reuse the text encoder and both VAEs from the verified AnyFlow bundle. Add the official [Pika Ref2VA BF16 adapter](https://huggingface.co/Pika-Labs/Pika-H3-Flex/blob/ca45d99f9b1d1859ffb9dc1cd6bfaaa994257f56/comfy/loras/pika_h3_flex_ref2va_comfy_bf16.safetensors) under `models/loras/`. Its SHA-256 is `e4d058fbd027377b925a0ee607b514ddd9037873fee3afa05d73b302e6f7f8e1`. Verify all five files against `SHA256SUMS` before exposing the bundle to GPUStack.

Use the [Tela Ref2VA six-step LCM schedule](https://github.com/sfumato-ai/tela/blob/v0.5.18/docs/cli.md#official-turbo--distiller-knots). The adapter runs alongside the W4A8 weights in Tela's branch mode. Use the same image and video reference acceptance as the AnyFlow variant to verify that the authenticated GPUStack route accepts both inputs and returns decodable audio and video.

To switch variants with one inference slot, wait for the current route's active and queued jobs to finish, scale its model to zero in GPUStack, and wait for its instance list to empty. Bring up one replica of the target variant and verify its route. The [AnyFlow manifest](ref2va-anyflow-model.yaml) records the parked state at zero replicas. [Deployment issue #118](https://github.com/WTaoGitHub/cybercafe-maas/issues/118)

On 2026-12-11, the AnyFlow model had zero ready replicas and an empty instance list before the Pika model was created. GPUStack automatically placed the new replica on an RTX 4080 SUPER in cluster 2. The authenticated route rejected anonymous readiness with 401 and accepted a key scoped to the new model. The image and video reference job ran six steps according to the Tela log. Engine generation took 192.10 seconds. The output decoded as 736×1312 H.264 at 24 fps for 73 frames with 48 kHz AAC stereo. The decoded soundtrack matched the guide. Deleting the job returned success, its content then returned 404, and the revoked test key returned 401.

## Ref2VA with AnyFlow 2.0

The [Ref2VA deployment](ref2va-anyflow-model.yaml) adds a separate authenticated route for generation from reference media. It reuses the Tela v0.5.18 custom backend and requests one GPU with automatic worker selection. Set `cluster_id` to the cluster that mounts the shared model volume. The model name matches the checkpoint stem because GPUStack can rewrite the request's `model` field to the route name.

Publish the bundle under `/srv/maas/models/tela-h3-ref2va-anyflow-4step` on the shared model volume. Hard-link the verified W4A8 text encoder and both VAEs from the Pika bundle if they share a filesystem. Keep the Tela subdirectories and verify all five relative paths and hashes with the bundle's `SHA256SUMS` before publishing.

| File | Bundle location | SHA-256 |
| --- | --- | --- |
| [Sfumato Ref2VA W4A8](https://huggingface.co/sfumato-ai/MiniMax-H3-INT4/blob/7b3aca37f1a8447cf60e64108a0e6ae12a5cec2b/dit/minimax-h3-ref2va-int4.safetensors) | `models/diffusion_models/minimax-h3-ref2va-int4-anyflow-4step.safetensors` | `158ea7d687b3d91a71a99eb6ebbac342b11a651d8c34481331be88ecac69d7ea` |
| [AnyFlow 2.0 Ref2VA BF16](https://huggingface.co/sfumato-ai/AnyFlow2-H3-safetensors/blob/307aed09492004934638de633180ac1b718b82fb/anyflow2_h3_ref2va_33b_4step_bf16.safetensors) | `models/loras/anyflow2_h3_ref2va_33b_4step_bf16.safetensors` | `edd7064a18d9d491be483fae8474800cd3d9a60ef6295c9b2d46493448251262` |

Use the [Tela Scene 1 assets](https://huggingface.co/datasets/sfumato-ai/tela-showcase/tree/fdb8cf7b07ecf2451a39a364c461d5e6b4abc86a/canonical) for acceptance. Scale `dama_sheet_final.png` to 1344 pixels wide while preserving its aspect ratio. Submit that PNG and `guide-crush-3s.mp4` as two multipart `ref` fields to the GPUStack proxy's `POST /v1/videos`. Use `01_dama_crush_ref2va.txt`, `size=0.92mp`, `frames=73`, `seed=1489` and `audio=forced` to retain the guide audio. Poll the job, verify both output streams decode, then delete the job and confirm its content returns 404. Use `tela.wall_ms` to measure the engine's render interval through MP4 creation. Revoke the temporary inference key after the check.

On 2026-12-10, GPUStack v2.2.3 automatically placed the Ref2VA replica on an RTX 4080 SUPER. Its `authed` route returned 401 anonymously and 200 to the scoped key. The job returned 202, and the Tela log confirmed the four-step AnyFlow schedule with both reference inputs. Engine generation took 193.72 seconds on this first request. The result decoded as 736×1312 H.264, 73 frames at 24 fps, with 48 kHz AAC stereo matching the guide's sample rate. The resulting subject wore the reference sheet's headband, necklace and dress. The content endpoint returned 404 after deletion, and both temporary verification keys were revoked. The existing two FL2VA replicas also reported Ready. [Deployment issue #115](https://github.com/WTaoGitHub/cybercafe-maas/issues/115)

## Pika FL2VA six-step comparison

The [Pika deployment](fl2va-pika-model.yaml) uses v0.5.26-cu128 on the shared custom backend. Other profiles retain v0.5.18-cu128. Set `cluster_id` to the intended cluster when creating the model through GPUStack. The manifest requests one GPU, lets GPUStack select the worker, and creates an authenticated generic proxy route.

Publish the verified bundle under `/srv/maas/models/tela-h3-fl2va-pika-6step` on the shared model volume. Keep the original W4A8 FL2VA, W4A8 Qwen3-VL encoder and both VAEs in their usual Tela subdirectories. Name the existing FL2VA checkpoint `minimax-h3-fl2va-int4-pika-6step.safetensors` inside this bundle to match the new route. The file contents are identical to the AnyFlow base. Place the official [Pika FL2VA BF16 adapter](https://huggingface.co/Pika-Labs/Pika-H3-Flex/blob/ca45d99f9b1d1859ffb9dc1cd6bfaaa994257f56/comfy/loras/pika_h3_flex_fl2va_comfy_bf16.safetensors) in `models/loras/`. Its SHA-256 is `68783e6447696ec365d13c0554941e070bee4cfea13c37da52498ec4f9a53f89`. Verify all five files against `SHA256SUMS` at the root of the bundle. The six-step Euler schedule follows [Tela's FL2VA Pika benchmark](https://github.com/sfumato-ai/tela/blob/v0.5.18/scripts/plots/bench_speedup_vs_comfyui.py#L253-L275).

For the comparison, post the [original washer prompt](../../tests/deploy/tela_h3/washer-15s.txt) through the new GPUStack route to `/v1/videos`. Use the model name from the manifest, `size=1376x768`, `frames=360`, `seed=120904` and `audio=generate`. Pass no images. Measure generation time using the [project timing rule](../../AGENTS.md#视频生成耗时). Compare when the door begins to open, what falls out, and whether the shot stays continuous. For a matching 15-second export, use the first 360 frames at 24 fps, crop to 1366×768 and set the display aspect ratio to 16:9.

On 2026-12-10 GPUStack automatically scheduled the Pika replica on an available RTX 4080 SUPER. The route returned 401 for anonymous readiness and accepted the scoped inference key. The Tela log confirmed the FL2VA adapter and six sampling steps. The job rendered 362 frames in 466.38 seconds and took 473.07 seconds from acceptance to download. The 15-second export decoded with H.264 video and 32 kHz AAC stereo. The artifact returned 404 after deletion and the temporary key was revoked.

On this seed the door visibly began opening around 13.0 seconds with Pika and 13.3 seconds with AnyFlow. Pika kept more of the machines in frame. AnyFlow pushed in closer to the lighthouse and waves. Both showed ordinary laundry falling out and ended before its impact on the floor was visible. Pika took 144.73 seconds longer than the 328.34-second AnyFlow run. The runs used different workers of the same GPU type. Pika was the first request on a replica backed by the shared volume, while AnyFlow used a local cache.

### Pika v0.5.26 regression (2026-12-23)

Build with BuildKit using [Dockerfile.v0.5.26](Dockerfile.v0.5.26) and the [Linux cu128 archive](https://github.com/sfumato-ai/tela/releases/tag/v0.5.26) renamed to `tela.tar.gz`. Pass `--build-arg BASE_IMAGE=<registry>/maas/tela-h3@sha256:aaf2a011de644dba18cdeab6af8b1819f10b523884a91052b179b48eda62e702` to reuse the verified media tools. The [archived backend](../gpustack-models/backends/tela-h3-w4a8-custom.yaml) pins both images. For rollback drain jobs, scale Pika to zero, wait for no instances, restore v0.5.18-cu128 and 20gb RAM, then scale to one.

GPUStack 2.2.3 scheduled both fresh replicas on the same RTX 4080 SUPER with 14gb VRAM budget. MyMacbook submitted the washer case above. At 20gb host budget v0.5.26 rejected the request before sampling (2.39 GiB available, 2.50 reserved, 1.07 needed for frames). On the 31.16 GiB host, 24gb passed. The subsequent budget test below supersedes this setting for FL2VA Pika. [TELAH3-INC-001](https://github.com/WTaoGitHub/cybercafe-maas/issues/159)

| Version | RAM budget | Ready (s) | Encode (s) | Sampling (s) | Decode (s) | Engine wall (s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| v0.5.18 | 20gb | 79.58 | 79.49 | 331.43 | 27.66 | 462.62 |
| v0.5.26 | 24gb | 184.39 | 1.36 | 303.47 | 19.58 | 347.46 |

One successful first request each, both cache misses. Engine time uses `tela.wall_ms` through MP4 creation, excluding startup, queue and download. The 24.9% reduction includes a large shift in encoding time and a different RAM budget. It does not establish warm throughput. Both outputs decoded to 362 frames with stereo AAC. The lighthouse beam differs, but both doors open near 13 s and the floor impact stays out of frame. The new authenticated route remains at one ready replica.

### FL2VA Pika budget comparison (2026-12-23)

MyMacbook repeated the same washer request through GPUStack on the same RTX 4080 SUPER with v0.5.26-cu128. Only the two Tela budgets changed. GPUStack still reserves 15 GiB of VRAM. Keep one authenticated replica at 15gb VRAM and 28gb host RAM on this 31.16 GiB host.

| VRAM / host RAM (GiB) | Ready (s) | Load (s) | Sampling (s) | Engine wall (s) | Peak VRAM (GiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 14 / 24 | 184.39 | 20.62 | 303.47 | 347.46 | 13.37 |
| 15 / 28 | 184.56 | 1.16 | 305.69 | 330.06 | 14.29 |

Each observation was the first request on a fresh replica. The 17.40 s reduction came primarily from loading. No disk spill warning appeared at 15/28. The two budgets changed together, so the individual contributions and warm throughput remain unknown. FFmpeg decoded both originals without errors. SHA-256 matched separately for decoded video and audio, and full-video SSIM was 1.000000.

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
