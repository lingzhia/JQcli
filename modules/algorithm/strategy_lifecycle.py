"""
modules.algorithm.strategy_lifecycle - 策略生命周期（CRUD）

负责：list / create / open / rename / delete / delete_strategies / get_strategy_code
"""

import re
import time

from modules.algorithm._base import BasePage


class StrategyLifecycle(BasePage):
    """策略 CRUD + 列表"""

    STRATEGY_LIST_URL = "https://www.joinquant.com/algorithm/index/list"

    def list_strategies(self):
        """列出所有策略（包括文件夹内的策略）

        Returns:
            list: 策略列表，每个元素为 dict，包含 name/type/modified/algorithmId/folder
        """
        self._log.info(">>> 开始列出策略列表")

        self.page.goto(self.STRATEGY_LIST_URL)
        time.sleep(3)

        folders = self._get_folders()
        self._log.info(f"找到 {len(folders)} 个文件夹: {[f['name'] for f in folders]}")

        strategies = []

        root_strategies = self._parse_strategy_table_with_pagination(folder="")
        strategies.extend(root_strategies)

        for folder in folders:
            self._log.info(f">>> 获取文件夹内的策略: {folder['name']}")
            self.page.goto(folder["url"])
            time.sleep(3)
            folder_strategies = self._parse_strategy_table_with_pagination(folder=folder["name"])
            for s in folder_strategies:
                s["folder"] = folder["name"]
            strategies.extend(folder_strategies)

        self._log.info(f"策略列表获取完成，共 {len(strategies)} 个")
        return strategies

    def _get_folders(self):
        """获取页面中所有文件夹，返回 [{name, url}]"""
        folders = []
        try:
            rows = self.page.locator("tr.algorithm_list").all()
            for row in rows:
                try:
                    cells = row.locator("td").all()
                    if len(cells) < 2:
                        continue
                    cell1_html = cells[1].get_attribute("innerHTML") or ""
                    if 'fId=' in cell1_html and 'file.png' in cell1_html:
                        links = cells[1].locator("a[href*='algorithmId=']").all()
                        if links:
                            continue
                        name_el = cells[1].locator("span.file_name")
                        name = name_el.text_content().strip()
                        link_el = cells[1].locator("a[href*='fId=']")
                        folder_url = link_el.get_attribute("href")
                        folders.append({"name": name, "url": folder_url})
                except Exception:
                    continue
        except Exception as e:
            self._log.warning(f"获取文件夹列表失败: {e}")
        return folders

    def _parse_strategy_table(self, folder=""):
        """解析当前页面的策略表格，返回策略列表"""
        strategies = []
        try:
            table = self.page.locator("table")
            rows = table.locator("tr").all()

            for row in rows[1:]:
                cells = row.locator("td").all()
                if len(cells) < 5:
                    continue

                name_cell = cells[1]
                links = name_cell.locator("a[href*='algorithmId=']").all()
                if not links:
                    continue

                link = links[0]
                name = link.text_content().strip()
                href = link.get_attribute("href")

                algorithm_id = None
                if "algorithmId=" in href:
                    m = re.search(r"algorithmId=([^&]+)", href)
                    if m:
                        algorithm_id = m.group(1)

                strategy_type = cells[2].text_content().strip()
                modified = cells[3].text_content().strip()

                strategies.append({
                    "name": name,
                    "type": strategy_type,
                    "modified": modified,
                    "algorithmId": algorithm_id,
                    "url": href,
                    "folder": folder,
                })

        except Exception as e:
            self._log.error(f"解析策略列表失败: {e}")

        return strategies

    def _parse_strategy_table_with_pagination(self, folder=""):
        """解析策略表格（包含分页处理）"""
        strategies = []
        page = 1
        max_pages = 20

        while page <= max_pages:
            page_strategies = self._parse_strategy_table(folder=folder)
            if not page_strategies:
                break
            for s in page_strategies:
                s["page"] = page
            strategies.extend(page_strategies)
            self._log.info(f"第 {page} 页获取到 {len(page_strategies)} 个策略，当前累计 {len(strategies)} 个")

            try:
                next_link = None
                next_selectors = [
                    "ul.pagination li a:has-text('›')",
                    "ul.pagination li a:has-text('»')",
                    "ul.pagination li a:has-text('下一页')",
                    "ul.pagination li:last-child a",
                    ".pagination li a[aria-label='下一页']",
                ]
                for sel in next_selectors:
                    try:
                        links = self.page.locator(sel).all()
                        for link in links:
                            parent = link.locator("..")
                            parent_class = parent.get_attribute("class") or ""
                            if "disabled" not in parent_class and "active" not in parent_class:
                                next_link = link
                                self._log.debug(f"找到下一页按钮 (selector={sel})")
                                break
                    except Exception:
                        continue
                    if next_link:
                        break

                if not next_link or not next_link.count():
                    self._log.info("无下一页按钮，停止翻页")
                    break

                self._log.debug(f"点击下一页按钮，进入第 {page + 1} 页")
                next_link.click()
                time.sleep(2)
            except Exception as e:
                self._log.debug(f"翻页异常: {e}，停止翻页")
                break

            page += 1

        if page > 1:
            self._log.info(f"策略列表获取完成，共 {len(strategies)} 个（翻过 {page - 1} 页）")
        return strategies

    def print_strategies(self, strategies=None):
        """打印策略列表到控制台"""
        if strategies is None:
            strategies = self.list_strategies()

        if not strategies:
            print("没有策略或获取失败")
            return

        print(f"{'名称':<40} {'分类':<10} {'文件夹':<15} {'最后修改时间':<20} {'AlgorithmId'}")
        print("-" * 110)
        for s in strategies:
            folder = s.get("folder", "")
            print(f"{s['name']:<40} {s['type']:<10} {folder:<15} {s['modified']:<20} {s['algorithmId']}")

    def create_strategy(self, name, strategy_type="empty"):
        """创建新策略。

        Args:
            name: 策略名称
            strategy_type: stock/future/margin/multi_factor/portfolio/empty

        Returns:
            dict: 包含 algorithmId 和 url 的字典，创建失败返回 None
        """
        self._log.info(f">>> 创建新策略: {name} (类型: {strategy_type})")

        type_map = {
            "stock": "stock",
            "future": "future",
            "futures": "future",
            "margin": "margin",
            "multi_factor": "factor",
            "multi-factor": "factor",
            "portfolio": "portfolio",
            "empty": "empty",
        }
        jq_type = type_map.get(strategy_type.lower(), "empty")

        create_url = f"https://www.joinquant.com/algorithm/index/new?restore=0&type={jq_type}&baseCapital=100000"
        self.page.goto(create_url)
        time.sleep(5)

        self._close_dialog()
        time.sleep(1)

        try:
            self.page.evaluate("document.querySelector('h2.algo-title').click()")
            time.sleep(1)

            title_input = self.page.locator("#title-box")
            title_input.fill(name)
            time.sleep(0.5)
            title_input.press("Tab")
            time.sleep(1)

            h2_text = self.page.evaluate("document.querySelector('h2.algo-title').textContent")
            if name not in h2_text:
                self._log.warning(f"策略名称可能未更新，当前显示: {h2_text}")

            algo_id_input = self.page.locator("#algorithmId")
            algorithm_id = algo_id_input.get_attribute("value")

            save_btn = self.page.locator("#algo-save-button")
            save_btn.click()
            time.sleep(3)

            url = f"https://www.joinquant.com/algorithm/index/edit?algorithmId={algorithm_id}"
            self._log.info(f"策略创建成功: algorithmId={algorithm_id}")

            return {"algorithmId": algorithm_id, "url": url}

        except Exception as e:
            self._log.error(f"创建策略失败: {e}")
            return None

    def open_strategy(self, name, auto_create=False):
        """打开指定名称的策略。

        Args:
            name: 策略名称（精确匹配）
            auto_create: 策略不存在时是否自动创建

        Returns:
            dict: 包含 algorithmId 和 url，找不到返回 None
        """
        self._log.info(f">>> 打开策略: {name}")

        strategies = self.list_strategies()

        matched = None
        for s in strategies:
            if name == s["name"]:
                matched = s
                break

        is_newly_created = False

        if not matched:
            if auto_create:
                self._log.info(f"策略 '{name}' 不存在，将自动创建")
                create_result = self.create_strategy(name, "empty")
                if not create_result:
                    self._log.error("策略创建失败")
                    return None
                matched = {
                    "name": name,
                    "algorithmId": create_result["algorithmId"],
                }
                is_newly_created = True
            else:
                self._log.error(f"未找到名称为「{name}」的策略")
                return None

        self._log.info(f"找到策略: {matched['name']} (algorithmId: {matched['algorithmId']})")

        if not is_newly_created:
            edit_url = f"https://www.joinquant.com/algorithm/index/edit?algorithmId={matched['algorithmId']}&backtest=0"
            self.page.goto(edit_url)
            time.sleep(4)

        self._close_dialog()

        self._log.info(f"已打开策略: {matched['name']}")
        return matched

    def rename_strategy(self, strategy_name, new_name):
        """重命名指定策略"""
        self._log.info(f">>> 重命名策略: {strategy_name} -> {new_name}")

        matched = self.open_strategy(strategy_name)
        if not matched:
            return False

        time.sleep(2)

        try:
            self.page.evaluate("document.querySelector('h2.algo-title').click()")
            time.sleep(1)

            title_input = self.page.locator("#title-box")
            title_input.fill(new_name)
            time.sleep(0.5)
            title_input.press("Tab")
            time.sleep(1)

            h2_text = self.page.evaluate("document.querySelector('h2.algo-title').textContent")
            if new_name not in h2_text:
                self._log.warning(f"策略名称可能未更新，当前显示: {h2_text}")

            save_btn = self.page.locator("#algo-save-button")
            save_btn.click()
            time.sleep(3)
            self._log.info(f"策略重命名成功: {new_name}")
            return True

        except Exception as e:
            self._log.error(f"重命名失败: {e}")
            return False

    def delete_strategy(self, name):
        """删除指定策略"""
        self._log.info(f">>> 删除策略: {name}")

        strategies = self.list_strategies()
        matched = None
        for s in strategies:
            if name in s["name"]:
                matched = s
                break

        if not matched:
            self._log.error(f"未找到名称包含「{name}」的策略")
            return False

        self._log.info(f"找到策略: {matched['name']} (algorithmId: {matched['algorithmId']})")

        strategy_page = matched.get("page", 1)
        if strategy_page > 1:
            list_url = f"{self.STRATEGY_LIST_URL}?page={strategy_page}"
        else:
            list_url = self.STRATEGY_LIST_URL
        self.page.goto(list_url)
        time.sleep(2)

        try:
            self.page.evaluate(f"""
                () => {{
                    const rows = document.querySelectorAll("tr.algorithm_list");
                    for (const row of rows) {{
                        const cells = row.querySelectorAll("td");
                        if (cells.length >= 2) {{
                            const nameCell = cells[1];
                            if (nameCell.textContent.includes("{matched['name']}")) {{
                                const checkbox = row.querySelector("td:first-child input[type=checkbox]");
                                if (checkbox) checkbox.click();
                                return;
                            }}
                        }}
                    }}
                }}
            """)
            time.sleep(0.5)

            del_btn = self.page.locator("#del-algorithm")
            del_btn.click()
            time.sleep(1)

            confirm_btn = self.page.locator(".modal.bootstrap-dialog .btn-primary")
            confirm_btn.click()
            time.sleep(2)

            self._log.info(f"策略删除成功: {matched['name']}")
            return True

        except Exception as e:
            self._log.error(f"删除策略失败: {e}")
            return False

    def delete_strategies(self, names):
        """批量删除策略"""
        self._log.info(f">>> 批量删除策略: {names}")

        strategies = self.list_strategies()
        matched_strategies = []

        for name in names:
            for s in strategies:
                if name in s["name"]:
                    matched_strategies.append(s)
                    break

        if not matched_strategies:
            self._log.error(f"未找到匹配的策略: {names}")
            return {"success": [], "failed": names}

        self._log.info(f"找到 {len(matched_strategies)} 个策略待删除")

        self.page.goto(self.STRATEGY_LIST_URL)
        time.sleep(2)

        result = {"success": [], "failed": []}

        for s in matched_strategies:
            try:
                name_cell = self.page.locator(
                    f"xpath=//td[.//a[contains(text(),\"{s['name']}\")]]"
                )
                row = name_cell.locator("xpath=./ancestor::tr")
                checkbox = row.locator("td:first-child input[type='checkbox']")
                checkbox.click()
                time.sleep(0.3)
                self._log.info(f"已选中策略: {s['name']}")
            except Exception as e:
                self._log.error(f"选中策略失败: {s['name']}, {e}")
                result["failed"].append(s["name"])

        if result["failed"]:
            self._log.warning("部分策略选中失败，改为逐个删除")
            self.page.goto(self.STRATEGY_LIST_URL)
            time.sleep(2)
            for s in matched_strategies:
                if s["name"] in result["failed"]:
                    if self._delete_single_strategy(s["name"]):
                        result["success"].append(s["name"])
                        result["failed"].remove(s["name"])
        else:
            try:
                del_btn = self.page.locator("#del-algorithm")
                del_btn.click()
                time.sleep(1)

                confirm_btn = self.page.locator(".modal.bootstrap-dialog .btn-primary")
                confirm_btn.click()
                time.sleep(2)

                self._log.info(f"批量删除成功: {len(matched_strategies)} 个策略")
                result["success"] = [s["name"] for s in matched_strategies]
            except Exception as e:
                self._log.error(f"批量删除失败，改为逐个删除: {e}")
                self.page.goto(self.STRATEGY_LIST_URL)
                time.sleep(2)
                for s in matched_strategies:
                    if self._delete_single_strategy(s["name"]):
                        result["success"].append(s["name"])
                        if s["name"] in result["failed"]:
                            result["failed"].remove(s["name"])

        return result

    def _delete_single_strategy(self, name):
        """内部方法：删除单个策略（不重新获取列表）"""
        try:
            name_cell = self.page.locator(
                f"xpath=//td[.//a[contains(text(),\"{name}\")]]"
            )
            row = name_cell.locator("xpath=./ancestor::tr")
            checkbox = row.locator("td:first-child input[type='checkbox']")
            checkbox.click()
            time.sleep(0.3)

            del_btn = self.page.locator("#del-algorithm")
            del_btn.click()
            time.sleep(1)

            confirm_btn = self.page.locator(".modal.bootstrap-dialog .btn-primary")
            confirm_btn.click()
            time.sleep(2)

            self._log.info(f"策略删除成功: {name}")
            return True
        except Exception as e:
            self._log.error(f"删除策略失败: {name}, {e}")
            return False

    def get_strategy_code(self, strategy_name):
        """从平台获取策略代码"""
        matched = self.open_strategy(strategy_name)
        if not matched:
            return None
        time.sleep(2)
        try:
            code = self.page.evaluate("""
                () => {
                    var editor = document.querySelector('.ace_editor');
                    if (editor && editor.env && editor.env.editor) {
                        return editor.env.editor.getValue();
                    }
                    return null;
                }
            """)
            if code:
                self._log.info(f"成功获取策略代码: {matched['name']} ({len(code)} 字符)")
            else:
                self._log.error("无法从编辑器获取代码内容")
            return code
        except Exception as e:
            self._log.error(f"获取策略代码失败: {e}")
            return None
