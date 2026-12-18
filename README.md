# NodeSift

本地订阅 / 节点体检整合工具：粘贴任意订阅或节点 URI，真实测活后把可用节点整合进本地节点库，一键导出 Clash/mihomo 配置。

**它不做什么**：NodeSift 只管理自己的本地节点库与导出文件，**绝不读写、绝不修改 Clash Verge 的任何配置或 profile 文件**。把导出结果接入 Clash Verge 完全是手动操作（见下文"接入 Clash Verge"）。服务仅绑定 `127.0.0.1`，凭据在本地 SQLite 中以 Windows DPAPI 加密存储。

## 快速开始

```bash
# 安装（含开发/测试依赖）
pip install -e ".[dev]"

# 启动本地服务（仅绑 127.0.0.1，默认端口 9938）
python -m nodesift

# 浏览器打开
# http://127.0.0.1:9938
```

仓库自带 `bin/mihomo.exe` 探针核心，无需额外下载即可测活。前端已构建并挂载在 `frontend/dist`（改前端代码后需在 `frontend/` 下 `npm run build` 重新构建）。

## 使用流程

1. **粘贴**：打开 http://127.0.0.1:9938 的"整合"页，粘贴订阅 URL、clash-yaml、singbox JSON、base64 订阅或节点 URI（单行/多行均可），会自动识别格式与节点数；
2. **识别**：服务端解析出完整节点（凭据只在服务端内存流转，接口响应一律脱敏）；
3. **测活**：点击开始测活，服务起自带 mihomo 核心子进程，对每个节点真实发 3 次探测（`http://www.gstatic.com/generate_204`），并内置一个必死对照节点做批次自检——对照节点竟然活了则整批结果作废；
4. **整合入库**：测活完成后选择只收存活节点（stable/flaky），入库时按"server|port|protocol|username|password"指纹去重，写库前先快照备份到 `data/backups/`；
5. **导出**："输出"页选择格式后弹出系统"另存为"对话框，自行选择保存位置（Clash YAML 含 🚀 节点选择 / ♻️ 自动选择 / 地区分组与 MATCH 规则，也支持 base64 节点列表、sing-box JSON）；成功导出的 Clash 文件会记为首页展示的"主文件"；
6. **手动接入 Clash Verge**：在 Clash Verge 中打开 **订阅 → 新建 → 类型选"本地"，导入你刚刚导出的 Clash YAML 文件**，再在订阅页启用该配置即可。全程由你手动完成，NodeSift 不碰 Clash Verge 的任何文件。

## bin/mihomo.exe 探针核心

- 当前版本：**v1.19.33**（windows amd64，来自 [MetaCubeX/mihomo Releases](https://github.com/MetaCubeX/mihomo/releases)）；
- 更新方法：从上述 Releases 下载 `mihomo-windows-amd64` 版本，重命名后替换 `bin/mihomo.exe` 即可；
- 工具始终使用仓库自带这份核心做测活（保证测活行为跨版本一致），与你系统里运行的任何 Clash/mihomo 互不干扰（探针端口固定在 17890-17989 段内自动找空闲位）。

## 体检机制

- **自动体检**：服务启动时若距上次体检超过 **6 小时**（或从未体检），后台线程自动补跑一次全库测活；也可在"体检"页手动触发；
- **判定规则**：每节点 3 次探测，全过为 `stable`，2 次以上成功为 `flaky`，其余记一次失败（`fail_streak + 1`）；成功则清零失败计数并更新平均延迟；
- **移除规则**：**连续 2 次体检失败**（`fail_streak >= 2`）的节点才被移出节点库并记入删除历史，偶发失败只记数不删；手动删除的节点同样可在"历史"页追溯。

## 中英界面切换

前端内置极简 i18n：顶栏右侧语言按钮（**中 / EN**）一键切换中英文，选择记忆在浏览器 `localStorage`，组件库语言包随切随换。默认中文。

## 测试

```bash
# 快速回归（不碰真网络，秒级）
pytest

# 真实网络集成测试（起真 mihomo 子进程、真实探测本机 Clash Verge 现役 profile 的节点）
pytest -m slow
```

`slow` 标记的测试依赖真实网络与本机 Clash Verge profile 文件（`%APPDATA%\io.github.clash-verge-rev.clash-verge-rev\profiles\L5y15IHNAGlA.yaml`），允许网络抖动导致部分节点 dead——断言只验证批次自检、结果完整性与库/导出一致性，不断言"必须有活节点"。端到端测试（`tests/test_e2e.py`）全程使用独立临时数据目录，绝不污染仓库 `data/` 真实库。
