"""cli.commands.score - score 子命令"""

from cli._output import output_handler


@output_handler(lambda args, r: (
    print(f"\n积分任务完成!"),
    print(f"  签到: {'已完成' if r.data.checkin_done else '未完成'}"),
    print(f"  阅读: {'已完成' if r.data.reading_done else '未完成'}"),
    print(f"  本次获得积分: +{r.data.gain_score}"),
    print(f"  当前总积分: {r.data.total_score}"),
))
def run_score(args, client):
    """执行积分任务"""
    return client.run_score_task()


def _print_query(args, r):
    """查询结果输出。浏览器路径只抓得到可用积分，没有 total 时不要瞎编一个。"""
    print(f"\n当前可用积分: {r.data}")
    total = r.metadata.get("total")
    if total is not None:
        print(f"当前总积分: {total}")


@output_handler(_print_query)
def run_query(args, client):
    """查询积分"""
    return client.query_score()
