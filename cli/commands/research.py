"""cli.commands.research - research 子命令"""

from cli._output import output_handler


def _print_research_list(args, result):
    subdir = args.subdir[0] if args.subdir else ""
    print(f"\n文件列表 {f'({subdir})' if subdir else ''}:")
    for f in result.data:
        print(f"  [{f.type}] {f.name}")


@output_handler(_print_research_list)
def run_research_list(args, client):
    """列出研究环境文件"""
    subdir = args.subdir[0] if args.subdir else ""
    return client.list_research_files(subdir)


@output_handler(lambda args, r: print(r.data))
def run_research_show(args, client):
    """查看研究环境文件内容"""
    return client.show_research_file(args.name)


@output_handler(lambda args, r: print(f"\n文件创建成功: {args.name}"))
def run_research_create(args, client):
    """创建研究环境文件"""
    return client.create_research_file(args.name, args.type)


@output_handler(lambda args, r: print(f"\n删除完成: {r.data.get('deleted', 0)} 个文件已删除"))
def run_research_delete(args, client):
    """删除研究环境文件"""
    return client.delete_research_files(args.names, permanent=args.permanent)


@output_handler(lambda args, r: print(f"\n重命名完成: {args.old_name} -> {r.data}"))
def run_research_rename(args, client):
    """重命名研究环境文件"""
    return client.rename_research_file(args.old_name, args.new_name)


@output_handler(lambda args, r: print(f"\n文件已下载: {r.data}"))
def run_research_download(args, client):
    """下载研究环境文件"""
    save_dir = args.save_dir[0] if args.save_dir else "."
    return client.download_file(args.name, save_dir)


@output_handler(lambda args, r: print(f"\n文件上传成功: {r.data.name}"))
def run_research_upload(args, client):
    """上传本地文件"""
    return client.upload_file(args.local_path)
