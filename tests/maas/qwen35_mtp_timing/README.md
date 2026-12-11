# Qwen3.5 单卡 MTP 阶段计时

用于 Issue #114 中 vLLM 0.34.0 的 CUDA 单卡、V2 GPU runner、eager 模式实验。两组使用相同的 Qwen 补丁镜像、计时代码和工单。诊断仅在临时实例生效。模型按原 GPUStack 路由提供服务。

在本目录运行以下命令，输出临时 GPUStack backend version 的 entrypoint 值。沿用该镜像原有的 run_command（从 serve 开始）及其余参数。入口在实验容器的临时目录写入 Python 启动钩子并执行原 vllm 命令。先检查恢复探针能产生以下两种记录，再开始暖机。测试结束后恢复原模型和 backend version，移除临时实例。

```python
import base64
from pathlib import Path
import shlex
import zlib

payload = base64.b64encode(zlib.compress(Path('stage_timers.py').read_bytes())).decode()
bootstrap = (
    "import os,sys,tempfile,pathlib,base64,zlib;"
    "d=tempfile.mkdtemp(prefix='qwen-stage-timing-');"
    f"pathlib.Path(d,'sitecustomize.py').write_bytes(zlib.decompress(base64.b64decode({payload!r})));"
    "os.environ['PYTHONPATH']=d+os.pathsep+os.environ.get('PYTHONPATH','');"
    "os.execvp('vllm',['vllm',*sys.argv[1:]])"
)
print('python3 -c ' + shlex.quote(bootstrap))
```

从 GPUStack 实例日志读取记录。`QTIME_REQ` 每笔完成请求输出一次，依次为输入 token 数、输出 token 数、排队秒数、首 token 秒数、首次调度到首 token 秒数、首至末 token 秒数、后续每 token 平均秒数、抢占次数。首 token 耗时包含排队。请求并行时，各请求耗时会重叠。

`QTIME_GPU` 每秒汇总已完成的 CUDA 事件，按阶段给出累计调用次数与当前 CUDA 流上的累计毫秒数。`target` 是主模型前向，`sampling` 是主模型 logits 和采样路径，启用 MTP 时也包含候选校验相关操作。`draftprep` 与 `draft` 分别是候选准备与预测。含有长输入预填充的批次标为 `mixed`，其余标为 `decode`。该分类包含只有一个输入 token 的边界情况。事件区间可能含等待和 CPU 发射间隙，搬运流与调度不单独计时。计时代码自身也有开销。

暖机结束后留出空闲窗口，保存一次请求记录与 GPU 累计值。正式批次完成后等待日志刷新，再取一次记录。请求条数、输入和输出 token 数应与压测收据一致。两次 GPU 读数相减得到正式窗口内各阶段的计时，勿将并行请求耗时之和当作整批耗时。
