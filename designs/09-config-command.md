# 09 config 命令：统一查看与编辑全部配置项

> 状态：已实施（2026-11-28）。实现见 `core/config_spec.py` + `cli/commands/config.py`。

## 问题

配置分散在 `~/.jqcli/config.ini` 的 `[settings]`、`[paths]`、`[transport]`、
`[account_N]`、`[jqtools]` 五类 section 里。用户想改一个项，得知道文件名、
section 名、键名，还要自己处理 600 权限、敏感值、合法性，容易改错或漏改。
`setup` 是「一次性初始化」，不是「日常改配置」的工具。

## 命令集

```bash
jqcli config                     # 等价 config list：列出全部配置项（敏感值明文）
jqcli config list [--json] [--mask]
jqcli config get settings.active_index [--mask]
jqcli config set paths.hk_img_path img/hk.png
jqcli config set jqtools.feishu true
jqcli config set account_0.name 主力
jqcli config unset jqtools.feishu_app_secret
jqcli config edit                # 交互逐项编辑（回车跳过）
jqcli config path                # 配置文件路径 + 是否存在 + 权限
```

- 键寻址统一为 `section.option`，与 ini 结构一一对应；账号就是
  `account_0.username` 这种 section 名，不再单独发明一套。
- `config` 不带子命令 = `list`。

## 键清单从哪来

`core/config_spec.py` 是唯一清单，分三部分拼成：

1. 静态项：`[settings]`、`[paths]`、`[transport]`（`transport.http_cookie`
   标注「预留，当前版本不读取」，避免用户以为改了有用）。
2. `[jqtools]`：开关、交易桥类型、飞书四项、四种桥的连接参数，**从
   `core/jqtools.py` 的 FEATURES/VENDORS 生成**，不重复定义 label/敏感标记。
3. 账号：按现有 `[account_N]` 段动态生成 `name` / `username` / `password`。

新增配置项时只改清单一处，`list`/`get`/`set`/`edit` 自动覆盖到。

## 校验规则

| kind | 规则 |
|------|------|
| `str` | 任意；空字符串等于「未设置」，`list` 显示默认值 |
| `int` | 整数且不小于下限（`active_index>=0`、`max_verification_attempts>=1`） |
| `bool` | `true/false/yes/no/1/0/on/off`，写入前归一成 `true`/`false` |
| `choice` | 必须在可选集内（交易桥类型 `qmt/mini/ths/zx`） |
| 账号字段 | 走 `write_accounts_config` 整表重写；`password` 不进日志 |

`set` 失败时退出码 1，错误只说明哪条规则不满足，不打印原值（可能是密钥）。

## 明文与 --mask

`secret=True` 的项（飞书 secret、各桥 token/api_key、账号 password、
transport.http_cookie）默认**明文显示**；加 `--mask` 才显示 `abcd****`，且该
flag 会在 `list --json` 里如实反映（默认 `"secret_shown": true`，`--mask` 时为 false）。

理由：这是本机命令行工具，配置的用途就是给人看和改；脱敏只在需要贴屏/截图时按需开启。

## 与 setup / auth 的关系

- `setup`：首次初始化，按功能开关问配置，登录上传一条龙。
- `config`：改已有配置，不发网络请求，不需要登录。
- `auth`：账号的增删切换（多账号语义），`config set account_N.*` 是它的
  单字段补充；新建账号仍推荐 `jqcli auth add`（会检查重名与索引）。
