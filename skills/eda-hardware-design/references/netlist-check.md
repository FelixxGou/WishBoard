# 原理图网表语义校验

从嘉立创 EDA 专业版的原理图进入「文件 → 导出 → 导出网表」，选择嘉立创 EDA 专业版格式。导出范围应覆盖需求书涉及的整张原理图及其所有图页。每次校验的器件位号必须在该范围内唯一。将导出的 `.enet` 和需求书放在仓库外。参见[原理图导出指南](https://prodocs.lceda.cn/cn/schematic/export-netlist/)和[官方 `.enet` 规范](https://github.com/easyeda/easyeda-netlist-format/blob/main/easyeda-pro-netlist-format.md)。

## 需求书 JSON

```json
{
  "components": ["J1", "U1"],
  "nets": {
    "UART_TX": [{"ref": "U1", "pin": "A3"}, {"ref": "J1", "pin": "2"}]
  },
  "nc": [{"ref": "J1", "pin": "3"}]
}
```

- `components` 列出同一导出范围内预期的全部器件位号。数量由列表计算。
- `nets` 按网络名列出待校验网络的全部器件端点。引脚号用字符串，网络名、位号和引脚号区分大小写。比如 `U1.A3` 和 `J1.2` 在不同页时，仍应列在同一个 `UART_TX` 下。导出网表可核对端点同网，图页归属需查原理图。
- `nc` 列出预期未接网的引脚。只有网表中明确存在且 `net` 为空字符串的引脚才通过。原理图是否放置非连接标记需在原理图或 ERC 中复核。
- 每个端点只能出现一次。没有待查网络或 NC 时分别填 `{}` 或 `[]`。通过仅表示位号清单、所列网络和 NC 与需求书一致。遗漏的网络需补到需求书中才能核对。优先用稳定的命名网络，自动编号的网络名可能随编辑变化。

## 结果

退出码 `0` 表示一致，`1` 表示发现差异。两种情况均在标准输出返回 `ok`、`component_counts` 和 `differences`。退出码 `2` 表示输入错误，文件读取或格式错误以 JSON 写入标准错误。脚本读取官方 `.enet` JSON 格式 `2.0.0`。

| 差异码 | 含义 |
| --- | --- |
| `component_missing` | 缺少预期位号 |
| `component_unexpected` | 多出位号 |
| `pin_unlisted` | 预期端点未出现在网表中 |
| `pin_net_mismatch` | 预期端点接错网或未连接 |
| `nc_connected` | 预期 NC 的引脚接入了网络 |
| `net_unexpected_pin` | 待校验网络出现了需求书未列出的端点 |
