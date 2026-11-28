"""setup_flow - ``jqcli setup`` 的编排逻辑。

分两个使用者：

- 人类：逐步提问，缺什么补什么
- Agent / CI：全参数一次性配齐，**任何情况下都不调用 input()**

所以「是否交互」是进来就定死的入参，编排过程中不再二次判断。提问函数
也通过参数注入，测试可以塞一个假的进去，不必依赖 monkeypatch global。

六阶段：环境 → 配置 → 账号 → 登录 → 自检 → 汇总。每个阶段先检测后动作，
已经就绪的状态不动（幂等），这样重复执行不会反复覆盖用户配置。

错误统一用 :class:`SetupReport` 的 ``code`` 字段表达，不抛异常——跟仓库
「所有 API 返回 ApiResult」的约定一致。
"""

from __future__ import annotations

import getpass
from dataclasses import dataclass, field

from core import config as config_mod
from core import doctor
from core import jqtools

# ===== code 取值（与文档、--json 消费方约定）=====

CODE_OK = "OK"
CODE_NEED_CREDENTIALS = "NEED_CREDENTIALS"
CODE_NEED_CAPTCHA = "NEED_CAPTCHA"
CODE_AUTH_FAILED = "AUTH_FAILED"
CODE_MISSING_DEPENDENCY = "MISSING_DEPENDENCY"
CODE_CONFIG_INVALID = "CONFIG_INVALID"
CODE_NETWORK_ERROR = "NETWORK_ERROR"
CODE_TIMEOUT = "TIMEOUT"


@dataclass
class SetupOptions:
    """一次 setup 的全部入参，由 CLI 层填。"""

    interactive: bool = False
    username: str = ""
    password: str = ""
    account_name: str = ""
    accounts_from_file: list = field(default_factory=list)
    set_default: bool = True
    do_login: bool = True
    check_only: bool = False
    full: bool = False
    force: bool = False
    timeout: float = 10.0

    # --- jqtools 库配置（功能开关驱动，见 designs/08-jqtools-config.md） ---
    jqtools: bool = True
    jqtools_upload: bool = True
    #: {feature_id: bool}，非交互时指定开关；未指定的沿用已存配置/默认
    jqtools_feature_overrides: dict = field(default_factory=dict)
    #: {config_key: str}，非交互时覆盖具体配置项
    jqtools_value_overrides: dict = field(default_factory=dict)
    #: 非交互时指定交易桥；空串表示沿用已存 vendor
    jqtools_vendor: str = ""


@dataclass
class SetupReport:
    """setup 的最终结果，直接决定退出码与 --json 输出。"""

    ready: bool = False
    code: str = CODE_OK
    interactive: bool = False
    account: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    next: str = ""

    def to_dict(self) -> dict:
        return {
            "ready": self.ready,
            "code": self.code,
            "interactive": self.interactive,
            "account": self.account,
            "steps": self.steps,
            "checks": self.checks,
            "warnings": self.warnings,
            "next": self.next,
        }


def _step(step_id: str, status: str, detail: str = "") -> dict:
    return {"id": step_id, "status": status, "detail": detail}


def _check_dict(result: doctor.CheckResult) -> dict:
    data = {"id": result.id, "status": result.status, "detail": result.detail}
    if result.value:
        data["value"] = result.value
    return data


def _ask(prompt_fn, message: str) -> str:
    """调用提问函数；EOF / Ctrl-C 归一成空串，由调用方当作「没给」。"""
    try:
        return (prompt_fn(message) or "").strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _login_code(message: str) -> str:
    """把登录失败信息归类成 code，供 Agent 分支处理。"""
    text = message or ""
    lowered = text.lower()
    if "验证码" in text or "captcha" in lowered:
        return CODE_NEED_CAPTCHA
    if "密码" in text or "用户名" in text or "账号" in text or "密码错误" in text:
        return CODE_AUTH_FAILED
    if "超时" in text or "timeout" in lowered or "timed out" in lowered:
        return CODE_TIMEOUT
    return CODE_NETWORK_ERROR


def _next_action(code: str) -> str:
    """给 Agent 的下一步命令建议。"""
    mapping = {
        CODE_OK: "jqcli query",
        CODE_NEED_CREDENTIALS: "jqcli setup --yes -u <手机号> --password-stdin",
        CODE_NEED_CAPTCHA: "playwright install chromium",
        CODE_AUTH_FAILED: "jqcli auth login",
        CODE_MISSING_DEPENDENCY: "pip install -e .",
        CODE_CONFIG_INVALID: "jqcli setup --force",
        CODE_NETWORK_ERROR: "jqcli setup --check",
        CODE_TIMEOUT: "jqcli setup --check",
    }
    return mapping.get(code, "jqcli setup --check")


def _account_dict(accounts: list[dict], active_index: int) -> dict:
    current = config_mod.find_account(accounts, index=active_index)
    if current is None:
        return {}
    return {
        "name": current.get("name", ""),
        "username": config_mod.mask_username(current.get("username", "")),
        "is_default": current.get("index") == active_index,
    }


# ===== 各阶段 =====

def _stage_env(report: SetupReport) -> bool:
    """阶段 1：环境。缺 Python/依赖就停，缺 Chromium 只记 warning。"""
    ctx = doctor.CheckContext()
    results = doctor.run_checks(
        ctx,
        only=frozenset({
            doctor.check_python,
            doctor.check_dependencies,
            doctor.check_chromium,
            doctor.check_user_dir,
        }),
    )
    failed = [r for r in results if r.status == doctor.STATUS_FAILED]
    details = "；".join(f"{r.id}: {r.detail}" for r in results)

    for result in results:
        if result.id == "env_chromium" and result.status != doctor.STATUS_OK:
            report.warnings.append(result.detail)

    if failed:
        report.steps.append(_step("env", "failed", failed[0].detail))
        report.code = failed[0].code or CODE_MISSING_DEPENDENCY
        report.ready = False
        return False

    report.steps.append(_step("env", "ok", details))
    return True


def _stage_config(report: SetupReport, opts: SetupOptions) -> tuple[object, list[dict], int]:
    """阶段 2：配置文件存在且可解析，返回 (config, accounts, active_index)。"""
    if opts.check_only:
        # 只读体检不写文件：不存在就如实报，由 check_config_file 判定失败
        path = config_mod.config_path()
        report.steps.append(_step("config", "skipped", f"只读检查模式，不写入: {path}"))
        cfg, accounts, active_index = config_mod.read_accounts_config()
        return cfg, accounts, active_index

    path = config_mod.config_path()
    cfg, accounts, active_index = config_mod.read_accounts_config()

    # 还没有任何账号、也没人打算给账号时，不要凭空生成一个空配置：
    # 失败了就该让用户看到干净的失败，而不是留下一份半成品。
    if not accounts and not _has_input_source(opts):
        report.steps.append(_step("config", "skipped", f"未生成 {path}（还没有账号可写入）"))
        return cfg, accounts, active_index

    path, created = config_mod.ensure_config_file()
    if created:
        report.steps.append(_step("config", "created", f"已生成 {path}"))
    else:
        report.steps.append(_step("config", "ok", path))

    cfg, accounts, active_index = config_mod.read_accounts_config()
    if config_mod.has_legacy_accounts(cfg):
        report.warnings.append("配置里存在旧格式账号，已按兼容方式读取；下次写入会迁移为新格式")

    return cfg, accounts, active_index


def _has_input_source(opts: SetupOptions) -> bool:
    """本次运行是否可能产出账号（参数、账号文件，或允许交互提问）。"""
    return bool(opts.username or opts.accounts_from_file or opts.interactive)


def _collect_inputs(
    report: SetupReport,
    opts: SetupOptions,
    prompt,
    prompt_password,
) -> list[dict] | None:
    """确定要写入的账号来源。

    Returns:
        账号列表；None 表示「沿用现有账号」。
    """
    if opts.accounts_from_file:
        return list(opts.accounts_from_file)

    if opts.username:
        password = opts.password
        if not password and opts.interactive:
            password = _ask(prompt_password, "密码: ")
        return [{
            "name": opts.account_name,
            "username": opts.username,
            "password": password,
        }]

    return None


def _stage_accounts(
    report: SetupReport,
    opts: SetupOptions,
    cfg,
    accounts: list[dict],
    active_index: int,
    prompt,
    prompt_password,
) -> tuple[list[dict], int, bool]:
    """阶段 3：把账号写进配置。

    Returns:
        ``(accounts, active_index, ok)``
    """
    if opts.check_only:
        report.steps.append(_step("account", "skipped", "只读检查模式，不修改配置"))
        return accounts, active_index, True

    inputs = _collect_inputs(report, opts, prompt, prompt_password)

    if inputs is None:
        if accounts:
            report.steps.append(_step(
                "account", "skipped",
                f"沿用已有 {len(accounts)} 个账号",
            ))
            return accounts, active_index, True
        if not opts.interactive:
            report.steps.append(_step("account", "failed", "未提供账号，且当前没有已配置账号"))
            report.code = CODE_NEED_CREDENTIALS
            return accounts, active_index, False

        # 交互补齐
        username = _ask(prompt, "聚宽手机号: ")
        password = _ask(prompt_password, "密码: ")
        name = _ask(prompt, "账号名称（回车用默认）: ") or "主要账号"
        if not username or not password:
            report.steps.append(_step("account", "failed", "手机号或密码为空"))
            report.code = CODE_NEED_CREDENTIALS
            return accounts, active_index, False
        inputs = [{"name": name, "username": username, "password": password}]

    missing = [item for item in inputs if not item.get("username") or not item.get("password")]
    if missing:
        report.steps.append(_step("account", "failed", "账号缺少手机号或密码"))
        report.code = CODE_NEED_CREDENTIALS
        return accounts, active_index, False

    new_accounts = accounts
    last_index = None
    statuses = []
    for item in inputs:
        new_accounts, index, status, message = config_mod.upsert_account(
            new_accounts,
            name=item.get("name", ""),
            username=item["username"],
            password=item["password"],
            force=opts.force,
        )
        if status == "conflict":
            report.steps.append(_step("account", "failed", message))
            report.code = CODE_CONFIG_INVALID
            return accounts, active_index, False
        last_index = index
        statuses.append(status)

    if opts.set_default and last_index is not None:
        active_index = last_index

    config_mod.write_accounts_config(cfg, new_accounts, active_index)

    summary = "，".join(
        f"{item.get('name') or item['username']}: {status}"
        for item, status in zip(inputs, statuses)
    )
    status = "created" if "created" in statuses else "ok"
    report.steps.append(_step("account", status, summary))
    return new_accounts, active_index, True


def _stage_jqtools(
    report: SetupReport,
    opts: SetupOptions,
    prompt,
    prompt_password,
) -> None:
    """阶段 3.5：按功能开关收集 jqtools 库配置（不联网）。

    原则：先问是否开启某功能，只有开启的功能才追问它对应的配置。
    ``--check`` 只读体检，不写配置；非交互时用参数覆盖已有配置。
    """
    if not opts.jqtools:
        report.steps.append(_step("jqtools", "skipped", "已指定 --no-jqtools"))
        return

    values = jqtools.read_values()

    if opts.check_only:
        status = jqtools.describe_status(values)
        enabled = [f["label"] for f in status["features"] if f["enabled"]]
        report.steps.append(_step(
            "jqtools", "ok",
            f"已开启: {'、'.join(enabled) if enabled else '无'}"
            f"；库目录{'存在' if status['library_dir_exists'] else '缺失'}",
        ))
        for feature in status["features"]:
            if feature["missing"]:
                report.warnings.append(
                    f"jqtools「{feature['label']}」配置不完整: "
                    f"缺 {', '.join(feature['missing'])}"
                )
        if status["vendor"] and status["vendor"]["missing"]:
            report.warnings.append(
                f"jqtools 交易桥「{status['vendor']['label']}」配置不完整: "
                f"缺 {', '.join(status['vendor']['missing'])}"
            )
        if not status["library_dir_exists"]:
            report.warnings.append(f"jqtools 库目录不存在: {status['library_dir']}")
        return

    if opts.interactive:
        values = _interact_jqtools(values, prompt, prompt_password)
    else:
        for feature_id, enabled in opts.jqtools_feature_overrides.items():
            values[feature_id] = "true" if enabled else "false"
        if opts.jqtools_vendor:
            values["trade_bridge_vendor"] = opts.jqtools_vendor
        values = jqtools.merge_values(values, opts.jqtools_value_overrides)

    jqtools.save_values(values)

    enabled_labels = [
        feature.label for feature in jqtools.FEATURES
        if jqtools.feature_enabled(feature.id, values)
    ]
    report.steps.append(_step(
        "jqtools", "ok",
        f"已保存；开启: {'、'.join(enabled_labels) if enabled_labels else '无'}",
    ))

    for feature in jqtools.FEATURES:
        missing = jqtools.missing_items(feature.id, values)
        if missing:
            report.warnings.append(
                f"jqtools「{feature.label}」配置不完整: 缺 {', '.join(i.key for i in missing)}"
            )


def _interact_jqtools(values: dict, prompt, prompt_password) -> dict:
    """逐功能询问开关，开启的功能再追问配置。"""
    for feature in jqtools.FEATURES:
        current = jqtools.feature_enabled(feature.id, values)
        hint = "Y/n" if current else "y/N"
        answer = _ask(prompt, f"是否启用「{feature.label}」功能？[{hint}]: ")
        enabled = jqtools.parse_bool(answer) if answer else current
        values[feature.id] = "true" if enabled else "false"
        if not enabled:
            continue

        if feature.id == "trade_bridge":
            vendor = _ask_vendor(values, prompt)
            if vendor is None:
                values["trade_bridge"] = "false"
                continue
            values["trade_bridge_vendor"] = vendor.id
            items = vendor.items
        else:
            items = feature.items

        for item in items:
            current_value = values.get(item.key, "") or item.default
            text = f"  {item.label}"
            if current_value:
                text += f"（当前 {jqtools.mask_value(item.key, current_value)}，回车保留）"
            text += ": "
            ask = prompt_password if item.secret else prompt
            answer = _ask(ask, text)
            if answer:
                values[item.key] = answer
            elif current_value:
                values[item.key] = current_value
    return values


def _ask_vendor(values: dict, prompt):
    """问交易桥类型；回车沿用当前，答案不识别时返回 None。"""
    current = jqtools.find_vendor(values.get("trade_bridge_vendor", ""))
    options = " / ".join(vendor.id for vendor in jqtools.VENDORS)
    text = f"  选择交易桥 [{options}]"
    if current is not None:
        text += f"（当前 {current.id}，回车保留）"
    text += ": "
    answer = _ask(prompt, text)
    if not answer:
        return current
    return jqtools.find_vendor(answer)


def _stage_jqtools_upload(report: SetupReport, opts: SetupOptions, client) -> None:
    """阶段 4.5：把注入了配置的库上传到聚宽研究环境（需已登录）。"""
    if not opts.jqtools:
        report.steps.append(_step("jqtools_upload", "skipped", "已指定 --no-jqtools"))
        return
    if not opts.jqtools_upload:
        report.steps.append(_step("jqtools_upload", "skipped", "已指定 --no-jqtools-upload"))
        return
    if opts.check_only:
        report.steps.append(_step("jqtools_upload", "skipped", "只读检查模式，不上传"))
        return
    if client is None:
        report.steps.append(_step("jqtools_upload", "skipped", "未登录，跳过上传"))
        return

    result = jqtools.upload_libraries(client)
    uploaded = result["uploaded"]
    failed = result["failed"]
    skipped = result["skipped"]

    if failed:
        report.steps.append(_step(
            "jqtools_upload", "failed",
            "；".join(f"{name}: {message}" for name, message in failed),
        ))
        report.warnings.append("jqtools 库上传失败，不影响账号与登录结果")
    elif uploaded:
        report.steps.append(_step(
            "jqtools_upload", "ok", f"已上传: {'、'.join(uploaded)}",
        ))
    else:
        detail = "；".join(f"{name}: {message}" for name, message in skipped)
        report.steps.append(_step("jqtools_upload", "skipped", detail or "没有需要上传的库"))


def _stage_login(report: SetupReport, opts: SetupOptions, client_factory) -> object | None:
    """阶段 4：登录，返回可用 client（失败返回 None）。"""
    if opts.check_only:
        report.steps.append(_step("login", "skipped", "只读检查模式，复用当前登录态"))
        return None
    if not opts.do_login:
        report.steps.append(_step("login", "skipped", "已指定 --no-login"))
        return None

    try:
        client = client_factory() if client_factory else None
    except Exception as exc:  # noqa: BLE001 - 构造客户端失败不该炸掉 setup
        report.steps.append(_step("login", "failed", f"创建客户端失败: {exc}"))
        report.code = CODE_NETWORK_ERROR
        return None

    if client is None:
        report.steps.append(_step("login", "skipped", "未提供客户端工厂"))
        return None

    result = client.login()
    if result.success:
        report.steps.append(_step("login", "ok", "登录成功"))
        return client

    message = result.error or "登录失败"
    report.steps.append(_step("login", "failed", message))
    report.code = _login_code(message)
    return None


def _stage_checks(report: SetupReport, opts: SetupOptions, client, accounts, active_index) -> None:
    """阶段 5：自检。"""
    if client is None:
        report.steps.append(_step("check", "skipped", "未登录，跳过联网自检"))
        return

    ctx = doctor.CheckContext(
        client=client,
        accounts=accounts,
        active_index=active_index,
        timeout=opts.timeout,
    )
    only = set(doctor.NETWORK_CHECKS) | set(doctor.FULL_CHECKS)
    results = doctor.run_checks(ctx, full=opts.full, only=only)

    report.checks = [_check_dict(r) for r in results]
    for warning in doctor.warnings_of(results):
        report.warnings.append(warning)

    failures = doctor.required_failures(results)
    if failures:
        report.steps.append(_step("check", "failed", failures[0].detail))
        if report.code == CODE_OK:
            report.code = failures[0].code or CODE_NETWORK_ERROR
        return

    required = [r for r in results if r.required]
    report.steps.append(_step("check", "ok", f"必备项 {len(required)}/{len(required)} 通过"))


# ===== 入口 =====

def run_setup(
    opts: SetupOptions,
    client_factory=None,
    *,
    prompt=None,
    prompt_password=None,
) -> SetupReport:
    """执行完整 setup 流程，返回报告（不抛异常）。"""
    report = SetupReport(interactive=opts.interactive)
    prompt = prompt or input
    prompt_password = prompt_password or getpass.getpass

    if not _stage_env(report):
        report.next = _next_action(report.code)
        return report

    cfg, accounts, active_index = _stage_config(report, opts)

    accounts, active_index, ok = _stage_accounts(
        report, opts, cfg, accounts, active_index, prompt, prompt_password,
    )
    if not ok:
        report.account = _account_dict(accounts, active_index)
        report.next = _next_action(report.code)
        return report

    _stage_jqtools(report, opts, prompt, prompt_password)

    client = _stage_login(report, opts, client_factory)

    _stage_jqtools_upload(report, opts, client)

    if opts.check_only:
        # 只读体检：配置/账号/网络项全跑，登录态复用现有 cookie
        if client is None and client_factory is not None:
            try:
                client = client_factory()
            except Exception:  # noqa: BLE001
                client = None
        ctx = doctor.CheckContext(
            client=client, accounts=accounts, active_index=active_index, timeout=opts.timeout,
        )
        results = doctor.run_checks(ctx, full=opts.full)
        report.checks = [_check_dict(r) for r in results]
        report.warnings.extend(doctor.warnings_of(results))
        failures = doctor.required_failures(results)
        if failures:
            report.steps.append(_step("check", "failed", failures[0].detail))
            report.code = failures[0].code or CODE_NETWORK_ERROR
        else:
            report.steps.append(_step("check", "ok", "全部必备项通过"))
    else:
        _stage_checks(report, opts, client, accounts, active_index)

    report.account = _account_dict(accounts, active_index)
    report.ready = report.code == CODE_OK
    report.next = _next_action(report.code)
    return report


def parse_accounts_payload(payload) -> tuple[list[dict], str]:
    """解析 ``--accounts-file`` 的 JSON 结构。

    Returns:
        ``(accounts, default_name)``
    """
    if isinstance(payload, dict):
        raw = payload.get("accounts") or []
        default = payload.get("default") or ""
    elif isinstance(payload, list):
        raw, default = payload, ""
    else:
        return [], ""

    accounts = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        accounts.append({
            "name": str(item.get("name", "") or ""),
            "username": str(item.get("username", "") or ""),
            "password": str(item.get("password", "") or ""),
        })
    return accounts, str(default)
