# 11 · 浏览器代码作为可执行规格

> 一句话：**业务跑 HTTP，浏览器代码不再参与运行业务，而是作为「真实人类操作的可执行记录」长期保留，用来校验 HTTP 实现没有偏离真实行为。**

## 1. 问题：两种实现会漂移

项目里每个操作都有两条路径：

| 路径 | 谁在用 | 现状 |
|------|--------|------|
| HTTP（`api/transport/http_transport.py`） | 默认路径，90% 的调用 | 主线 |
| 浏览器（`api/transport/browser_transport.py` + `modules/*`） | 仅 `FALLBACK_WHITELIST` 兜底 | 基本不再触发 |

HTTP 实现是对浏览器行为的**逆向复刻**。复刻质量取决于两件事：

1. 逆向时有没有对照——打开哪个地址、点了哪些按钮、点完之后前端发了什么请求。
2. 对照物有没有时效——页面改版后，浏览器代码若没同步，它记录的就是**过期的行为**。

第 2 条是真实风险：`modules/score/reader.py` 里大量 `.floor-credit-card`、`.jq-c-list_community__item` 选择器，页面一改版就静默失效，不报错、不告警，只是"照着它写的 HTTP 实现"跟着一起错。

**2026-11-28 的实例**：阅读积分第一版 HTTP 实现只 `GET` 了社区列表页就以为读完了，因为实现者（我）没有对着浏览器完整跑一遍；实际必须打开文章**详情页**并上报 `POST /community/post/postView`，任务状态才会变。浏览器代码里 `see_article()` 本来就写着"点进文章"，只是没人去对照。

## 2. 定位：规格 ≠ 实现

| | 浏览器代码 | HTTP 代码 |
|---|---|---|
| 角色 | **规格**（人类怎么操作） | **实现**（程序怎么请求） |
| 权威性 | 行为的定义 | 行为的复刻 |
| 何时更新 | 平台页面变化时 | 规格变化时 |
| 失败后果 | 规格过期 → 实现跟着错 | 实现错误 → 功能不可用 |

由此得到两条硬规则：

1. **浏览器实现一行不删**。它是唯一能回答"真实用户到底点了什么"的东西。
2. **浏览器实现必须可执行**。不能跑、跑起来报错的规格不是规格，是文档；而文档会被当真理误用。

## 3. 方案：录制基线 + 双跑对照

### 3.1 操作规格（Operation Spec）

每个有 HTTP 实现的 op，登记一份规格，描述"用浏览器做这件事的真实动作"：

```python
ProbeSpec(
    op="run_score_task",
    title="每日签到 + 阅读积分",
    entry_url="https://www.joinquant.com/view/user/floor?type=creditsdesc",
    steps=[                      # 人类动作，给人读，也给 CLI 打印
        "打开积分页 /view/user/floor?type=creditsdesc",
        "点「签到」卡片按钮 → 拖滑块完成拼图 → 点「立即领取」",
        "点「浏览社区文章」的「去看看」→ 打开一篇详情页 → 滚动停留",
        "回积分页点「立即领取」",
    ],
    signals=[                    # 关键请求：判断"有没有按规格做"
        "POST /common/verifyCode/validate",
        "POST /credits/task/receiveCredits",
        "POST /community/post/postView",
    ],
)
```

- `steps` 是**人类语言的动作记录**，不参与判定，只用于展示与人工复核。
- `signals` 是**关键请求路径**，参与判定：HTTP 实现必须发出其中的每一条（或有等价替代）。
- 规格只登记"有 HTTP 实现且行为已确认"的 op，未确认的不登，避免制造假规格。

### 3.2 录制基线（probe record）

用真实浏览器跑一次该操作，抓取它发出的全部 XHR/fetch，归一化后落盘为基线：

```
probe/baselines/<op>.json
```

归一化规则（避免噪声）：

- 只保留 `joinquant.com` 域名的 `xhr`/`fetch`。
- 路径去掉 `token`/`ajax` 等易变 query，保留其余。
- 请求体只保留 **key 集合**与少数稳定字段值，不存 cookie/token 明文。
- 记录顺序，但不把顺序当作硬性要求（前端可能并发）。

**副作用警告**：录制会真实执行操作（真签到、真下单）。因此 `record` 必须显式执行，并在命令里提示；只读 op 天然安全。

### 3.3 双跑对照（probe compare）

同一操作，浏览器跑一遍、HTTP 跑一遍，把两边请求序列摆在一起：

```
jqcli probe compare run_score_task
```

输出四类差异：

| 差异 | 含义 | 严重度 |
|------|------|--------|
| `missing` | 浏览器发了、HTTP 没发 | **高**（功能大概率不完整） |
| `extra` | HTTP 发了、浏览器没发 | 中（可能是多余暴露，也可能无害） |
| `field` | 同一路径，关键字段集合不一致 | **高**（如 `appKey` 写成 `token` 那种） |
| `order` | 关键请求顺序颠倒 | 低（并发场景可能正常） |

退出码：有 `missing` 或 `field` 即为 1，其余为 0。这样能直接进 CI 或 git hook。

### 3.4 没有基线时怎么办

`probe compare` 在无基线时会先 `record` 再 `compare`（一次执行、两份数据），或者直接 `--from-baseline` 只用旧基线 + HTTP。默认要求显式 `record`，避免误触副作用。

## 4. 命令

| 命令 | 作用 |
|------|------|
| `jqcli probe list` | 列出已登记的规格（op、动作摘要、是否有基线） |
| `jqcli probe record <op>` | 浏览器真实执行一次，写基线 |
| `jqcli probe compare <op>` | 双跑对照，输出差异报告 |
| `jqcli probe show <op>` | 打印规格：打开哪、点哪些、期望哪些请求 |

`--json` 输出结构化结果，供脚本消费。

## 5. 数据结构

```python
@dataclass(frozen=True)
class TraceStep:
    method: str        # GET / POST
    path: str          # 已归一化，不含 token/ajax
    fields: tuple[str, ...]   # 请求体字段名，排序去重
    status: int = 0    # 浏览器侧有，HTTP 侧填自身状态

@dataclass
class ProbeResult:
    op: str
    baseline: list[TraceStep]
    actual: list[TraceStep]
    missing: list[str]
    extra: list[str]
    field_mismatch: list[str]
    order_hint: list[str]
```

基线文件格式（JSON，人可读、可手改）：

```json
{
  "op": "run_score_task",
  "recorded_at": "2026-11-28T22:50:00+08:00",
  "entry_url": "...",
  "steps": [{"method": "POST", "path": "/credits/task/receiveCredits", "fields": ["appKey","appSecret","ruleKey","valideCode"], "status": 200}]
}
```

## 6. 边界与约束

- **不替代人工判断**。对照只回答"发没发、字段对不对"，不回答"业务上是否等价"。差异报告需要人看一眼再决定改哪边。
- **不能批量跑**。每个 op 都可能触发风控、限频、真实副作用；一次跑一个，跑完记录时间。
- **浏览器侧抓取复用 `api/transport/browser_transport.py` 的 `_Recorder`**（已存在：域名过滤、xhr/fetch 过滤、敏感头脱敏、500 条环形缓冲）。
- **HTTP 侧抓取在 `transport/client.py::_send` 挂一个可选 tap**，不改变任何现有请求行为；未开启时零成本。
- **规格会过期**。平台改版后先 `record` 一次刷新基线，再改 HTTP 实现——顺序反了就会拿错误的标准验收自己。

## 7. 落地清单

| 模块 | 文件 | 职责 |
|------|------|------|
| 规格与基线 | `core/probe.py` | `ProbeSpec` 注册表、`TraceStep`、归一化、基线读写、`compare()` |
| HTTP 抓取 | `transport/client.py` | `_send` 末尾调用可选 `self._tap(method, path, kwargs)` |
| 浏览器抓取 | `api/transport/browser_transport.py` | `_Recorder` 增加 `steps()` 返回内存事件序列 |
| 命令 | `cli/commands/probe.py` | `list/show/record/compare` |
| 测试 | `tests/test_probe.py` | 归一化、比对四类差异、基线读写、CLI 退出码 |

不做的事：不把浏览器实现改造成第二套业务路径；不自动定时跑全部 op；不把基线当断言锁死（平台会变）。
