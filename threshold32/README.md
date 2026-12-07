# 32 输入阈值电路

模块 `threshold32` 有 32 位输入 `x` 和 1 位输出 `y`。当且仅当输入中至少有 12 个 `1` 时，`y` 为 `1`。工程使用完整计数后比较作为固定基线，比较不同实现映射后的标准单元总面积和最坏输入到输出路径延迟。

[实验报告](REPORT.md) 记录四轮设计探索、最终面积与延迟取舍以及失败和重试。全部 56 个配置的结果在 [variants.csv](variants.csv)。统一使用 Yosys/ABC 和 Nangate45 Typical，表中延迟为未计入布线寄生的映射估计。

## 从哪里读起

- **先理解电路。** [详细报告的第 1、2 节](REPORT.md) 从 11 个和 12 个 `1` 的输入讲起，推导完整计数基线、压缩树、直接判阈值和排序网络。
- **再看实验怎样做。** [面积–延迟图和四轮探索记录](REPORT.md) 解释哪些候选同时改善两项指标，哪些需要用面积换速度，以及哪些尝试导致回退。
- **最后复查正确性。** [形式验证与失败记录](REPORT.md) 解释全输入空间检查、门槛 13 的错误例子和 BDD 节点上限后的重试。

## 目录

- [finalists/](finalists/) 包含基线和四个 Pareto 候选。每个目录含 RTL、映射网表、两者的 AIG 和验证结果。
- [explore.py](explore.py) 生成候选、综合并评估。[check.py](check.py) 可通过规范 ROBDD 复查整个 32 位输入空间的等价性。
- [evidence.zip](evidence.zip) 保留所有探索尝试、失败日志、复跑结果和证据。

## 复查与复现

在 Linux 上执行以下命令。复查已生成的 AIG 只需 Python 标准库。

```bash
python3 check.py finalists/carry.wallace.parallel_or.b3/mapped.aag
```

重新综合需要 Yosys/ABC 和固定版本的 Nangate45 Liberty 文件。[实验报告的复现说明](REPORT.md#复现)
