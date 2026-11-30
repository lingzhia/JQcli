@echo off
REM jqcli Windows 安装/检查脚本（等价于 POSIX 下的 scripts/jq_install）
REM
REM 行为：
REM   - 已 editable 安装（源码目录）→ 跳过
REM   - 未安装 → pip install -e .
REM   - 已装但非 editable → 覆盖为 editable 安装
REM 需要 Python 3.10+，且 python 已在 PATH 中。

chcp 65001 >nul
setlocal

cd /d "%~dp0.."

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 python，请先安装 Python 3.10+ 并加入 PATH。
    exit /b 1
)

echo === jqcli 安装检查 ===
echo.

python -m pip show jqcli >nul 2>nul
if errorlevel 1 goto install

echo [已安装] 检查安装类型...
python -m pip show jqcli 2>nul | findstr /C:"Editable project location" >nul
if errorlevel 1 (
    echo [普通安装] 重新以 editable 方式安装，改动源码立即生效...
    python -m pip install -e . --no-deps
) else (
    echo [editable] 源码目录已安装，跳过。
)
goto verify

:install
echo [未安装] 开始安装...
python -m pip install -e .

:verify
echo.
echo === 验证 ===
python -m cli -h >nul 2>nul
if errorlevel 1 (
    echo [失败] jqcli 无法运行，请检查依赖是否装全。
    exit /b 1
)
echo [OK] jqcli 可用。
echo.
echo 可选：浏览器模式需要内置 Chromium（积分、登录均为纯 HTTP，可不装）
echo     python -m playwright install chromium
exit /b 0
