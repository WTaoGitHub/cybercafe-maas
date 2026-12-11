# Qwen3.5 MTP 单卡测试镜像

供 GPUStack 运行 NVIDIA 单卡 Qwen3.5 的 MTP 启动试验。基于已验证的 Linux amd64 vLLM 0.34.0 CUDA 13.0.2 镜像，回移 [PR #54201](https://github.com/vllm-project/vllm/pull/54201) 在 aa8fd088a7f05a92e26f28c3b6fb649c3c841775 的单阶段词表共享改动。背景见 [Issue #117](https://github.com/WTaoGitHub/cybercafe-maas/issues/117)。

在只有一个流水线阶段（PP=1）时，MTP 构造函数跳过输入词表和输出层的临时分配，权重加载器跳过这两张对应的主模型权重，随后由 vLLM 的 proposer 接入主模型已有模块。补丁适配 0.34.0 的进程组接口，处理 NVIDIA 和通用 Qwen3.5 MTP 实现；多个流水线阶段沿用该版本原有路径。镜像继承基础镜像的入口和运行参数。启用 MTP 由模型部署参数控制。

## 构建与验证

需要 Linux、Python 3.12、GNU patch、skopeo 和有足够空间的临时目录。验证脚本使用 Docker。将 BASE 设置为有访问权的基础镜像仓库名（不含标签），将 DEST 设置为已授权的测试镜像完整标签。拉取与发布使用各自的私仓认证和 CA。保存下方命令所用的工作目录，在同一文件系统内创建两个镜像目录，以便硬链接复用原始层。

```sh
set -eu
src=$(pwd)  # 在本 README 所在目录执行
work=$(mktemp -d)
base_digest=sha256:cf5b2fdd087eb4f6d261736967cc5cde974bd22ff4df50365f8fa419b6b4c484
verify_tag="qwen-mtp-check:$(basename "$work")"
skopeo copy --preserve-digests "docker://$BASE@$base_digest" "dir:$work/base"
python3 "$src/build.py" "$work/base" "$work/child"
skopeo copy "dir:$work/child" "docker-daemon:$verify_tag"
docker run --rm --network none --runtime runc -e HF_HUB_OFFLINE=1 \
    -v "$src/check_sharing.py:/tmp/check_sharing.py:ro" \
    --entrypoint python3 "$verify_tag" -B /tmp/check_sharing.py
skopeo copy --preserve-digests "dir:$work/child" "docker://$DEST"
skopeo inspect --raw "docker://$DEST" > "$work/readback.json"
cmp "$work/child/manifest.json" "$work/readback.json"
docker image rm "$verify_tag"
rm -r -- "$work"
```

CPU 测试运行镜像内真实的 NVIDIA MTP 构造函数和 proposer 的共享函数，用小词表检查共享对象一致性、权重过滤和 logits。GPU 启动峰值、模型输出和投机接受率需要在目标硬件上单独验收。
