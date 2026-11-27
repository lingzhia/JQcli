import fnmatch
import os
import time
from functools import wraps

from core.logger import logger


def retry_on_failure(max_retries=3, log_label="操作", log_detail=True):
    """操作失败后自动刷新页面并重试的装饰器

    Args:
        max_retries: 最大尝试次数
        log_label: 日志标签
        log_detail: 是否在日志中包含每次尝试的详细结果（默认True）
    """
    def decorator(func):
        @wraps(func)
        def wrapper(self, *args, **kwargs):
            for attempt in range(max_retries):
                try:
                    result = func(self, *args, **kwargs)
                    if result is not None and result is not False:
                        if attempt > 0 and log_detail:
                            self._log.info(f"{log_label}成功（重试 {attempt} 次后）")
                        return result
                    detail = f"返回 {result}" if log_detail else ""
                    if attempt < max_retries - 1:
                        self._log.warning(f"{log_label}失败 ({attempt + 1}/{max_retries}) {detail}，刷新重试...")
                        self._refresh_and_retry()
                    else:
                        self._log.error(f"{log_label}多次失败，已放弃。{detail}")
                except Exception as e:
                    if attempt < max_retries - 1:
                        self._log.warning(f"{log_label}异常 ({attempt + 1}/{max_retries}): {e}，刷新重试...")
                        self._refresh_and_retry()
                    else:
                        self._log.error(f"{log_label}多次异常，已放弃: {e}")
                        raise
            return None
        return wrapper
    return decorator


class Files:
    """研究环境文件操作"""

    RESEARCH_URL = "https://www.joinquant.com/research"

    def __init__(self, page, timeout=30):
        self.page = page
        self.timeout = timeout
        self._log = logger.browser
        self.frame = None  # 存储 iframe Frame 对象

    def _fr(self):
        """返回当前上下文：在 iframe 内时返回 frame_locator，否则返回 page"""
        return self.frame if self.frame else self.page

    def _fr_evaluate(self, script):
        """在 iframe 内执行 JavaScript（用于需要 evaluate 的操作）"""
        # 优先使用已设置的 FrameLocator
        if self.frame is not None:
            try:
                return self.frame.evaluate(script)
            except Exception:
                pass
        # 回退到遍历 page.frames
        for frame in self.page.frames:
            if frame.name == "research":
                return frame.evaluate(script)
        for frame in self.page.frames:
            try:
                fe = frame.frame_element
                if fe and fe.get_attribute("id") == "research":
                    return frame.evaluate(script)
            except Exception:
                continue
        # 主文档（tree 页面）
        return self.page.evaluate(script)

    def _switch_to_research_iframe(self):
        """切换到 research iframe，切完留在 iframe 内"""
        try:
            self.page.wait_for_selector("#research", timeout=30000)
            # 使用 frame_locator 来获取可以用于 locator 操作的上下文
            self.frame = self.page.frame_locator("#research")
            return True
        except Exception as e:
            self._log.warning(f"切换到 research iframe 失败: {e}")
            return False

    def _ensure_main_content(self):
        """切回主文档"""
        pass  # Playwright frame_locator 自动处理

    def _navigate_to_research(self, max_retries=3):
        """导航到研究环境文件列表页面，失败时自动刷新重试"""
        for attempt in range(max_retries):
            if attempt > 0:
                self._log.info(f"研究环境页面重试 ({attempt + 1}/{max_retries})，刷新页面...")
            self._ensure_main_content()
            self.page.goto(self.RESEARCH_URL)
            try:
                self.page.wait_for_selector("#research", timeout=30000)
            except Exception:
                self._log.warning(f"iframe 未出现 (attempt {attempt + 1})")
                continue
            time.sleep(3)
            if not self._switch_to_research_iframe():
                continue
            if self._wait_service_ready(timeout=60):
                return True
            self._log.warning(f"服务未就绪 (attempt {attempt + 1})")
        self._log.error("研究环境页面加载失败，已重试多次")
        return False

    def _wait_service_ready(self, timeout=60):
        """等待研究服务就绪（文件列表 UI 完全加载），返回 bool"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                ps = self._fr().locator("p").all()
                for p in ps:
                    txt = p.text_content().strip()
                    if "研究服务正在启动" in txt or "服务启动中" in txt:
                        self._log.info("研究服务正在启动，等待...")
                        time.sleep(3)
                        self._ensure_main_content()
                        self.page.goto(self.RESEARCH_URL)
                        time.sleep(3)
                        self._switch_to_research_iframe()
                        break
                else:
                    has_new_btn = self._fr_evaluate(
                        "() => !!document.querySelector('#new-buttons')"
                    )
                    has_file_list = self._fr_evaluate(
                        "() => !!document.querySelector('#notebook_list')"
                    )
                    if has_new_btn and has_file_list:
                        self._log.info("研究服务已就绪")
                        return True
                    time.sleep(2)
            except Exception as e:
                self._log.warning(f"_wait_service_ready 异常: {e}")
                time.sleep(3)
        self._log.warning("等待研究服务就绪超时")
        return False

    def _refresh_and_retry(self):
        """刷新页面并重新导航到研究环境"""
        self._ensure_main_content()
        self.page.reload()
        time.sleep(3)
        if not self._switch_to_research_iframe():
            self._log.warning("刷新后切换 iframe 失败")
            return False
        return self._wait_service_ready(timeout=60)

    def _wait_for_file_list(self, timeout=15):
        """等待文件列表加载完成"""
        try:
            self._fr().locator(".list_item").first.wait_for(state="attached", timeout=timeout * 1000)
            return True
        except Exception:
            return False

    def _switch_to_files_tab(self):
        """切换到'文件'标签页"""
        try:
            files_tab = self._fr().locator('a[href="#notebooks"]')
            files_tab.click()
            time.sleep(1)
        except Exception:
            pass

    def _find_file_row(self, name):
        """根据文件名查找文件行元素，大小写不敏感模糊匹配，返回 (row_element, file_info_dict)"""
        name_lower = name.lower()
        rows = self._fr().locator(".list_item").all()
        found_names = []
        for row in rows:
            try:
                name_el = row.locator(".item_name")
                item_name = name_el.text_content().strip()
                if name_lower in item_name.lower():
                    link = row.locator("a.item_link")
                    icon_el = row.locator("i.item_icon")
                    icon_class = icon_el.get_attribute("class") or ""
                    is_notebook = "notebook_icon" in icon_class
                    file_type = "notebook" if is_notebook else "file"
                    if item_name == "..":
                        continue
                    return row, {
                        "name": item_name,
                        "type": file_type,
                        "href": link.get_attribute("href"),
                    }
                found_names.append(item_name)
            except Exception:
                continue
        self._log.debug(f"文件未找到: {name}，当前列表: {found_names}")
        return None, None

    @retry_on_failure(max_retries=3, log_label="勾选文件")
    def _select_file(self, name):
        """勾选指定文件的 checkbox，返回 (row, info)"""
        row, info = self._find_file_row(name)
        if not row:
            self._log.error(f"未找到名称包含「{name}」的文件")
            return None, None

        try:
            checkbox = row.locator('input[type="checkbox"]')
            if not checkbox.is_checked():
                checkbox.click()
                time.sleep(0.5)
            self._log.info(f"已选中文件: {info['name']}")
            return row, info
        except Exception as e:
            self._log.error(f"勾选文件失败: {e}")
            return None, None

    def _select_files_by_pattern(self, pattern):
        """根据通配符模式匹配文件，返回匹配的文件信息列表

        支持带路径的模式，如 "logs/*.log"，会自动导航到对应目录后再匹配。
        """
        # 解析路径前缀
        if "/" in pattern or "\\" in pattern:
            parts = pattern.replace("\\", "/").rsplit("/", 1)
            dir_path, pattern = parts[0], parts[1]
        else:
            dir_path = ""

        # 如果有目录前缀，先导航到该目录
        if dir_path:
            if not self._navigate_to_tree(path=dir_path):
                self._log.error(f"无法进入目录: {dir_path}")
                return []
            self._switch_to_files_tab()

        if not self._wait_for_file_list(timeout=15):
            return []
        rows = self._fr().locator(".list_item").all()
        self._log.info(f"_select_files_by_pattern: 共找到 {len(rows)} 个文件行, pattern={pattern!r}")
        matched = []
        for row in rows:
            try:
                name_el = row.locator(".item_name")
                item_name = name_el.text_content().strip()
                if item_name == "..":
                    continue
                if fnmatch.fnmatch(item_name, pattern):
                    link = row.locator("a.item_link")
                    icon_el = row.locator("i.item_icon")
                    icon_class = icon_el.get_attribute("class") or ""
                    is_notebook = "notebook_icon" in icon_class
                    matched.append({
                        "name": item_name,
                        "type": "notebook" if is_notebook else "file",
                        "href": link.get_attribute("href"),
                        "row": row,
                    })
            except Exception:
                continue
        return matched

    def _click_toolbar_button(self, selector):
        """点击工具栏按钮"""
        try:
            btn = self._fr().locator(selector)
            btn.click()
            time.sleep(0.5)
            return True
        except Exception as e:
            self._log.warning(f"点击工具栏按钮失败 ({selector}): {e}")
            return False

    def _is_likely_directory(self, name):
        if name == "..":
            return False
        if "." not in name:
            return True
        return False

    def _parse_file_item(self, item):
        """解析单个文件项"""
        try:
            # 优先从 .item_name 提取纯文件名，避免 text_content() 混入状态文本
            name_el = item.locator(".item_name")
            name = name_el.text_content().strip() if name_el.count() else ""
            if not name:
                text = item.text_content()
                lines = text.split("\n")
                name = lines[0].strip() if lines else ""
            if not name or name == ".." or name.startswith(".."):
                return None
            if name.endswith("/"):
                file_type = "directory"
                name = name.rstrip("/")
            elif self._is_likely_directory(name):
                file_type = "directory"
            elif name.endswith(".ipynb"):
                file_type = "notebook"
            else:
                file_type = "file"
            # 从全文提取修改时间和状态
            text = item.text_content()
            lines = text.split("\n")
            modified = ""
            status = ""
            for line in lines[1:]:
                s = line.strip()
                if not s:
                    continue
                if "运行中" in s or "已完成" in s or "失败" in s:
                    status = s
                elif not modified:
                    modified = s
            return {"name": name, "type": file_type, "modified": modified, "status": status}
        except Exception as e:
            self._log.warning(f"解析文件项失败: {e}")
            return None

    def _get_current_path(self):
        """获取当前路径"""
        try:
            path_elems = self._fr().locator(".uriSegment").all()
            if path_elems:
                return "/".join([p.text_content().strip() for p in path_elems if p.text_content().strip()])
        except Exception:
            pass
        return ""

    def _get_user_id(self):
        """从页面中提取当前用户 ID"""
        try:
            self._ensure_main_content()
            # 方法1：从 iframe 元素 src 属性提取
            iframe = self.page.locator("#research")
            src = iframe.get_attribute("src") or ""
            m = __import__('re').search(r'/user/(\d+)/', src)
            if m:
                return m.group(1)
            # 方法2：切换到 iframe 后从 frame URL 提取
            if self._switch_to_research_iframe():
                frame_url = self.page.url
                m = __import__('re').search(r'/user/(\d+)/', frame_url or '')
                if m:
                    return m.group(1)
                # 方法3：从 iframe 内链接提取
                link = self._fr().locator("a.item_link").first
                href = link.get_attribute("href") or ""
                m = __import__('re').search(r'/user/(\d+)/', href)
                if m:
                    return m.group(1)
        except Exception:
            pass
        return None

    def _navigate_to_tree(self, path=None):
        """导航到研究环境文件树页面（支持子目录），失败时自动刷新重试"""
        for attempt in range(3):
            if attempt > 0:
                self._log.info(f"研究环境页面重试 ({attempt + 1}/3)，刷新页面...")
            self._ensure_main_content()
            if path:
                # 先导航到研究环境主页面获取 user_id
                self.page.goto(self.RESEARCH_URL)
                time.sleep(3)
                user_id = self._get_user_id()
                if not user_id:
                    self._log.error("无法获取用户 ID")
                    continue
                self.page.goto(
                    f"https://www.joinquant.com/research?target=research&url=/user/{user_id}/tree/{path}"
                )
            else:
                self.page.goto(self.RESEARCH_URL)
            try:
                self.page.wait_for_selector("#research", timeout=30000)
            except Exception:
                self._log.warning(f"iframe 未出现 (attempt {attempt + 1})")
                continue
            time.sleep(3)
            if not self._switch_to_research_iframe():
                continue
            if self._wait_service_ready(timeout=60):
                return True
            self._log.warning(f"服务未就绪 (attempt {attempt + 1})")
        self._log.error("研究环境页面加载失败，已重试多次")
        return False

    def _dismiss_modals(self):
        """关闭可能存在的弹窗、遮罩层"""
        try:
            self._fr_evaluate("""
                var modals = document.querySelectorAll('.modal.fade.in, .modal.in');
                modals.forEach(function(m) { m.style.display = 'none'; });
                var backdrops = document.querySelectorAll('.modal-backdrop');
                backdrops.forEach(function(b) { b.remove(); });
                var popovers = document.querySelectorAll('.popover');
                popovers.forEach(function(p) { p.style.display = 'none'; });
            """)
        except Exception:
            pass

    # ========== 公开方法 ==========

    @retry_on_failure(max_retries=3, log_label="列出文件")
    def list_files(self, path=None):
        self._log.info(f">>> 开始列出研究环境文件 (path={path or '根目录'})")
        if not self._navigate_to_tree(path=path):
            return []
        self._switch_to_files_tab()
        if not self._wait_for_file_list(timeout=15):
            self._log.error("文件列表加载失败")
            return []
        current_path = self._get_current_path() or (path or "")
        if not current_path and path:
            current_path = path
        items = self._fr().locator(".list_item").all()
        files = []
        for item in items:
            parsed = self._parse_file_item(item)
            if parsed:
                parsed["path"] = current_path
                files.append(parsed)
        self._ensure_main_content()
        self._log.info(f"文件列表获取完成，共 {len(files)} 个项目")
        return files

    def print_files(self, files=None):
        if files is None:
            files = self.list_files()
        if not files:
            print("没有文件或获取失败")
            return
        print(f"{'名称':<45} {'类型':<10} {'修改时间'}")
        print("-" * 80)
        for f in files:
            if f["name"] == "..":
                continue
            print(f"{f['name']:<45} {f['type']:<10} {f['modified']}")

    @retry_on_failure(max_retries=3, log_label="打开文件")
    def open_file(self, name):
        self._log.info(f">>> 打开研究环境文件: {name}")
        if not self._navigate_to_research():
            return None
        self._switch_to_files_tab()
        if not self._wait_for_file_list(timeout=15):
            self._log.error("文件列表加载失败")
            return None
        try:
            items = self._fr().locator(".list_item").all()
            matched_item = None
            for item in items:
                text = item.text_content().split("\n")[0].strip().rstrip("/")
                if name in text:
                    matched_item = item
                    break
            if not matched_item:
                self._log.error(f"未找到名称包含「{name}」的文件")
                self._ensure_main_content()
                return None
            link = matched_item.locator("a")
            link.click()
            time.sleep(2)
            if len(self.page.context.pages) > 1:
                self.page = self.page.context.pages[-1]
                self._log.info(f"已切换到新标签页: {self.page.url}")
            self._log.info(f"已打开文件: {name}")
            self._ensure_main_content()
            return {"name": name}
        except Exception as e:
            self._log.error(f"打开文件失败: {e}")
            self._ensure_main_content()
            return None

    # ========== 新建文件 ==========

    @retry_on_failure(max_retries=3, log_label="新建文件")
    def create_file(self, name, file_type="notebook"):
        self._log.info(f">>> 新建文件: {name} (类型: {file_type})")
        if file_type.lower() in ("notebook", "python3", "python2"):
            full_name = name if name.endswith(".ipynb") else name + ".ipynb"
        elif file_type.lower() in ("text", "txt"):
            if "." in os.path.splitext(name)[1]:
                full_name = name
            else:
                full_name = name + ".txt"
        else:
            full_name = name

        if not self._navigate_to_research():
            return None
        self._switch_to_files_tab()
        file_list_page = self.page
        handles_before = set(self.page.context.pages)

        ok = self._fr_evaluate(
            "var b=document.querySelector('#new-buttons button.dropdown-toggle');"
            "b ? (b.click(), true) : false"
        )
        if not ok:
            self._log.error("未找到'新建'按钮")
            return None
        time.sleep(1)

        menu_id_map = {
            "notebook": "kernel-python3", "python3": "kernel-python3",
            "python2": "kernel-python2", "text": "new-file", "txt": "new-file",
            "folder": "new-folder", "dir": "new-folder", "terminal": "new-terminal",
        }
        menu_id = menu_id_map.get(file_type.lower(), "kernel-python3")

        ok = self._fr_evaluate(
            "var m=document.querySelector('#%s a'); m ? (m.click(), true) : false" % menu_id
        )
        if not ok:
            self._log.error(f"未找到新建类型菜单项: {file_type}")
            return None
        self._log.info(f"已选择新建类型: {file_type}")
        time.sleep(4)

        all_pages = self.page.context.pages
        new_pages = [p for p in all_pages if p not in handles_before]

        self._ensure_main_content()
        url_now = self.page.url
        is_editor = 'url=' in url_now or '/edit/' in url_now

        rename_ok = False
        if new_pages:
            self.page = new_pages[0]
            time.sleep(3)
            rename_ok = self._rename_in_editor(full_name)
            try: self.page.close()
            except: pass
            remaining = self.page.context.pages
            if remaining:
                self.page = remaining[0]
            else:
                self.page = file_list_page
        elif is_editor:
            rename_ok = self._rename_in_editor(full_name)
        else:
            if not self._switch_to_research_iframe():
                pass
            if not self._wait_for_file_list(timeout=10):
                self._log.warning("等待文件列表超时")
            rename_ok = self._rename_in_tree_view(full_name, file_type)

        # 如果重命名失败，关闭可能打开的编辑器标签页
        if not rename_ok:
            self._log.warning("重命名失败，关闭编辑器并返回失败")
            # 关闭所有除第一个外的标签页（可能是编辑器）
            pages = self.page.context.pages
            if len(pages) > 1:
                for p in pages[1:]:
                    try:
                        p.close()
                    except:
                        pass
            self._ensure_main_content()
            self.page.goto(self.RESEARCH_URL)
            time.sleep(4)
            return None

        self._ensure_main_content()
        self.page.goto(self.RESEARCH_URL)
        time.sleep(4)
        self._log.info(f"文件创建完成: {full_name}")
        return {"name": full_name, "type": file_type}

    def _rename_in_editor(self, name):
        # 先尝试切换到 research iframe，如果失败则保持在主文档
        try:
            self._switch_to_research_iframe()
        except Exception:
            pass
        try:
            # 调试：打印当前页面的主要元素
            debug_info = self._fr_evaluate("""
                (function() {
                    var result = {
                        url: window.location.href,
                        hasIframe: !!document.querySelector('iframe'),
                        iframeIds: [],
                        iframeNames: [],
                        filenameEl: null,
                        inputs: [],
                        buttons: []
                    };
                    var iframes = document.querySelectorAll('iframe');
                    for (var i = 0; i < iframes.length; i++) {
                        result.iframeIds.push(iframes[i].id);
                        result.iframeNames.push(iframes[i].name);
                    }
                    var filenameEl = document.querySelector('.filename') || document.querySelector('span.filename');
                    result.filenameEl = filenameEl ? filenameEl.className + ' / ' + filenameEl.tagName : null;
                    var inputs = document.querySelectorAll('input');
                    for (var i = 0; i < inputs.length && i < 10; i++) {
                        result.inputs.push(inputs[i].className + ' / ' + inputs[i].placeholder + ' / ' + inputs[i].type);
                    }
                    var btns = document.querySelectorAll('button');
                    for (var i = 0; i < btns.length && i < 10; i++) {
                        result.buttons.push(btns[i].className + ' / ' + btns[i].textContent.trim().substring(0, 20));
                    }
                    return result;
                })()
            """)
            self._log.info(f"编辑器页面状态: URL={debug_info['url'][:60]}, iframe数量={len(debug_info['iframeIds'])}, ids={debug_info['iframeIds']}, names={debug_info['iframeNames']}, filenameEl={debug_info['filenameEl']}")

            # 方法1：点击文件名元素触发编辑框
            self._fr_evaluate("""
                var el = document.querySelector('.filename') ||
                         document.querySelector('span.filename');
                if (el) el.click();
            """)
            time.sleep(1)

            #尝试多种输入框选择器
            rename_input = None
            selectors = [
                'input.form-control',
                'input[type="text"]',
                '.filename input',
                'input.filename',
                '[data-element="filename"] input',
                'input[placeholder*="名称"]',
                'input[placeholder*="name"]',
            ]
            for sel in selectors:
                try:
                    inp = self._fr().locator(sel).first
                    if inp.is_visible():
                        rename_input = inp
                        break
                except:
                    pass

            if rename_input:
                rename_input.clear()
                rename_input.fill(name)
                rename_input.press("Enter")
                time.sleep(2)
                self._log.info(f"编辑器中重命名: {name}")
                return True

            # 方法2：尝试编辑器中的重命名按钮
            rename_btn_selectors = [
                '[title*="重命名"]',
                '[aria-label*="重命名"]',
                '[ng-click*="rename"]',
                '.rename-btn',
                'button.rename',
                '[data-action="rename"]',
            ]
            for sel in rename_btn_selectors:
                try:
                    btn = self._fr().locator(sel).first
                    if btn.is_visible():
                        btn.click()
                        time.sleep(1)
                        # 重命名按钮点击后应该出现输入框
                        for s in selectors:
                            try:
                                inp = self._fr().locator(s).first
                                if inp.is_visible():
                                    inp.clear()
                                    inp.fill(name)
                                    inp.press("Enter")
                                    time.sleep(2)
                                    self._log.info(f"编辑器中重命名(按钮): {name}")
                                    return True
                            except:
                                pass
                except:
                    pass

            self._log.warning("编辑器中重命名失败: 未找到输入框")
            return False
        except Exception as e:
            self._log.warning(f"编辑器中重命名失败: {e}")
            return False

    def _rename_in_tree_view(self, name, file_type):
        """
        在树视图中创建文件后直接打开编辑器，在编辑器里重命名。
        树视图的重命名 UI 使用 file input，无法编程设置值，改用编辑器重命名。
        """
        self._dismiss_modals()
        if file_type.lower() in ("notebook", "python3", "python2"):
            full_name = name if name.endswith(".ipynb") else name + ".ipynb"
        elif file_type.lower() in ("text", "txt"):
            if "." in os.path.splitext(name)[1]:
                full_name = name
            else:
                full_name = name + ".txt"
        else:
            full_name = name

        untitled_map = {
            "notebook": ["Untitled.ipynb", "Untitled"], "python3": ["Untitled.ipynb", "Untitled"],
            "python2": ["Untitled.ipynb", "Untitled"],
            "text": ["untitled.txt", "Untitled.txt", "untitled"],
            "txt": ["untitled.txt", "Untitled.txt", "untitled"],
            "folder": ["Untitled Folder", "untitled"], "dir": ["Untitled Folder", "untitled"],
            "terminal": ["untitled"],
        }
        search_names = untitled_map.get(file_type.lower(), ["untitled"])
        for untitled in search_names:
            row, info = self._find_file_row(untitled)
            if row:
                self._log.info(f"找到新建文件: {info['name']}，在编辑器中重命名为 {full_name}")
                try:
                    # 点击文件名打开编辑器
                    handles_before = set(self.page.context.pages)
                    link = row.locator("a.item_link")
                    link.click()
                    time.sleep(3)

                    # 检测编辑器是在新标签页还是同标签页打开
                    new_pages = [p for p in self.page.context.pages if p not in handles_before]
                    editor_in_new_tab = bool(new_pages)
                    if editor_in_new_tab:
                        self.page = new_pages[0]
                        # 关闭编辑器窗口
                        try:
                            self.page.close()
                        except:
                            pass
                        if new_pages[0] in self.page.context.pages:
                            pass  # already closed
                        if self.page.context.pages:
                            self.page = self.page.context.pages[0]
                    else:
                        # 编辑器在同标签页打开 - 等待 iframe URL 变化或编辑器元素出现
                        # 同标签页导航时，主页 URL 可能不变（导航发生在 iframe 内）
                        deadline = time.time() + 10
                        while time.time() < deadline:
                            fr_url = self._fr().url
                            if '/edit/' in fr_url or 'url=' in fr_url:
                                break
                            if self._fr_evaluate("() => !!document.querySelector('.CodeMirror') || !!document.querySelector('textarea')"):
                                break
                            time.sleep(0.5)
                        self._log.debug(f"编辑器在同标签页打开: iframe_url={self._fr().url[:60]}")

                    # 尝试切换到 research iframe（仅文件列表页面有）
                    # 对于编辑器页面，iframe 切换会失败，这是正常的
                    try:
                        self._switch_to_research_iframe()
                    except:
                        pass
                    time.sleep(2)

                    # 在编辑器里重命名
                    renamed = self._rename_in_editor(full_name)
                    if renamed:
                        self._log.info(f"编辑器中重命名成功: {full_name}")
                        return True
                    else:
                        self._log.warning("编辑器中重命名失败")
                        return False
                except Exception as e:
                    self._log.warning(f"树视图重命名失败: {e}")
                    return False
        return False

    # ========== 删除文件 ==========

    @retry_on_failure(max_retries=3, log_label="删除文件")
    def delete_file(self, name, permanent=False):
        """
        删除文件。支持子目录路径，如 "logs/file.log"。

        Args:
            name: 文件名或路径
            permanent: True=永久删除, False=移入回收站
        """
        action_label = "永久删除" if permanent else "移入回收站"
        self._log.info(f">>> 删除文件: {name} ({action_label})")

        # 解析路径
        if "/" in name or "\\" in name:
            parts = name.replace("\\", "/").rsplit("/", 1)
            dir_path, file_name = parts[0], parts[1]
        else:
            dir_path, file_name = "", name

        if dir_path:
            if not self._navigate_to_tree(path=dir_path):
                return False
        else:
            if not self._navigate_to_research():
                return False
            self._switch_to_files_tab()

        if not self._wait_for_file_list(timeout=15):
            self._log.error("文件列表加载失败")
            return False
        row, info = self._select_file(file_name)
        if not row:
            self._ensure_main_content()
            return False
        if permanent:
            self._click_toolbar_button(".delete-button.btn-danger")
        else:
            self._click_toolbar_button(".trash-button")
        time.sleep(1)
        self._confirm_dialog()
        time.sleep(1)
        self._log.info(f"文件{action_label}成功: {info['name']}")
        self._ensure_main_content()
        return True

    @retry_on_failure(max_retries=3, log_label="重命名文件")
    def rename_file(self, old_name, new_name):
        """
        重命名文件。

        Args:
            old_name: 原文件名（含路径，如 "logs/file.log"）
            new_name: 新文件名

        Returns:
            bool: 重命名是否成功
        """
        self._log.info(f">>> 重命名文件: {old_name} -> {new_name}")

        # 解析路径
        if "/" in old_name or "\\" in old_name:
            parts = old_name.replace("\\", "/").rsplit("/", 1)
            dir_path, file_name = parts[0], parts[1]
        else:
            dir_path, file_name = "", old_name

        # 先导航到文件所在目录
        if dir_path:
            if not self._navigate_to_tree(path=dir_path):
                return False
        else:
            if not self._navigate_to_research():
                return False
            self._switch_to_files_tab()

        if not self._wait_for_file_list(timeout=15):
            self._log.error("文件列表加载失败")
            return False

        # 查找并点击文件打开编辑器
        row, info = self._select_file(file_name)
        if not row:
            self._log.error(f"未找到文件: {file_name}")
            return False

        self._log.info(f"找到文件: {info['name']}，在编辑器中重命名为 {new_name}")
        try:
            # 直接导航到编辑器页面
            handles_before = set(self.page.context.pages)
            href = info.get('href', '')
            if '/notebooks/' in href:
                edit_url = "https://www.joinquant.com" + href.replace('/notebooks/', '/edit/')
            elif '/files/' in href:
                edit_url = "https://www.joinquant.com" + href.replace('/files/', '/edit/')
            else:
                edit_url = "https://www.joinquant.com" + href if href.startswith('/') else href
            self._log.debug(f"直接导航到编辑器: {edit_url}")
            self.page.goto(edit_url)
            time.sleep(3)

            # 检测编辑器是在新标签页还是同标签页打开
            new_pages = [p for p in self.page.context.pages if p not in handles_before]
            if new_pages:
                self.page = new_pages[0]
                try:
                    self.page.close()
                except:
                    pass
                if self.page.context.pages:
                    self.page = self.page.context.pages[0]
            else:
                # 同标签页，等待编辑器加载
                deadline = time.time() + 10
                while time.time() < deadline:
                    page_url = self.page.url
                    if '/edit/' in page_url or 'url=' in page_url:
                        break
                    if self._fr_evaluate("() => !!document.querySelector('.CodeMirror') || !!document.querySelector('textarea')"):
                        break
                    time.sleep(0.5)
                self._log.debug(f"编辑器加载: page_url={self.page.url[:60]}")

            # 尝试切换到 research iframe
            try:
                self._switch_to_research_iframe()
            except:
                pass
            time.sleep(2)

            # 在编辑器里重命名
            renamed = self._rename_in_editor(new_name)
            if renamed:
                self._log.info(f"编辑器中重命名成功: {new_name}")
                self._ensure_main_content()
                return True
            else:
                self._log.warning("编辑器中重命名失败")
                self._ensure_main_content()
                return False
        except Exception as e:
            self._log.warning(f"重命名失败: {e}")
            self._ensure_main_content()
            return False

    def delete_files(self, names, permanent=False):
        """
        批量删除文件，支持文件名和通配符模式混合。

        Args:
            names: 文件名或模式列表，如 ["file.txt", "*.log", "test*"]
            permanent: True=永久删除, False=移入回收站

        Returns:
            dict: {"deleted": N, "failed": M, "details": [...]}
        """
        action_label = "永久删除" if permanent else "移入回收站"
        self._log.info(f">>> 批量删除文件: {names} ({action_label})")

        # 先导航到研究环境
        if not self._navigate_to_research():
            return {"deleted": 0, "failed": len(names), "details": []}
        self._switch_to_files_tab()
        if not self._wait_for_file_list(timeout=15):
            self._log.error("文件列表加载失败")
            return {"deleted": 0, "failed": len(names), "details": []}

        # 解析所有要删除的文件名（含通配符展开）
        all_rows = []
        all_info = []
        for name in names:
            if any(c in name for c in "*?"):
                # 通配符模式
                matched = self._select_files_by_pattern(name)
                if not matched:
                    self._log.error(f"没有文件匹配模式: {name}")
                    raise ValueError(f"没有文件匹配模式: {name}")
                for m in matched:
                    if m["name"] not in [i["name"] for i in all_info]:
                        all_rows.append(m["row"])
                        all_info.append(m)
            else:
                # 精确文件名
                row, info = self._select_file(name)
                if row and info["name"] not in [i["name"] for i in all_info]:
                    all_rows.append(row)
                    all_info.append(info)

        if not all_rows:
            self._log.error("没有要删除的文件")
            return {"deleted": 0, "failed": 0, "details": []}

        # 批量勾选（不清除已有勾选）
        for row in all_rows:
            try:
                checkbox = row.locator('input[type="checkbox"]')
                if not checkbox.is_checked():
                    checkbox.click()
                    time.sleep(0.3)
            except Exception as e:
                self._log.warning(f"勾选失败: {e}")

        time.sleep(0.5)

        # 点击删除按钮
        if permanent:
            self._click_toolbar_button(".delete-button.btn-danger")
        else:
            self._click_toolbar_button(".trash-button")
        time.sleep(1)

        self._confirm_dialog()
        time.sleep(1)

        self._log.info(f"批量删除完成: 成功 {len(all_info)} 个文件")
        self._ensure_main_content()
        return {"deleted": len(all_info), "failed": 0, "details": all_info}

    # ========== 下载文件 ==========

    @retry_on_failure(max_retries=3, log_label="下载文件")
    def download_file(self, name, save_dir=None):
        self._log.info(f">>> 下载文件: {name}")
        if save_dir is None:
            save_dir = os.path.join(os.getcwd(), "downloads")
        os.makedirs(save_dir, exist_ok=True)

        if "/" in name or "\\" in name:
            parts = name.replace("\\", "/").rsplit("/", 1)
            dir_path, file_name = parts[0], parts[1]
        else:
            dir_path, file_name = "", name

        if not self._navigate_to_research():
            return None

        user_id = self._get_user_id()
        if not user_id:
            self._log.error("无法获取用户 ID")
            return None

        file_api_path = f"/user/{user_id}/files/{dir_path}/{file_name}" if dir_path else f"/user/{user_id}/files/{file_name}"
        files_url = f"https://www.joinquant.com{file_api_path}"
        self._log.info(f"尝试直接下载: {files_url}")

        file_content = self.page.evaluate("url => { var xhr = new XMLHttpRequest(); xhr.open('GET', url, false); xhr.send(); return xhr.status === 200 ? xhr.responseText : null; }", files_url)

        if file_content is not None:
            save_path = os.path.join(save_dir, file_name)
            with open(save_path, "w", encoding="utf-8") as f:
                f.write(file_content)
            self._log.info(f"文件下载成功: {save_path} ({len(file_content)} 字节)")
            return save_path

        self._log.info("/files/ 端点失败，尝试编辑器方式...")
        if dir_path and not self._navigate_to_tree(path=dir_path):
            self._log.error("无法进入目录: " + dir_path)
            return None
        if not dir_path:
            self._switch_to_files_tab()
        if not self._wait_for_file_list(timeout=15):
            return None

        row, info = self._find_file_row(file_name)
        if not row:
            self._log.error(f"未找到文件: {file_name}")
            self._ensure_main_content()
            return None

        file_name = info["name"]
        try:
            link = row.locator("a.item_link")
            href = link.get_attribute("href")
            edit_path = href.split("joinquant.com", 1)[-1]
            wrapped_url = "https://www.joinquant.com/research?target=research&url=" + edit_path
            self._log.info(f"打开编辑页: {wrapped_url}")
            self._ensure_main_content()
            self.page.goto(wrapped_url)
            time.sleep(5)
            try:
                self.page.wait_for_selector("#research", timeout=5000)
                self._switch_to_research_iframe()
                time.sleep(1)
            except Exception:
                pass

            file_content = self._fr_evaluate("""
                var cmEl = document.querySelector('.CodeMirror');
                if (cmEl && cmEl.CodeMirror) {
                    var cm = cmEl.CodeMirror;
                    if (cm.getValue) cm.getValue();
                    else if (cm.doc && cm.doc.getValue) cm.doc.getValue();
                }
                else if (typeof IPython !== 'undefined' && IPython.editor && IPython.editor.codemirror)
                    IPython.editor.codemirror.getValue();
                else if (typeof IPython !== 'undefined' && IPython.notebook)
                    JSON.stringify(IPython.notebook.toJSON());
                else {
                    var lines = document.querySelector('.CodeMirror-lines');
                    if (lines) lines.innerText;
                }
            """)
            if file_content is not None:
                save_path = os.path.join(save_dir, file_name)
                with open(save_path, "w", encoding="utf-8") as f:
                    f.write(file_content)
                self._log.info(f"文件下载成功(编辑器): {save_path} ({len(file_content)} 字节)")
                return save_path
            self._log.warning("无法从编辑器读取内容")
        except Exception as e:
            self._log.warning(f"下载失败: {e}")
        self._ensure_main_content()
        return None

    # ========== 上传文件 ==========

    # ========== 文件更新（核心写入逻辑）============

    def _write_to_editor(self, file_content):
        """写入编辑器并保存，支持多种编辑器类型

        返回格式：'saved:长度' 或 'verify_failed:位置' 或 'no_editor'
        """
        import json
        content_str = json.dumps(file_content, ensure_ascii=False)
        script = """
(function() {
    var content = """ + content_str + """;

    // 获取当前文件路径
    var currentPath = window.location.pathname;
    var filePath = currentPath;

    // ========== 辅助函数：同步等待 ==========
    function syncWait(ms) {
        var start = Date.now();
        while (Date.now() - start < ms) {}
    }

    // ========== 辅助函数：触发保存并等待 ==========
    function triggerSaveAndWait(checkFn) {
        // 方法1：尝试全局保存函数
        if (typeof window.save === 'function') {
            window.save();
            syncWait(500);
            if (checkFn()) return true;
        }
        if (typeof window.save_file === 'function') {
            window.save_file();
            syncWait(500);
            if (checkFn()) return true;
        }
        if (typeof window.saveDocument === 'function') {
            window.saveDocument();
            syncWait(500);
            if (checkFn()) return true;
        }

        // 方法2：点击保存按钮
        var btns = document.querySelectorAll('button');
        for (var i = 0; i < btns.length; i++) {
            var b = btns[i];
            var t = (b.textContent || '').trim();
            var title = (b.title || b.getAttribute('aria-label') || '').trim();
            if (t === '保存' || t === 'Save' || t.includes('保存') || t.includes('Save') ||
                title === '保存' || title === 'Save' || title.includes('保存') || title.includes('Save')) {
                b.click();
                syncWait(500);
                if (checkFn()) return true;
            }
        }

        // 方法2.5：文件菜单 → 保存
        var menuBtn = null;
        var allLinks = document.querySelectorAll('a, button');
        for (var i = 0; i < allLinks.length; i++) {
            var el = allLinks[i];
            var t = (el.textContent || '').trim();
            if (t === '文件' || t === 'File') {
                menuBtn = el;
                break;
            }
        }
        if (menuBtn) {
            menuBtn.click();
            syncWait(500);
            // 在展开的菜单中找保存选项
            var menuItems = document.querySelectorAll('a, button, [role="menuitem"]');
            for (var i = 0; i < menuItems.length; i++) {
                var mi = menuItems[i];
                var t = (mi.textContent || '').trim();
                if (t === '保存' || t === 'Save' || t.includes('保存') || t.includes('Save')) {
                    mi.click();
                    syncWait(500);
                    if (checkFn()) return true;
                }
            }
        }

        // 方法3：Ctrl+S / Cmd+S
        var evt = new KeyboardEvent('keydown', {
            key: 's', code: 'KeyS',
            ctrlKey: true, metaKey: true,
            bubbles: true, cancelable: true
        });
        document.body.dispatchEvent(evt);
        syncWait(500);
        if (checkFn()) return true;

        return checkFn();
    }

    // ========== 方法1：CodeMirror 编辑器 ==========
    var cm = null;
    var attempts = 0;
    while (!cm && attempts < 20) {
        var cmEl = document.querySelector('.CodeMirror');
        if (cmEl && cmEl.CodeMirror) {
            cm = cmEl.CodeMirror;
            break;
        }
        if (typeof IPython !== 'undefined' && IPython.editor && IPython.editor.codemirror) {
            cm = IPython.editor.codemirror;
            break;
        }
        attempts++;
        if (attempts < 20) syncWait(100);
    }

    if (cm) {
        // 写入内容
        cm.setValue(content);
        syncWait(200);

        var written = cm.getValue();
        if (written !== content) {
            cm.setValue(content);
            written = cm.getValue();
            if (written !== content) {
                return 'verify_failed:write';
            }
        }

        // 触发保存并等待完成
        var saved = triggerSaveAndWait(function() {
            return cm.getValue() === content;
        });

        if (!saved) {
            return 'verify_failed:cm_save';
        }
        return 'saved:' + content.length;
    }

    // ========== 方法2：textarea 编辑器 ==========
    var ta = document.querySelector('textarea');
    if (ta) {
        // 使用 native setter 确保值被设置
        var nativeSetter = Object.getOwnPropertyDescriptor(
            window.HTMLTextAreaElement.prototype, 'value').set;
        nativeSetter.call(ta, content);
        ta.dispatchEvent(new Event('input', {bubbles: true, cancelable: true}));
        syncWait(200);

        if (ta.value !== content) {
            return 'verify_failed:ta_write';
        }

        // 提取 user_id 和 filename
        var userMatch = filePath.match(/\\/user\\/(\\d+)/);
        var userId = userMatch ? userMatch[1] : '';
        var filename = filePath.split('/').pop();

        // 尝试聚宽的保存 API
        var saved = false;

        // 方式A：POST 到 /user/{user_id}/edit/{filename}
        if (userId && filename) {
            try {
                var saveUrl = 'https://www.joinquant.com/user/' + userId + '/edit/' + filename;
                var xhr = new XMLHttpRequest();
                xhr.open('POST', saveUrl, false);
                xhr.setRequestHeader('Content-Type', 'text/plain');
                xhr.send(content);
                if (xhr.status === 200 || xhr.status === 0) {
                    saved = true;
                }
            } catch(e) {}
        }

        // 方式B：触发 UI 保存
        if (!saved) {
            saved = triggerSaveAndWait(function() {
                return ta.value === content;
            });
        }

        if (!saved) {
            return 'verify_failed:ta_save';
        }
        return 'saved_ta:' + content.length;
    }

    return 'no_editor';
})();
        """
        # 调试：检查当前页面有什么编辑器
        try:
            debug = self._fr_evaluate("""
                (function() {
                    var result = {
                        url: window.location.href,
                        hasCM: !!document.querySelector('.CodeMirror'),
                        hasTA: !!document.querySelector('textarea'),
                        taValue: document.querySelector('textarea') ? document.querySelector('textarea').value.substring(0, 50) : null,
                        hasBody: !!document.body,
                        bodyLen: document.body ? document.body.innerHTML.length : 0
                    };
                    return result;
                })()
            """)
            self._log.info(f"编辑器检测: url={debug['url'][:60] if debug['url'] else 'None'}, hasCM={debug['hasCM']}, hasTA={debug['hasTA']}, hasBody={debug['hasBody']}, bodyLen={debug['bodyLen']}")
        except Exception as e:
            self._log.warning(f"编辑器检测失败: {e}")

        return self._fr_evaluate(script)

    @retry_on_failure(max_retries=3, log_label="打开并写入文件")
    def _open_and_write(self, target_name, file_content):
        """导航到文件列表 → 找到文件 → 打开 → 写入内容 → 保存"""
        if not self._navigate_to_research():
            return False
        self._switch_to_files_tab()
        time.sleep(2)
        if not self._wait_for_file_list(timeout=15):
            return False

        row, info = self._find_file_row(target_name)
        if not row:
            self._log.warning(f"文件不存在: {target_name}，无法写入")
            return False

        # 获取 user_id 用于构造编辑器 URL
        user_id = self._get_user_id()
        if not user_id:
            self._log.error("无法获取用户 ID")
            return False

        # 使用列表中的实际文件名（含正确扩展名）
        editor_filename = info["name"]

        # 构造编辑器 URL 并直接导航
        # 编辑器 URL 格式: https://www.joinquant.com/research?target=research&url=/user/{user_id}/edit/{filename}
        editor_url = f"https://www.joinquant.com/research?target=research&url=/user/{user_id}/edit/{editor_filename}"
        self._log.info(f"直接导航到编辑器: {editor_url[:80]}")

        self._ensure_main_content()
        self.page.goto(editor_url)
        time.sleep(5)

        # 等待编辑器加载
        try:
            self.page.wait_for_selector("#research", timeout=10000)
        except Exception as e:
            self._log.error(f"编辑器页面加载失败（#research iframe 未找到）: {e}")
            return False

        if not self._switch_to_research_iframe():
            self._log.error("切换到 research iframe 失败")
            return False

        time.sleep(3)

        time.sleep(2)

        # 写入并保存
        save_result = self._write_to_editor(file_content)
        self._log.info(f"写入结果: {save_result}")

        # 检查保存结果
        if not save_result or save_result == 'no_editor':
            self._log.error(f"编辑器写入失败: {save_result}")
        elif save_result.startswith('verify_failed'):
            self._log.error(f"保存验证失败: {save_result}")
        elif save_result.startswith('saved'):
            self._log.info(f"保存成功: {save_result}")

        # 关闭编辑器标签页前额外等待，确保服务器完全同步
        time.sleep(2)

        return save_result and save_result.startswith('saved')

    # ========== 更新文件内容（幂等操作）============

    @retry_on_failure(max_retries=3, log_label="更新文件内容")
    def update_file(self, target_name, file_content):
        """
        更新研究环境中已有文件的内容（幂等操作）。

        文件不存在时返回 False，不会自动创建。

        Args:
            target_name: 文件名
            file_content: 文件内容

        Returns:
            bool: 更新是否成功
        """
        self._log.info(f">>> 更新文件: {target_name}")
        result = self._open_and_write(target_name, file_content)
        if result:
            self._log.info(f"文件更新成功: {target_name}")
        return result

    # ========== 上传文件 ==========

    def _file_exists(self, target_name):
        """检查文件是否已存在于研究环境"""
        if not self._navigate_to_research():
            return False
        self._switch_to_files_tab()
        if not self._wait_for_file_list(timeout=10):
            return False
        row, _ = self._find_file_row(target_name)
        return row is not None

    def upload_file(self, local_path, target_name=None):
        """
        上传本地文件到研究环境。

        策略：文件存在则直接更新内容；文件不存在则创建后写入。
        全程不依赖 delete+create 链路，避免误删和对话框问题。

        Args:
            local_path: 本地文件路径
            target_name: 目标文件名（默认使用原文件名）

        Returns:
            dict: {"name": ...} 或 None
        """
        self._log.info(f">>> 上传文件: {local_path}")

        if not os.path.exists(local_path):
            self._log.error(f"本地文件不存在: {local_path}")
            return None

        if target_name is None:
            target_name = os.path.basename(local_path)

        try:
            with open(local_path, "r", encoding="utf-8") as f:
                file_content = f.read()
        except UnicodeDecodeError:
            self._log.error("二进制文件暂不支持")
            return None

        ext = os.path.splitext(target_name)[1].lower()
        file_type = "notebook" if ext == ".ipynb" else "text"

        # 策略：文件存在则更新内容；不存在则创建
        if self._file_exists(target_name):
            self._log.info(f"文件已存在，直接更新内容: {target_name}")
            if self.update_file(target_name, file_content):
                self._log.info(f"文件上传完成（更新）: {target_name}")
                return {"name": target_name}
            # 更新失败，尝试创建新文件
            self._log.warning(f"更新失败，尝试创建新文件: {target_name}")

        # 文件不存在，创建后写入
        create_result = self.create_file(target_name, file_type)
        if not create_result:
            self._log.error(f"文件创建失败: {target_name}")
            return None

        # 写入内容
        time.sleep(3)
        if self.update_file(target_name, file_content):
            self._log.info(f"文件上传完成（创建+写入）: {target_name}")
            return {"name": target_name}

        self._log.warning(f"文件创建成功但内容写入可能未保存，请手动检查: {target_name}")
        return {"name": target_name}

    # ========== 辅助方法 ==========

    @retry_on_failure(max_retries=3, log_label="确认对话框")
    def _confirm_dialog(self):
        """处理确认对话框（alert + 模态框），支持中英文按钮"""
        try:
            self.page.locator("#research").wait_for(timeout=3000)
            self._switch_to_research_iframe()
        except Exception:
            pass

        # 按优先级查找确认按钮：红色危险按钮 > "确定" > "删除" > "Yes" > "OK"
        try:
            confirm_btn = self._fr().locator("xpath=//button[contains(@class,'btn-danger') and contains(@class,'btn-sm')]").first
            confirm_btn.click()
            self._log.info("确认对话框已处理（btn-danger）")
            return True
        except Exception:
            pass

        for text in ["确定", "删除", "Yes", "OK", "确认"]:
            try:
                confirm_btn = self._fr().locator(f"xpath=//button[contains(text(),'{text}')]").first
                confirm_btn.click()
                self._log.info(f"确认对话框已处理 ({text})")
                return True
            except Exception:
                continue