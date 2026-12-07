"""
统一日志模块
- 按日期分割日志文件
- 自动清理过期日志
- 丰富的日志格式
"""

import logging
import os
import time
from datetime import datetime, timedelta
from logging.handlers import TimedRotatingFileHandler, RotatingFileHandler

from core import paths


def default_log_dir():
    """默认日志目录：~/.jqcli/log。

    日志里会出现账号手机号与接口参数，不能写进项目目录。
    """
    return paths.log_dir()


class JQLogger:
    """聚宽日志管理器"""

    _instance = None
    _loggers = {}

    def __new__(cls, log_dir=None):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            if log_dir is None:
                log_dir = default_log_dir()
            cls._instance._log_dir = log_dir
            cls._instance._init_log_dir()
        return cls._instance

    def _init_log_dir(self):
        """初始化日志目录"""
        if not os.path.exists(self._log_dir):
            os.makedirs(self._log_dir, exist_ok=True)

    def _attach_handlers(self, logger, *, console=True):
        """给 logger 挂文件 handler（幂等）。

        console=False 时只写文件：像 jqcli.http 这种底层请求日志量大，
        终端里刷屏会淹掉 CLI 自己的输出，但文件里必须留全套。
        """
        if getattr(logger, "_jqcli_attached", False) or logger.handlers:
            return logger

        logger.setLevel(logging.DEBUG)

        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )

        # 1. 当前日志 - 始终记录当前执行
        current_log = os.path.join(self._log_dir, "jqbot_current.log")
        current_handler = RotatingFileHandler(
            current_log,
            maxBytes=10 * 1024 * 1024,  # 10MB
            backupCount=3,
            encoding="utf-8"
        )
        current_handler.setLevel(logging.INFO)
        current_handler.setFormatter(formatter)
        logger.addHandler(current_handler)

        # 2. 日期日志 - 按天分割
        daily_log = os.path.join(self._log_dir, f"jqbot_{datetime.now().strftime('%Y-%m-%d')}.log")
        daily_handler = RotatingFileHandler(
            daily_log,
            maxBytes=10 * 1024 * 1024,  # 10MB
            backupCount=7,  # 保留7天
            encoding="utf-8"
        )
        daily_handler.setLevel(logging.DEBUG)
        daily_handler.setFormatter(formatter)
        logger.addHandler(daily_handler)

        # 3. 控制台日志（可选）
        if console:
            console_handler = logging.StreamHandler()
            console_handler.setLevel(logging.INFO)
            console_handler.setFormatter(formatter)
            logger.addHandler(console_handler)

        logger._jqcli_attached = True
        return logger

    def _get_logger(self, name, *, console=True):
        """获取指定名称的logger"""
        key = f"{name}|console={console}"
        if key in self._loggers:
            return self._loggers[key]

        logger = logging.getLogger(name)
        self._attach_handlers(logger, console=console)
        self._loggers[key] = logger
        return logger

    @property
    def browser(self):
        return self._get_logger("Browser")

    @property
    def login(self):
        return self._get_logger("Login")

    @property
    def captcha(self):
        return self._get_logger("Captcha")

    @property
    def checker(self):
        return self._get_logger("Checker")

    @property
    def reader(self):
        return self._get_logger("Reader")

    @property
    def fetcher(self):
        return self._get_logger("Fetcher")

    @property
    def server(self):
        return self._get_logger("DataServer")

    @property
    def main(self):
        return self._get_logger("JQBot")

    def cleanup_old_logs(self, days=7):
        """清理过期的日志文件"""
        if not os.path.exists(self._log_dir):
            return

        cutoff = datetime.now() - timedelta(days=days)
        for filename in os.listdir(self._log_dir):
            if filename.startswith("jqbot_") and filename.endswith(".log"):
                filepath = os.path.join(self._log_dir, filename)
                mtime = datetime.fromtimestamp(os.path.getmtime(filepath))
                if mtime < cutoff:
                    try:
                        os.remove(filepath)
                        print(f"已删除过期日志: {filename}")
                    except Exception as e:
                        print(f"删除日志失败 {filename}: {e}")


# 全局日志管理器实例
logger = JQLogger()


def get_logger(name, *, console=True):
    """获取指定模块的logger

    console=False：只写日志文件，不刷终端（底层 HTTP 请求日志用）。
    """
    return logger._get_logger(name, console=console)


# 便捷方法
def log_browser(msg, level="info"):
    getattr(logger.browser, level)(msg)

def log_login(msg, level="info"):
    getattr(logger.login, level)(msg)

def log_captcha(msg, level="info"):
    getattr(logger.captcha, level)(msg)

def log_checker(msg, level="info"):
    getattr(logger.checker, level)(msg)

def log_reader(msg, level="info"):
    getattr(logger.reader, level)(msg)

def log_fetcher(msg, level="info"):
    getattr(logger.fetcher, level)(msg)

def log_server(msg, level="info"):
    getattr(logger.server, level)(msg)

def log_main(msg, level="info"):
    getattr(logger.main, level)(msg)