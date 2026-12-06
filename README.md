# EDA-Open-Questions-Exploration
A repository about high-freedom self-exploration for EDA open questions based on agents

## AIGER 安全验证器

给定同步硬件设计和选定的安全属性，验证器在资源预算内返回 `SAFE`、`UNSAFE` 或 `UNKNOWN`。安全结论附带对原始电路可检查的归纳不变式，不安全结论附带可在原始电路上重放的反例。

- [工程说明、运行方法和证书格式](aiger-verifier/README.md)
- [与固定 Berkeley ABC IC3/PDR 基线的完整对比](aiger-verifier/REPORT.md)
- [基准输入、逐实例结果、证书及失败轨迹](aiger-verifier/evidence.zip)

在四个留出设计族的 24 个合成实例上，每个实例使用 1 秒墙钟预算和 128 MiB 地址空间上限。候选验证器通过证书检查的实例为 23 个，ABC 为 22 个。实验在 WSL2 上运行。
