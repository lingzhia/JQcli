# 10 · jqcli tools：自定义库的检查、补充与上传

## 背景

jqtools 的自定义库（`jqtool.py` + 四个交易桥之一）需要「注入配置后上传」到聚宽研究环境。
这套逻辑原先只挂在 `jqcli setup` 里：改完飞书密钥或换了交易桥，想重新上传就必须重跑整个
初始化流程；`jqcli research upload` 只是直传一个本地文件，不认 jqtools 目录、不注入配置。

`jqcli tools` 把这件事独立出来，覆盖自定义库的完整生命周期：

```
jqcli tools               # 等价 tools check
jqcli tools check         # 体检：功能开关、配置是否齐全、库文件是否就位、将要上传哪些文件
jqcli tools show          # 预览：每个目标文件会被注入哪些常量（默认明文，--mask 隐藏）
jqcli tools config        # 补充配置：按功能开关逐项询问，或 --set KEY=VALUE 直接写
jqcli tools upload        # 注入配置并上传到研究环境（需要登录），--dry-run 只打印计划
```

## 各子命令

### check（只读，不需要登录）

复用 `core.jqtools.describe_status()`：库目录位置与存在性、三个功能开关状态、开启功能的
缺失配置项、当前交易桥及缺失项、各库文件是否存在。

- 全部就绪 → 退出码 0；有缺口（开启功能缺配置 / 库文件缺失）→ 退出码 1。
- `--json` 输出同一份结构，方便脚本判断。
- 有缺口时提示下一步：`jqcli tools config` 补配置、`JQCLI_JQTOOLS_DIR` 指目录。

### show（只读，不需要登录）

复用 `core.jqtools.plan_uploads()`：列出「本地源文件 → 研究环境文件名」以及将写入的常量。
默认明文（与 `config` 一致），`--mask` 时按敏感键打码。没有开启功能时明确说「当前不会上传」。

### config（写配置，不需要登录）

- 无参数且 stdin 是终端：调 `core.jqtools.interact()` 逐功能询问（先问是否开启，开启才问
  配置项），退出时 `save_values()` 一次落盘。
- `--set KEY=VALUE`（可重复）：非交互写入，键可写 `feishu_app_id` 或 `jqtools.feishu_app_id`，
  校验与 `jqcli config set` 同一套。
- 两者都没有且非 TTY：报错退出 1，不做任何写入。

### upload（需要登录）

复用 `core.jqtools.upload_libraries()`：注入常量 → 临时副本 → `client.upload_file` 传到
研究环境根目录（同名覆盖）。走 `@output_handler`，拿到已登录的 client。

- `--dry-run`：只打印 `plan_uploads()` 的结果，不建 client、不联网、不需要登录。
- 失败（任一文件）→ 退出码 1，错误逐条列出；`--json` 输出 `{"uploaded": [...], "failed": [...], "skipped": [...]}`。

## 与既有命令的边界

| 场景 | 用哪个 |
|---|---|
| 首次装好环境、配账号、顺带传库 | `jqcli setup` |
| 只改库相关配置、不想碰账号/登录 | `jqcli tools config` |
| 只重传库（改了密钥或换了交易桥） | `jqcli tools upload` |
| 看现在会不会传、传什么、缺不缺东西 | `jqcli tools check` / `tools show` |
| 改任意配置项（含非 jqtools） | `jqcli config` |
| 传一个任意本地文件 | `jqcli research upload` |

`setup` 内部的库阶段改为复用同一批函数（`interact` / `plan_uploads` / `upload_libraries`），
保证命令行与初始化流程行为一致。

## 退出码

| 命令 | 0 | 1 |
|---|---|---|
| `tools check` | 配置与库文件齐全 | 有缺口 |
| `tools show` | 正常输出 | 库目录不存在 |
| `tools config` | 已写入或用户未改 | 校验失败 / 非 TTY 且未给 `--set` |
| `tools upload` | 全部上传成功（或 dry-run） | 有文件上传失败 |
