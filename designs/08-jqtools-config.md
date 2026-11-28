# 08 jqtools 配置管理：功能开关驱动的按需配置与注入上传

> 状态：已实施（2026-11-28）。实现见 `core/jqtools.py`，集成在 `core/setup_flow.py`。

## 背景

`jqtools/` 是策略侧自定义库（`jqtool.py` 基础库 + 四套交易桥）。库需要的配置
（飞书应用凭证、接收方、交易桥服务端地址与密钥、账户号）目前**写死在库文件
顶部的常量**里，改配置要手改库代码，且 `jqcli` 完全不参与。

目标：这些配置由 `jqcli` 统一管理；`jqcli setup` 收集配置后，把**注入了配置
的库**上传到聚宽研究环境，策略端 `from jqtool import *` 开箱即用。

## 核心原则

**配置不是全都要填。不同配置对应不同功能：先问是否开启某功能，开启后才收集
该功能的配置。** 未开启的功能不追问、不写空值、不上传其配置。

## 功能清单

| 功能 ID | 名称 | 默认 | 依赖 | 配置项（开启后才追问） |
|---|---|---|---|---|
| `log_sync` | 日志同步 | 开 | — | 无（基础能力，不含配置） |
| `feishu` | 飞书告警 | 关 | — | `feishu_app_id`、`feishu_app_secret`、`feishu_receive_id`、`feishu_receive_id_type` |
| `trade_bridge` | 交易桥 | 关 | `log_sync` | 先选 `vendor`（qmt/mini/ths/zx），再填该桥的地址、密钥、账户 |

交易桥按 vendor 拆分配置项：

| vendor | 库文件 | 配置项 |
|---|---|---|
| `qmt` | `jqtrade_qmt.py` | `qmt_server`、`qmt_api_key`、`qmt_account` |
| `mini` | `jqtrade_mini.py` | `qmt_server`、`qmt_api_key` |
| `ths` | `jqtrade_ths.py` | `ths_server`、`ths_token` |
| `zx` | `jqtrade_zx.py` | `zx_server`、`zx_token` |

## 配置存储

写入 `~/.jqcli/config.ini` 的 `[jqtools]` section（沿用现有 600 权限），平铺键：

```ini
[jqtools]
log_sync = true
feishu = true
feishu_app_id = cli_xxx
feishu_app_secret = xxx
feishu_receive_id = oc_xxx
feishu_receive_id_type = chat_id
trade_bridge = true
trade_bridge_vendor = qmt
qmt_server = http://127.0.0.1:60010
qmt_api_key = xxx
qmt_account = 8800000001
```

约束：

- 开关缺省即默认值；`true/false/1/0/yes/no` 均可读。
- 密码/密钥类不写日志、不进 `--json` 输出（输出脱敏）。
- 功能开启但配置项为空 = 「未配置完成」，只告警，不阻断其他功能。

## 注入机制

**本地源文件保持占位符，不原地改。** 上传前在临时目录生成注入副本：

1. 读源文件文本；
2. 对每个目标常量，用行首锚定正则 `^KEY\s*=\s*.*$`（`re.M`）替换**第一处**
   （常量定义都在模块顶层，行首无缩进）；
3. 值格式化：字符串用 JSON 双引号转义、布尔写 `True/False`、整数原样；
4. 副本文件名固定为 `jqtool.py` / `jqtrade.py`，上传后删除整个临时目录。

注入范围只包含**已开启功能**的配置，未开启的功能常量保持占位符。

## 上传规则

- 上传到研究环境根目录（Jupyter contents 根），文件名 `jqtool.py` / `jqtrade.py`；
- 交易桥四选一：按 `vendor` 选源文件、改名 `jqtrade.py` 上传；
- 覆盖语义：PUT 已存在文件即覆盖（Jupyter contents API 原生行为）；
- 只传库文件，不传 `tests/`、`examples/`、`__pycache__`。

## 分发形态

`jqtools/` 随 jqcli 包一起安装（`pyproject.toml` 的 `packages.find.include`
含 `jqtools*`），原因：`setup` 的上传阶段需要本地库源码，源码目录只存在于
Git 克隆里，纯 wheel 安装的用户会拿不到库、上传阶段永远 skip。

- 库目录定位顺序：`JQCLI_JQTOOLS_DIR` 环境变量 → `core/` 所在目录的上一级
  （Git 克隆时是仓库根，wheel 安装时是 `site-packages`）→ 当前工作目录。
- `jqtools/tests` 与 `jqtools/examples` 通过 `exclude-package-data` 排除，
  不随 wheel 分发（它们服务策略侧开发，不是运行时依赖）。

## setup 集成

阶段插入（不新增顶层阶段，挂到现有流程）：

```
环境 → 配置 → 账号 → [jqtools 配置收集] → 登录 → [jqtools 上传] → 自检 → 汇总
```

- **收集**（登录前，无需联网）：交互时逐功能问开关，开启的追问配置；非交互时
  用参数或已有配置，缺配置只告警。
- **上传**（登录后）：任一功能开启（`log_sync` 默认开启）就传基础库
  `jqtool.py`，交易桥开启再传 `jqtrade.py`（选中的桥改名）；`--no-jqtools-upload`
  或 `--check` 跳过；库文件缺失时 step 标 skipped 并提示，不判失败。
- **--check**：只读——报告各功能开关、配置完整性、本地库文件是否存在，不写
  配置、不上传。
- **幂等**：重复 setup 沿用已有配置，参数可覆盖；只改开关不重填配置时保留原值。

## 非交互参数

```bash
jqcli setup --yes -u <手机号> --password-stdin \
  --jqtools-feishu --jqtools-feishu-app-id cli_xxx --jqtools-feishu-app-secret xxx \
  --jqtools-feishu-receive-id oc_xxx \
  --jqtools-trade-bridge qmt --jqtools-qmt-server http://127.0.0.1:60010 \
  --jqtools-qmt-api-key xxx --jqtools-qmt-account 8800000001
```

通用覆盖：`--jqtools-set KEY=VALUE`（可重复），`--no-jqtools` 跳过本模块，
`--no-jqtools-upload` 只收集配置不上传。

## 幂等与段顺序

`[jqtools]` 段在每次写入时先删再建，固定落在文件末尾；账号段写入时会被
重新追加。两者顺序稳定，重复执行 setup 得到逐字节相同的 `config.ini`。

## 错误处理与边界

- 库目录不存在（用户没把 `jqtools/` 放进项目）：收集可继续，上传 skip + 提示。
- 上传失败：该步骤 `failed`，但账号/登录结果照常保留；`report.code` 不变
  （jqtools 是可选的旁路能力，不阻断主流程）。
- 配置里出现未知键：忽略并保留，不报错。
