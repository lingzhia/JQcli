"""
Transport 抽象基类

定义 HTTP 和浏览器两条路径的统一接口。
每个实现类只负责自己的纯逻辑，不包含任何 fallback 决策。
"""

from abc import ABC, abstractmethod
from typing import Any

from api.result import ApiResult


class Transport(ABC):
    """运输层抽象，所有具体 Transport 必须实现此接口"""

    @abstractmethod
    def list_strategies(self) -> ApiResult[list]:
        """列出所有策略"""
        pass

    @abstractmethod
    def create_strategy(self, name: str, strategy_type: str) -> ApiResult:
        """创建新策略"""
        pass

    @abstractmethod
    def get_strategy_code(self, strategy_name: str, save_path: str | None = None) -> ApiResult:
        """获取策略代码"""
        pass

    @abstractmethod
    def replace_strategy_code(self, strategy_name: str, local_file_path: str) -> ApiResult:
        """替换策略代码"""
        pass

    @abstractmethod
    def rename_strategy(self, strategy_name: str, new_name: str) -> ApiResult:
        """重命名策略"""
        pass

    @abstractmethod
    def delete_strategies(self, names: list[str]) -> ApiResult:
        """删除策略"""
        pass

    @abstractmethod
    def run_backtest(
        self,
        name: str | None = None,
        file_path: str | None = None,
        start_date: str = "",
        end_date: str = "",
        capital: int = 100000,
        frequency: str = "daily",
    ) -> tuple[str | None, Any | None, Any | None, str | None]:
        """
        运行回测。

        Returns:
            tuple: (backtest_id, result_data, final_result, error_msg)
                - backtest_id: 回测 ID（成功时）
                - result_data: 回测结果数据
                - final_result: 最终结果
                - error_msg: 错误信息（失败时）
        """
        pass

    @abstractmethod
    def get_backtest_result(self, backtest_id: str, *, start_date: str = "", end_date: str = "") -> ApiResult:
        """获取回测结果"""
        pass

    @abstractmethod
    def get_backtest_trades(self, backtest_id: str) -> ApiResult:
        """获取回测交易记录（仅 trades）"""
        pass

    @abstractmethod
    def get_backtest_positions(self, backtest_id: str) -> ApiResult:
        """获取回测每日持仓（仅 daily_position）"""
        pass

    @abstractmethod
    def get_backtest_statistics(self, backtest_id: str) -> ApiResult:
        """获取回测统计指标"""
        pass

    @abstractmethod
    def get_backtest_detail(self, backtest_id: str) -> ApiResult:
        """获取回测详情"""
        pass

    @abstractmethod
    def get_backtest_logs(
        self,
        backtest_id: str,
        offset: int = 0,
        error: bool = False,
        all_items: bool = True,
        max_pages: int = 50,
    ) -> ApiResult:
        """获取回测日志"""
        pass

    @abstractmethod
    def get_backtest_error(self, backtest_id: str) -> ApiResult:
        """获取失败回测的错误日志"""
        pass

    @abstractmethod
    def delete_backtest_record(self, backtest_id: str, compile_only: bool = False) -> ApiResult:
        """删除回测记录"""
        pass

    @abstractmethod
    def cancel_backtest(self, backtest_id: str) -> ApiResult:
        """取消正在运行的回测

        HTTP 版没有对应端点，直接返回 err 让 dispatcher 跳过 HTTP。
        浏览器版通过 BacktestCanceller 走三步流程（点取消 → 二次确认 → 等状态）。
        """
        pass

    @abstractmethod
    def list_backtests(
        self,
        strategy_name: str,
        status: str = "all",
        limit: int = 50,
        all_items: bool = False,
        compile_only: bool = False,
    ) -> ApiResult:
        """列出指定策略的回测记录"""
        pass

    @abstractmethod
    def get_strategy_history(self, strategy_name: str) -> ApiResult:
        """获取策略的回测历史"""
        pass

    @abstractmethod
    def list_all_backtests(self) -> ApiResult:
        """列出聚宽平台最近 10 条回测(无 HTTP 端点,仅浏览器模式,抓 backtest/all 首页)"""
        pass

    @abstractmethod
    def list_community_posts(
        self,
        page_size: int = 50,
        max_pages: int | None = None,
        until: str | None = None,
        list_type: int = 1,
        tags: str = "",
        since_id: str | None = None,
    ) -> ApiResult:
        """列出社区最新帖子"""
        pass

    @abstractmethod
    def get_community_post_detail(
        self,
        post_id: str,
        reply_page: int = 1,
        reply_pages: int = 1,
        all_replies: bool = False,
        with_backtest_stats: bool = False,
    ) -> ApiResult:
        """获取社区帖子详情"""
        pass

    @abstractmethod
    def clone_community_strategy(
        self,
        post_id: str,
        backtest_id: str | None = None,
        reply_id: str | None = None,
        check_only: bool = False,
    ) -> ApiResult:
        """克隆社区策略"""
        pass

    @abstractmethod
    def list_research_files(self, path: str = "") -> ApiResult:
        """列出研究环境文件（path="" 表示根目录，例 "logs" 或 "logs/sub"）"""
        pass

    @abstractmethod
    def create_research_file(self, name: str, file_type: str = "notebook") -> ApiResult:
        """创建研究环境文件/文件夹

        Args:
            name: 文件/文件夹名（含可选子目录路径）
            file_type: notebook / text / folder / python2 / terminal
        """
        pass

    @abstractmethod
    def rename_research_file(self, old_name: str, new_name: str) -> ApiResult:
        """重命名研究环境文件

        Args:
            old_name: 原路径（可含子目录）
            new_name: 新文件名
        """
        pass

    @abstractmethod
    def delete_research_files(self, names: list[str], permanent: bool = False) -> ApiResult:
        """删除研究环境文件

        Args:
            names: 文件名列表
            permanent: True=永久删除, False=移入回收站
        """
        pass

    @abstractmethod
    def download_research_file(self, name: str, save_dir: str = None) -> ApiResult:
        """下载研究环境文件到本地

        Args:
            name: 文件名或路径（可含子目录）
            save_dir: 本地保存目录

        Returns:
            ApiResult[str]: 实际保存的本地文件路径
        """
        pass

    @abstractmethod
    def upload_research_file(self, local_path: str) -> ApiResult:
        """上传本地文件到研究环境

        Args:
            local_path: 本地文件路径

        Returns:
            ApiResult[FileInfo]
        """
        pass

    @abstractmethod
    def find_backtest_log(
        self,
        strategy_name: str,
        backtest_id: str,
        runtime: str = "",
        start_date: str = "",
        end_date: str = "",
        capital: int | None = None,
    ) -> ApiResult[tuple[str | None, str | None] | None]:
        """在研究环境 logs/ 目录中查找匹配的回测日志

        Args:
            strategy_name: 策略名称
            backtest_id: 回测 ID（保留兼容,新版按文件名匹配不依赖）
            runtime: 回测执行时间 "YYYYMMDD_HHMM",jqtool 写日志时也用此格式
            start_date: 回测开始日期 "YYYY-MM-DD"(兼容旧调用)
            end_date: 回测结束日期 "YYYY-MM-DD"(兼容旧调用)
            capital: 起始资金

        Returns:
            ApiResult[tuple[str | None, str | None] | None]: data = (log_name, notes)。
                log_name=None 时 notes 描述失败原因。
        """
        pass
