# Phai-M1 on GPUStack

The pilot runs ComfyUI v0.47.0 with the Phai-M1 22B distilled INT8 model. It uses the same NFS layout and NVIDIA CUDA 13.0 runtime already used for the [OvisOCR3 deployment](../ovisocr3/README.md). The runtime build reuses the published Linux amd64 base manifest `sha256:55c9bcee9fc66644b139fddae8a7a03e4c0c8a25ab5c64b0ce614554a8abf5d5`. Build this directory with `--build-arg BASE_IMAGE=<registry>/maas/vllm-openai@sha256:<digest>` and publish the result to the same private registry.

The pilot image is published as `maas/phai-m1-comfy:comfy-v0.47.0-pilot-r1` with manifest digest `sha256:7c219aa4957d24506a068d2547d8afab92073411135a92c1d747ca18f3dfb499`. The build used the Tencent PyPI mirror after package transfers from PyPI stalled.

## Shared weights and placement

Publish the four [ModelScope files](https://www.modelscope.cn/models/PhaiModelLab/Phai-M1/files) under `phai-m1-22b-distilled-int8-a3e5edc/` in the shared model export. The file names and directories match [the workflow](smoke-api.json) and [the ComfyUI search paths](model-paths.yaml). The text encoder and the two decoders come from [LTX-2.5](https://www.modelscope.cn/models/Lightricks/LTX-2.5/files). Verify the publisher's SHA-256 and byte count before moving the version into the export.

Use [backend.yaml](backend.yaml) with the derived registry manifest in `version_configs.comfy-v0.47.0.image_name`. For [model.yaml](model.yaml), set the target cluster ID. The model points to `SHA256SUMS` so GPUStack mounts its parent directory, which contains all four weights. Confirm the standard model root is available to the target pool through read-only NFS.

The pilot sets `--fast-disk` and `--cache-none` on the model through `backend_parameters`. ComfyUI reads offloaded weights from disk as needed and disables its intermediate node cache. These flags allowed a single 15-second 720p render to complete on the 32 GB worker after the original configuration ran out of host memory during video decoding. [Pilot run record](https://github.com/WTaoGitHub/cybercafe-maas/issues/108#issuecomment-7541797091)

GPUStack schedules one GPU per replica by available resources. The v2.2.3 create API needs an explicit empty `gpu_ids` list when `gpus_per_replica` is set. The scheduler used the 15 GiB VRAM claim. Its custom-backend log showed a 2 GiB RAM claim despite the 26 GiB setting, so check that the selected worker actually has at least 26 GiB of host RAM available before a pilot request. The observed 4080 SUPER had 15.57 GiB of VRAM available before deployment. The pilot budgets about 14 GiB for inference, and ComfyUI requests 1.5 GiB of free headroom using Dynamic VRAM. During the pilot, compare usage with the idle baseline and scale the replica down if GPU telemetry shows less than 1.5 GiB free.

## Verify and clean up

The model enables the GPUStack [generic proxy](../../docs/framework/P0-GATEWAY.md) with an explicit grant policy. Grant only the pilot operator access via the route's `/v2/model-routes/<route_id>/access` endpoint. First verify that GPUStack reports the replica running, that the ComfyUI process received both startup flags, and that ComfyUI reports Dynamic VRAM enabled. Check that an unauthenticated request is rejected before submitting the workflow.

POST [smoke-api.json](smoke-api.json) to `/model/proxy/<route_id>/prompt` using an authorized key. Read `/model/proxy/<route_id>/history/<prompt_id>` until the request succeeds or reaches a terminal error. Retrieve the MP4 using the `/view` path and the returned filename, subfolder and type. This gateway timed out on bodyless GET requests and returned the expected response when given a JSON body containing `{}`. Verify that both streams play, record elapsed time and memory peaks, and repeat with a different `noise_seed`. For a timeout where completion is unknown, check the existing prompt before retrying.

Clean up temporary keys and test outputs after verification. To retire the deployment, remove its replica, route and backend through GPUStack. The pinned image and verified NFS weights can be reused in subsequent deployments.
