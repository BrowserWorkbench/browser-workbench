# 验证与交付格式

每个案例用独立证据目录，包含所需而非固定数量的文件：binding、请求/响应、原脚本/二进制、输入、浏览器检查点、本地复现、比较结果、命令与简短结论。写明文件在哪台机器、绝对路径及原始证据哈希。不要把 Cookie、密钥和完整用户响应粘进无关摘要。

浏览器与本地检查点使用同一个 schema：

```json
{
  "input": {"body": "a=1", "nonce": "sample-01"},
  "checkpoints": [
    {"name": "preimage", "value": "a=1|sample-01"},
    {"name": "intermediate", "value": [12, 34, 56]},
    {"name": "output", "value": "observed-output"}
  ]
}
```

`compare_checkpoints.py browser.json local.json --output result.json` 首先比较 input，再按数组顺序比较 checkpoint 名称和值。名称非空且唯一。对象 key 顺序忽略，数组和字符串顺序保留；number 与 boolean/string 区分，1 与 1.0 视为同一 JS number。若 key 顺序参与签名，用序列化字符串/字节表示，不能仅传对象。

JSON 无法无损携带 undefined、BigInt、非有限数、-0、typed array 类型或对象别名，采集时明确编码，例如 `{ "type": "bigint", "decimal": "..." }`、`{ "type": "bytes", "hex": "..." }`，两端遵守相同约定。比较器拒绝非标准 NaN/Infinity；它不替你推断这些类型，也不证明采集探针选取完整。

- `match` / 退出 0：提交的输入和检查点相同，范围仅限本样本。
- `diverge` / 退出 1：报告首个不同路径、类型/值/长度或字段存在性。
- `unproven` / 退出 2：文件缺失、格式无效或没有检查点，不能当通过。

轨迹需额外声明采样范围、丢弃计数、未知指令和覆盖分支。首次差异用于选择下一次实验；输出一致但中间状态不同可能是碰撞/截断，不能跳过。只有一次输入通过时不声称通用还原。

交付说明：目标与会话；已证明的生成/消费链；可运行命令和结果；最先分叉或尚缺证据；实测输入域；真实服务验证是否完成；页面/hook/代理剩余改动与会话状态。算法恢复、环境兼容、协议兼容和服务端接受分别陈述。

多样本和重复运行可使用 [batch_cases](targeted-tracing-and-batches.md)，逐次冻结输入/源码并创建新 iv8 工作进程。必须同时检查总体状态、首个差异及未覆盖项，不能只看匹配率。
