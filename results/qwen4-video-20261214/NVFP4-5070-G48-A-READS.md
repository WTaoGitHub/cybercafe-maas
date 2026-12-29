# RTX 5070 G48-A 的专家权重回读

[任务 #164](https://github.com/WTaoGitHub/cybercafe-maas/issues/164) · [原始测试](NVFP4-5070-G48-A.md) · [35 组回读与请求时间对照](nvfp4-5070-g48-a-read-groups.csv)

**1,522/1,522 统计启动时计划借出的显存位置。运行时，Basalt v0.11.0 处理长输入可以借到这批位置之外。** 如果某个被借走的专家原先只有显存一份，借走后引擎查不到可用副本，就会回到模型文件取权重。文件页未在本机缓存时，无盘 worker 才需要从网络文件系统（NFS）读取。

本次 35 组回读的起点全部集中在新请求首段正文之前约 3.1 秒，文件偏移对应 82 个不同专家的起始页。证据最支持新输入开始处理时批量取专家。**没有逐次记录引擎的借用边界和文件调用栈，无法认定每次都恰好多借了几个位置，也无法从这轮数据确认哪次显存分配令边界移动。**

## 从 100% 到文件读取

按 [Basalt v0.11.0](https://github.com/jesdga95/basalt/tree/14a54d72362ff3c92d15acc19fd3054cf20bc3b6) 单卡路径核对。沿用[正式 G](../../deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml) 的 `--kv-pool on --prefill 11232 --adapt-swaps 16`，每路上限改为 49,152。以下位置均从 0 编号，指存放专家权重的显存位置，与两个并发请求槽分开计算。

1. **启动时怎么算。** 专家是模型按输入选择的子网络。引擎把常用专家放在显存，其余放入内存。KV 缓存保存已处理 token 的注意力计算结果，随上下文增长可以占用专家缓存的尾部。启动记录有 4,650 个显存位置，KV 预计占 363 个，计划借出总数为 1,522，反推输入处理预算为 1,159 个。引擎为这段尾部额外保留了内存副本，所以覆盖率为 100%。前 3,128 个位置不在该分母内。[预算合并](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/load/resident_plan.cpp#L209-L237) · [副本选择](https://github.com/jesdga95/basalt/blob/v0.11.0/src/core/expert_source_complement.cpp#L380-L396) · [覆盖计数](https://github.com/jesdga95/basalt/blob/v0.11.0/src/core/expert_source_complement.cpp#L548-L554)
2. **为什么实际边界能移动。** 启动时只把 KV 尚未分配的部分计入 363。运行时还需保留空闲显存，空闲量不足时，额外的缺口也由专家缓存让出。引擎收缩显存后，按剩余位置重新计算输入缓冲区的起点。[预估范围](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/load/cache_size.cpp#L596-L605) · [收缩条件](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/kv.cpp#L588-L596) · [收缩和重新规划](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/kv.cpp#L719-L751) · [重算起点](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/memory.cpp#L29-L49)
3. **为什么双路也能借到无备份位置。** 输入处理（prefill）在生成首字前计算整段输入。该版本的 `PromptRead::lend` 将 `beside_` 设为假，当前输入独占这一步，其他请求等待。只有 `beside_` 为真时才按仍有备份的位置数限制借用。单卡先尝试独立分配缓冲区，空间不足则从当前缓存尾部借，并将对应专家标为 `kNotResident`。因此两个客户端同时有请求在途，仍可能走允许读文件的分支。[独占与限制条件](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/prompt_read.cpp#L326-L375) · [选择缓冲区](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/prompt_read.cpp#L401-L472) · [修改驻留表](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/prompt_read.cpp#L518-L529)
4. **什么时候真的读文件。** 大块流式路径的[门槛随实测传输速度变化](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/load/helpers.cpp#L107-L117)，本次未归档实际门槛。这一路径会遍历各层非显存驻留专家，即使后面有的专家用不上，也可能提前取权重。引擎先找内存副本及临时替代副本，均未找到时才返回文件映射。能取得文件描述符和偏移时，后台线程用 `pread` 按偏移读入缓冲区。归还借用空间时也能通过同一来源取回权重。调用文件路径不等于发生 NFS 网络读取，本机已有的文件页可以满足读取。[流式选择条件](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/prefill/run.hpp#L148-L153) · [跨层准备](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/prefill/stream.cpp#L104-L138) · [内存与映射](https://github.com/jesdga95/basalt/blob/v0.11.0/src/core/expert_source.cpp#L613-L637) · [文件范围判定](https://github.com/jesdga95/basalt/blob/v0.11.0/src/core/expert_source.cpp#L564-L574) · [并行读取](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/prefill/staging.hpp#L118-L168) · [归还位置](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/prompt_read.cpp#L76-L86)

**可检验的判据。** 设本次输入前显存专家位置比启动时少了 S 个，实际借出 P 个位置。在初始连续备份布局下，借用起点为 4,650 − S − P。若 S + P > 1,522，就越过了启动备份起点 3,128。例如 P 恰为 1,159，S 为 366，便有 3 个位置落到范围外。这只是演算。46,004 个输入按[单卡均分规则](https://github.com/jesdga95/basalt/blob/v0.11.0/include/basalt/prefill/chunk_plan.hpp#L26-L51)一次处理完整输入时，预计分成五块，常规块长 9,216，不能把配置上限 11,232 所需的 1,159 个位置当作实测 P。最终还要逐个核对当时的专家和内存副本。

**自适应交换的作用。** 引擎会按使用频率更换显存位置里的专家。被换出者没有内存副本时，引擎先为它找备用空间，找不到就推迟本次交换。满足交换条件后，调入者可释放原有内存位置。若被换出者已有副本，常规单卡路径不会因此释放调入者的内存副本。相同位置在不同请求中可以对应不同文件偏移。没有证据表明是 64 个备用位置耗尽，也不能仅凭偏移变化断定交换破坏了备份。[交换条件](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/tiers.cpp#L382-L410) · [释放条件](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/tiers.cpp#L596-L606)

## 用原始数据检验

本次在 MyMacbook 离线分析。原压测在准生产 worker 10 上运行，客户端和 NFS 探针均在新 PC。只取[逐请求记录](nvfp4-5070-g48-a-near.csv)的 soak 阶段，与[服务端读取完成事件](nvfp4-5070-g48-a-reads.csv)按相对时间对齐。

- 按时间排序，间隔超过 1 秒另起一组。组内最长跨度 0.5903 秒，组间最小间隔 10.339 秒，阈值从 0.6 到 10 秒都得到相同的 35 组。每组期间均有一路已返回正文，另一路还在等首段正文。后者的 `begin_s + first_s` 减去该组第一笔完成时间为 3.003 至 3.183 秒，中位 3.090 秒。与测试时观察到的约 3.1 秒输入处理耗时一致。时间相关性无法单独标明调用栈。
- 在每组内按文件偏移合并相邻或重叠区间。18 组有 3 段，11 组有 2 段，6 组有 1 段。按上次探针核对的专家区间 [155189248, 18274746368) 和 40 层 × 256 个等长专家计算，单个专家占 1,769,488 字节。对编号 i，计算 `floor((155189248 + i × 1769488) / 4096) × 4096`。82 段起点全部匹配，每段都覆盖对应完整专家，起始编号互不重复。76 段长达 3 MiB，说明服务端读取范围可以超出单份权重。不能用 240.04 MiB 除以单份大小推算缺失专家数。[权重布局校验](https://github.com/jesdga95/basalt/blob/v0.11.0/src/core/expert_source.cpp#L289-L325) · [偏移计算](https://github.com/jesdga95/basalt/blob/v0.11.0/include/basalt/core/expert_source.hpp#L458-L462)
- 例如第 1 组在第 28.731 秒开始，请求 3 在第 31.835 秒收到首段正文。按零起始层号计算，层 24 和 28 的三段读取各自首笔完成时间最大相差 1.851 毫秒。全部 29 组多段读取均跨层，最远相差 36 层。结合固定时点，这更符合输入处理开始时跨层准备权重。输入处理末尾归还、视觉编码器归还和生成期间按需读取也有文件路径，现有证据不能逐笔排除。[视觉归还](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/vision.cpp#L416-L444) · [生成时的读取提示](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/decode/expert_dispatch.cpp#L42-L56)

对照表中 `other_seq` 为已返回正文的请求，`prefirst_seq` 和 `prefirst_win` 为尚未返回正文的请求及原窗口，`flat_id` 是按文件偏移推算的层号 × 256 + 层内专家号。NFS 探针没有进程内请求 ID，配对只表示时间重叠。

## 如何确定是哪次借用越界

若继续验证，沿用 G48-A，在 GPUStack 临时副本中先保留[每次 KV 调整前后的槽数](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/kv.cpp#L763-L769)及[输入借用日志](https://github.com/jesdga95/basalt/blob/v0.11.0/src/models/qwen4exp/serve/prompt_read.cpp#L466-L473)。为精确归因，还需同步记录借用起点、被借专家的内存副本状态和文件读取来源，按时间与偏移对照 NFS。若起点低于 3,128 且缺副本编号与回读匹配，即可确认借用超出预算。若仍在范围内，应追踪对应编号的交换和回填记录。仅增加主机空闲内存不一定扩大启动时计划的备份范围。

本次未启动模型、调整生产配置或重跑负载。
