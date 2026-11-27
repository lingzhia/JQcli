"""cli.commands.community - community 子命令"""

from cli._output import output_handler


def _print_community_latest(args, result):
    items = result.data.get("items", [])
    print(f"\n社区帖子 (共 {len(items)} 条):")
    print("-" * 80)
    for item in items:
        author = item.get("author", {})
        top = " [置顶]" if item.get("is_top") else ""
        print(f"  {item['id']} | {item['title'][:40]:<40} | {author.get('name', '')} | {item.get('published_at', '')}{top}")


@output_handler(_print_community_latest)
def run_community_latest(args, client):
    """浏览社区最新帖子"""
    return client.list_community_posts(
        page_size=args.page_size,
        max_pages=args.max_pages,
        until=args.until,
        list_type=args.list_type,
        tags=args.tags,
        since_id=args.since_id,
    )


def _print_community_detail(args, result):
    post = result.data.get("post", {})
    strategy = result.data.get("strategy", {})
    discussion = result.data.get("discussion", {})
    print(f"\n标题: {post.get('title', '')}")
    print(f"作者: {post.get('author', {}).get('name', '')}")
    print(f"发布时间: {post.get('published_at', '')}")
    backtest = strategy.get("backtest", {})
    print(f"回测: {backtest.get('name', '')} {backtest.get('id', '')}")
    stats = backtest.get("stats", {})
    if stats:
        print(f"年化收益: {stats.get('annual_algo_return', '')}")
        print(f"最大回撤: {stats.get('max_drawdown', '')}")
    items = discussion.get("items", [])
    total = discussion.get("total_count", 0)
    print(f"讨论: {len(items)}/{total}")


@output_handler(_print_community_detail)
def run_community_detail(args, client):
    """查看帖子详情"""
    return client.get_community_post_detail(
        post_id=args.post_id,
        reply_page=args.reply_page,
        reply_pages=args.reply_pages,
        all_replies=args.all_replies,
        with_backtest_stats=args.with_backtest_stats,
    )


def _print_community_clone(args, result):
    data = result.data
    if data.get("execute"):
        print(f"\n克隆策略完成: {data.get('url') or data.get('redirect') or data.get('backtest_id', '')}")
    else:
        print(f"\n可克隆: {'是' if data.get('can_clone') else '否'}")
        print(f"原因: {data.get('reason', '')}")
        print(f"所需积分: {data.get('reduce', '')}")
        print(f"当前积分: {data.get('amount', '')}")
        print("执行克隆需追加 --yes")


@output_handler(_print_community_clone)
def run_community_clone(args, client):
    """从社区克隆策略"""
    return client.clone_community_strategy(
        post_id=args.post_id,
        backtest_id=args.backtest_id,
        reply_id=args.reply_id,
        check_only=not args.yes,
    )
