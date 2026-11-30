@echo off
REM jqcli Windows 统一入口（等价于 POSIX 下的 scripts/jq_*）
REM
REM 用法：
REM   scripts\jq.cmd score
REM   scripts\jq.cmd --account 0 query
REM   scripts\jq.cmd backtest my_strategy.py --start 2026-01-01 --end 2026-06-11
REM
REM 说明：全局参数（--account / --cookies-file / --debug 等）必须写在子命令之前。
REM       已 pip 安装时直接调用 jqcli；未安装时用 python -m cli 从源码跑。

chcp 65001 >nul
setlocal

set "ROOT=%~dp0.."
set "PYTHONPATH=%ROOT%;%PYTHONPATH%"

if "%~1"=="" (
    python -m cli -h
    exit /b 0
)

where jqcli >nul 2>nul
if errorlevel 1 (
    python -m cli %*
) else (
    jqcli %*
)
