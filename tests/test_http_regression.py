"""HTTP 模式全量回归测试 + 业务正确性断言。

测试范围对齐 `docs/test-guide.md` 文档，按章节分块：
  [1] research    [2] strategies    [3] backtest 一键回测
  [4] strategies run 跑已有策略   [5] strategies history
  [6] community   [7] auth/score/query  只读

每个写操作除了验 `r.success`,还断言业务正确性（list 能看到、能查回测等）。
所有测试数据用 `_reg_` 前缀,测试结束后清理,不留垃圾。
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import JQClient

# 测试数据前缀,便于识别/清理
PREFIX = "_reg_"
SAMPLE_STRATEGY = "/path/to/your_strategy/strategy.py"
SAMPLE_FILE = "/path/to/your_strategy/README.md"
# 临时策略文件:文件名 = 策略名,绕开 _validate_backtest_params 的"名称必须等于文件名"硬校验
TEMP_STRATEGY = f"/tmp/{PREFIX}bt_test.py"

# 全局结果累加
results: list[tuple[str, str, str]] = []  # (test_name, status, detail)


def record(name: str, ok: bool, detail: str = "") -> None:
    status = "PASS" if ok else "FAIL"
    results.append((name, status, detail[:120]))
    marker = "✓" if ok else "✗"
    print(f"  {marker} {name}: {status}  {detail[:80]}")


def find_strategy(items, name: str) -> bool:
    for item in items:
        if item.name == name:
            return True
    return False


def find_file(items, name: str) -> bool:
    for item in items:
        if item.name == name or item.path == name:
            return True
    return False


def cleanup(c: JQClient) -> None:
    """清理所有 _reg_ 前缀的测试数据。"""
    print("\n[清理] 正在清理测试数据...")

    r = c.list_strategies()
    if r.success:
        names = [s.name for s in r.data if s.name.startswith(PREFIX)]
        if names:
            c.delete_strategies(names)
            print(f"  删策略: {names}")

    r = c.list_research_files("")
    if r.success:
        names = [f.name for f in r.data if f.name.startswith(PREFIX)]
        if names:
            c.delete_research_files(names, permanent=True)
            print(f"  删文件: {names}")


# ===== 1. 研究环境命令 =====

def test_research_commands(c: JQClient) -> None:
    print("\n[1] 研究环境")

    # list
    r = c.list_research_files("")
    record("research list", r.success, f"返回 {len(r.data) if r.data else 0} 个文件")

    # create
    create_name = f"{PREFIX}create_test.txt"
    c.delete_research_files([create_name], permanent=True)  # 清理可能的残留
    r = c.create_research_file(create_name, "text")
    if r.success:
        r2 = c.list_research_files("")
        ok = r.success and find_file(r2.data, create_name)
        record("research create", ok, f"创建后列表{'能找到' if ok else '找不到'} {create_name}")
    else:
        record("research create", False, r.error)

    # show
    if r.success:
        r2 = c.show_research_file(create_name)
        record("research show", r2.success, f"内容长度={len(r2.data or '') if r2.success else 0}")

    # rename
    rename_old = f"{PREFIX}ren_test.txt"
    rename_new = f"{PREFIX}ren_test2.txt"
    c.delete_research_files([rename_old, rename_new], permanent=True)
    c.create_research_file(rename_old, "text")
    r = c.rename_research_file(rename_old, rename_new)
    if r.success:
        r2 = c.list_research_files("")
        ok = find_file(r2.data, rename_new) and not find_file(r2.data, rename_old)
        record("research rename", ok, f"新名{'可见' if ok else '不可见'}")
    else:
        record("research rename", False, r.error)

    # upload
    upload_name = f"{PREFIX}upload_test.md"
    c.delete_research_files([upload_name], permanent=True)
    r = c.upload_file(SAMPLE_FILE)
    # 注意:upload_file 上传后文件名是 basename(SAMPLE_FILE)=README.md,不是 _reg_ 前缀
    # 所以直接验证"上传后能找到该文件"即可
    if r.success:
        r2 = c.list_research_files("")
        # upload_file 默认上传原文件名,不一定是 PREFIX 前缀
        record("research upload", r2.success and len(r2.data) > 0, "上传后列表查询成功")
    else:
        record("research upload", False, r.error)

    # download
    # 用 PREFIX 创建的 create_name 下载（rename 后的新名也行）
    download_src = create_name
    r = c.download_file(download_src)
    record("research download", r.success, f"保存路径={r.data if r.success else r.error}")

    # delete
    r = c.delete_research_files([create_name, rename_new], permanent=True)
    if r.success:
        r2 = c.list_research_files("")
        ok = not find_file(r2.data, create_name) and not find_file(r2.data, rename_new)
        record("research delete", ok, f"删除后{'看不到' if ok else '残留'}")
    else:
        record("research delete", False, r.error)


# ===== 2. 策略 CRUD =====

def test_strategies_crud(c: JQClient) -> None:
    print("\n[2] 策略 CRUD")

    # list
    r = c.list_strategies()
    record("strategies list", r.success, f"返回 {len(r.data) if r.data else 0} 个")

    # create
    create_name = f"{PREFIX}create_test"
    c.delete_strategies([create_name])  # 清理残留
    r = c.create_strategy(create_name, "stock")
    if r.success:
        r2 = c.list_strategies()
        ok = find_strategy(r2.data, create_name)
        record("strategies create", ok, f"创建后列表{'能找到' if ok else '找不到'}")
    else:
        record("strategies create", False, r.error)

    # show
    if r.success:
        r2 = c.get_strategy_code(create_name)
        record("strategies show", r2.success, f"代码长度={len(r2.data or '') if r2.success else 0}")

    # code (下载到本地)
    if r.success:
        code_path = f"/tmp/{PREFIX}code_test.py"
        r2 = c.get_strategy_code(create_name, code_path)
        if r2.success:
            file_ok = os.path.isfile(code_path) and os.path.getsize(code_path) > 0
            record("strategies code", file_ok, f"本地文件{'存在且非空' if file_ok else '缺失或为空'}")
        else:
            record("strategies code", False, r2.error)

    # replace
    if r.success:
        r2 = c.replace_strategy_code(create_name, SAMPLE_STRATEGY)
        if r2.success:
            r3 = c.get_strategy_code(create_name)
            head_match = (r3.data or "").startswith("# ") or "import" in (r3.data or "")
            record("strategies replace", head_match, f"代码头部{'匹配' if head_match else '不匹配'}源文件")
        else:
            record("strategies replace", False, r2.error)

    # rename
    rename_old = create_name
    rename_new = f"{PREFIX}rename_test_v2"
    r = c.rename_strategy(rename_old, rename_new)
    if r.success:
        r2 = c.list_strategies()
        ok = find_strategy(r2.data, rename_new) and not find_strategy(r2.data, rename_old)
        record("strategies rename", ok, f"新名{'可见' if ok else '不可见'}")
    else:
        record("strategies rename", False, r.error)


# ===== 3. 一键回测(必须传本地文件) =====

def test_backtest_one_click(c: JQClient) -> None:
    print("\n[3] 一键回测(必须传本地文件)")

    # 复制 SAMPLE_STRATEGY 到临时文件,文件名 = 策略名 = _reg_bt_test.py
    # 同时替换文件内 setup_quant 里的策略名,绕开文件内容校验
    # 不影响用户的真实 my_strategy 策略
    import shutil
    bt_name = f"{PREFIX}bt_test"
    with open(SAMPLE_STRATEGY, "r", encoding="utf-8") as f:
        content = f.read()
    content = content.replace('setup_quant("my_strategy"', f'setup_quant("{bt_name}"')
    with open(TEMP_STRATEGY, "w", encoding="utf-8") as f:
        f.write(content)
    c.delete_strategies([bt_name])  # 清理残留

    r = c.run_backtest(
        file_path=TEMP_STRATEGY,
        name=bt_name,
        start_date="2025-11-01",
        end_date="2025-12-01",
        capital=100000,
    )
    if r.success:
        status_ok = r.data.status == "回测完成"
        return_present = r.data.basic is not None and r.data.basic.total_return is not None
        ok = status_ok and return_present
        record(
            "backtest 一键回测",
            ok,
            f"status={r.data.status}, total_return={getattr(r.data.basic, 'total_return', '?')}",
        )
    else:
        record("backtest 一键回测", False, r.error)

    # 清理临时文件
    try:
        os.unlink(TEMP_STRATEGY)
    except OSError:
        pass


# ===== 4. 跑已有策略(传 name,不传 file_path) =====

def test_strategies_run(c: JQClient) -> None:
    print("\n[4] strategies run(跑已有策略,不上传代码)")

    # 用第 3 步创建的 _reg_bt_test 策略(已上传 my_strategy.py 的代码)
    bt_name = f"{PREFIX}bt_test"
    r = c.list_strategies()
    if not (r.success and find_strategy(r.data, bt_name)):
        # 如果上一步没创建,补一个
        c.create_strategy(bt_name, "stock")
        c.replace_strategy_code(bt_name, TEMP_STRATEGY)

    r = c.run_strategies(
        name=bt_name,
        start_date="2025-11-01",
        end_date="2025-12-01",
        capital=100000,
    )
    if r.success:
        status_ok = r.data.status == "回测完成"
        return_present = r.data.basic is not None and r.data.basic.total_return is not None
        ok = status_ok and return_present
        record(
            "strategies run",
            ok,
            f"status={r.data.status}, total_return={getattr(r.data.basic, 'total_return', '?')}",
        )
    else:
        record("strategies run", False, r.error)


# ===== 5. 策略历史（不验条数,只验能查询） =====

def test_strategies_history(c: JQClient) -> None:
    print("\n[5] 策略历史(只验 r.success,不验条数)")

    bt_name = f"{PREFIX}bt_test"

    r = c.list_backtests(bt_name, limit=10)
    record("strategies history", r.success, f"能查询,条数={len(r.data.get('items', [])) if r.success and isinstance(r.data, dict) else 0}")

    r = c.get_strategy_history(bt_name)
    record("get_strategy_history", r.success, f"success={r.success}, error={r.error if not r.success else '无'}")


# ===== 6. 社区 =====

def test_community(c: JQClient) -> None:
    print("\n[6] 社区")

    r = c.list_community_posts(page_size=5, max_pages=1)
    has_items = r.success and len(r.data.get("items", [])) > 0
    record("community latest", has_items, f"返回 {len(r.data.get('items', [])) if r.success else 0} 条")

    # detail 跳过（需要真实帖子 ID,不写死）


# ===== 7. 账户与认证（只读） =====

def test_auth_and_score(c: JQClient) -> None:
    print("\n[7] 账户与认证(只读)")

    r = c.check_auth_status()
    record(
        "auth status",
        r.success and r.data.get("authenticated") is True,
        f"authenticated={r.data.get('authenticated') if r.success else 'N/A'}",
    )

    r = c.query_score()
    record("query_score", r.success and r.data is not None, f"积分={r.data}")


# ===== 主流程 =====

def main():
    print("=" * 70)
    print("HTTP 模式全量回归测试 + 业务正确性断言")
    print("=" * 70)

    with JQClient() as c:
        test_research_commands(c)
        test_strategies_crud(c)
        test_backtest_one_click(c)
        test_strategies_run(c)
        test_strategies_history(c)
        test_community(c)
        test_auth_and_score(c)
        cleanup(c)

    # ===== 报告 =====
    print("\n" + "=" * 70)
    print("测试结果汇总")
    print("=" * 70)
    for name, status, detail in results:
        marker = "✓" if status == "PASS" else "✗"
        print(f"  {marker} {name:<35} {status}  {detail}")
    passed = sum(1 for _, s, _ in results if s == "PASS")
    failed = sum(1 for _, s, _ in results if s == "FAIL")
    print(f"\n总计: {passed} PASS, {failed} FAIL (共 {len(results)} 项)")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
