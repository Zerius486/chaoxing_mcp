"""Async read-only Chaoxing client facade."""

import json
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit, urlunsplit

import httpx

from .config import Settings
from .downloader import download_resource
from .errors import (
    AMBIGUOUS_COURSE,
    COURSE_NOT_FOUND,
    INVALID_INPUT,
    PARSE_FAILED,
    UNSAFE_OPERATION,
    ChaoxingAuthError,
    ChaoxingError,
)
from .exporter import export_quizzes_to_file, filter_wrong_quizzes
from .font_decoder import FontDecoder
from .parsers.assignments import parse_assignments_list
from .parsers.chapters import (
    parse_card_count,
    parse_chapter_cards,
    parse_chapters,
    parse_course_menu,
)
from .parsers.exams import is_safe_exam_review_url, parse_exams_list
from .parsers.materials import is_materials_url, parse_materials, update_query
from .parsers.notices import parse_notices_html, parse_notices_json
from .parsers.parsing import object_url, parse_page
from .parsers.quizzes import parse_quiz_page
from .session import ChaoxingSession

ProgressCallback = Callable[[int, int, str], Awaitable[None]]

_CHINA_TZ = timezone(timedelta(hours=8))


async def _report(
    progress: ProgressCallback | None, current: int, total: int, message: str
) -> None:
    if progress is not None:
        await progress(current, total, message)


class ChaoxingClient:
    """Async read-only Chaoxing client for courses, files, quizzes, assignments, exams, and notices."""

    def __init__(self, settings: Settings, transport=None):
        self.session = ChaoxingSession(settings, transport=transport)
        self.font_decoder = FontDecoder(
            settings.font_table_file, settings.font_ref_file
        )

    @property
    def settings(self) -> Settings:
        return self.session.settings

    @property
    def resources(self) -> dict[str, dict]:
        return self.session.resources

    @property
    def http(self) -> httpx.AsyncClient:
        return self.session.http

    async def aclose(self) -> None:
        await self.session.aclose()

    def validate_url(self, url: str, download: bool = False) -> None:
        self.session.validate_url(url, download=download)

    async def load_cookies(self) -> None:
        await self.session.load_cookies()

    def register(self, item: dict, download: bool = True) -> dict:
        return self.session.register(item, download=download)

    async def get_page(self, url: str) -> tuple[str, str]:
        return await self.session.get_page(url)

    async def list_courses(
        self, keyword: str = "", include_ended: bool = True
    ) -> list[dict]:
        text, _ = await self.get_page(
            "https://mooc1-api.chaoxing.com/mycourse/backclazzdata"
        )
        try:
            data = json.loads(text)
        except ValueError:
            raise ChaoxingError(
                "课程接口未返回 JSON，请检查登录状态。", code=PARSE_FAILED
            ) from None
        if not isinstance(data, dict) or not isinstance(data.get("channelList"), list):
            raise ChaoxingError(
                "课程接口结构变化或登录失效，未获得 channelList。", code=PARSE_FAILED
            )
        courses: list[dict] = []
        for channel in data["channelList"]:
            if not isinstance(channel, dict):
                continue
            content = channel.get("content", {})
            if not isinstance(content, dict):
                continue
            block = content.get("course", {})
            if not isinstance(block, dict):
                continue
            course_data = block.get("data", [])
            if not isinstance(course_data, list):
                continue
            raw_state = content.get("state")
            state = (
                "ended"
                if raw_state == 1
                else ("active" if raw_state == 0 else "")
            )
            raw_role = content.get("roletype")
            role = (
                "teacher"
                if raw_role == 1
                else ("student" if raw_role == 3 else "")
            )
            folder = str(channel.get("cataName") or "")
            for c in course_data:
                if not isinstance(c, dict) or not c.get("id"):
                    continue
                params = {
                    "courseid": str(c["id"]),
                    "clazzid": str(content.get("id", "")),
                    "cpi": str(content.get("cpi", "")),
                    "vc": "1",
                }
                url = str(
                    httpx.URL(
                        "https://mooc1.chaoxing.com/visit/stucoursemiddle",
                        params=params,
                    )
                )
                courses.append(
                    {
                        "name": c.get("name", ""),
                        **params,
                        "url": url,
                        "teacher": str(c.get("teacherfactor") or ""),
                        "schools": str(c.get("schools") or ""),
                        "state": state,
                        "role": role,
                        "folder": folder,
                    }
                )
        self.session.courses_cache = (time.monotonic(), courses)
        result = courses
        if not include_ended:
            result = [c for c in result if c["state"] != "ended"]
        if keyword:
            kw = keyword.casefold()
            result = [
                c
                for c in result
                if kw
                in " ".join(
                    (
                        c["name"],
                        c["teacher"],
                        c["folder"],
                        c["courseid"],
                        c["clazzid"],
                    )
                ).casefold()
            ]
        return result

    async def _get_courses_cached(self) -> list[dict]:
        await self.load_cookies()
        if self.session.courses_cache is not None:
            ts, cached = self.session.courses_cache
            if time.monotonic() - ts < 120.0:
                return cached
        return await self.list_courses()

    async def _resolve_course(self, course_id: str, class_id: str = "") -> dict:
        if not course_id.isdecimal() or (class_id and not class_id.isdecimal()):
            raise ChaoxingError(
                "course_id 和 class_id 必须为课程列表返回的数字 ID。",
                code=INVALID_INPUT,
            )
        courses = [
            c
            for c in await self._get_courses_cached()
            if c["courseid"] == course_id and (not class_id or c["clazzid"] == class_id)
        ]
        if not courses:
            raise ChaoxingError(
                "未找到匹配的课程，请先调用 list_courses 确认 course_id 与 class_id。",
                code=COURSE_NOT_FOUND,
            )
        if len(courses) > 1:
            raise ChaoxingError(
                "存在多个同名课程或教学班，请先 list_courses 并指定正确的 class_id。",
                code=AMBIGUOUS_COURSE,
                details={
                    "candidates": [
                        {
                            "courseid": c["courseid"],
                            "clazzid": c["clazzid"],
                            "name": c["name"],
                            "teacher": c["teacher"],
                            "state": c["state"],
                        }
                        for c in courses
                    ]
                },
            )
        return courses[0]

    @staticmethod
    def _studentstudy_cards_url(url: str) -> str | None:
        parts = urlsplit(url)
        if not re.search(r"/mycourse/studentstudy(?:/|$)", parts.path, re.I):
            return None
        query = {k.lower(): v[0] for k, v in parse_qs(parts.query).items()}
        course_id = query.get("courseid", "")
        class_id = query.get("clazzid") or query.get("classid", "")
        chapter_id = query.get("knowledgeid") or query.get("chapterid", "")
        if not (course_id and class_id and chapter_id):
            return None
        params = {
            "clazzid": class_id,
            "courseid": course_id,
            "knowledgeid": chapter_id,
            "num": query.get("num", "0"),
            "ut": "s",
        }
        for key in ("cpi", "openc"):
            if query.get(key):
                params[key] = query[key]
        base = urlunsplit((parts.scheme, parts.netloc, "/knowledge/cards", "", ""))
        return update_query(base, **params)

    async def inspect_page(self, url: str) -> dict:
        fallback_note = ""
        try:
            text, final_url = await self.get_page(url)
        except ChaoxingError as exc:
            cards_url = self._studentstudy_cards_url(url)
            if not cards_url:
                raise
            try:
                text, final_url = await self.get_page(cards_url)
            except (ChaoxingError, httpx.HTTPStatusError) as sub_exc:
                raise ChaoxingError(
                    "章节学习页及卡片接口均触发浏览器环境校验或无权限，请在浏览器打开该章节完成验证后更新 Cookie。",
                    code=exc.code,
                    retryable=True,
                ) from sub_exc
            fallback_note = "章节学习页触发校验，已自动回退直连 /knowledge/cards 解析；"
        if is_materials_url(final_url):
            materials = parse_materials(text, final_url)
            if materials.pop("recognized"):
                return self._register_materials(materials, final_url)
        parsed = parse_page(text, final_url)
        files, links = [], []
        skipped = 0
        for item in parsed["files"]:
            try:
                files.append(self.register(item))
            except ChaoxingError:
                skipped += 1
        for item in parsed["links"]:
            try:
                self.validate_url(item["url"])
                links.append(item)
            except ChaoxingError:
                skipped += 1
        return {
            "url": final_url,
            "title": parsed["title"],
            "files": files,
            "links": links,
            "skipped_links": skipped,
            "note": (
                f"{fallback_note}仅解析当前页面。可继续 inspect_page 浏览 links 中的目录、分页和 iframe；不执行 JavaScript。"
            ),
        }

    def _register_materials(self, parsed: dict, url: str) -> dict:
        files = []
        for item in parsed["files"]:
            if item["downloadable"]:
                try:
                    item = self.register(item)
                except ChaoxingError as e:
                    item = {**item, "downloadable": False, "url": ""}
                    parsed["warnings"].append(str(e))
            files.append(item)
        links = list(parsed["links"])
        links.extend({"name": f["name"], "url": f["url"]} for f in parsed["folders"])
        if parsed["next_page_url"]:
            links.append({"name": "下一页", "url": parsed["next_page_url"]})
        safe_links = []
        for link in links:
            try:
                self.validate_url(link["url"])
                safe_links.append(link)
            except ChaoxingError:
                pass
        return {
            **parsed,
            "files": files,
            "links": safe_links,
            "url": url,
            "note": "课程资料列表，已解析文件夹导航和分页。folders 可继续浏览，files 的 resource_id 可下载；不执行页面脚本。",
        }

    async def _material_page(self, url: str) -> dict:
        text, final_url = await self.get_page(url)
        parsed = parse_materials(text, final_url)
        if not parsed.pop("recognized"):
            raise ChaoxingError(
                "未识别资料列表（可能仍在加载、无权限或平台结构变化），不能视为空目录。",
                code=PARSE_FAILED,
            )
        return self._register_materials(parsed, final_url)

    def _tag_resource_meta(
        self, files: list[dict], course_name: str, folder_path: str = ""
    ) -> None:
        for item in files:
            rid = item.get("resource_id")
            if rid and rid in self.resources:
                self.resources[rid]["course_name"] = course_name
                if folder_path:
                    self.resources[rid]["folder_path"] = folder_path

    async def _material_root(self, course_id: str, class_id: str) -> dict:
        course = await self._resolve_course(course_id, class_id)
        url = update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist",
            courseid=course_id,
            clazzid=course["clazzid"],
            cpi=course["cpi"],
            ut="s",
            pages=1,
        )
        try:
            page = await self._material_page(url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (404, 405, 500, 502, 503):
                raise
            page = None
        except ChaoxingError as e:
            if not str(e).startswith("未识别资料列表"):
                raise
            page = None
        if page is None:
            home = await self.inspect_page(course["url"])
            entry = next(
                (
                    link["url"]
                    for link in home["links"]
                    if is_materials_url(link["url"])
                ),
                "",
            )
            if not entry:
                raise ChaoxingError("课程主页未发现资料入口。", code=PARSE_FAILED)
            page = await self._material_page(entry)
        self.session.material_base_cache[(course_id, course["clazzid"])] = {
            "url": page["url"],
            "course_id": course_id,
            "class_id": course["clazzid"],
            "course_name": course["name"],
        }
        self._tag_resource_meta(page["files"], course["name"])
        return {
            **page,
            "course_id": course_id,
            "class_id": course["clazzid"],
            "course_name": course["name"],
        }

    async def list_course_materials(
        self,
        course_id: str,
        class_id: str = "",
        folder_id: str = "0",
        folder_enc: str = "",
        page: int = 1,
    ) -> dict:
        if not folder_id.isdecimal() or not 1 <= page <= 10000:
            raise ChaoxingError(
                "folder_id 必须是数字，page 必须在 1～10000 之间。",
                code=INVALID_INPUT,
            )
        if folder_id == "0" and page == 1:
            return await self._material_root(course_id, class_id)

        course = await self._resolve_course(course_id, class_id)
        cached_base = self.session.material_base_cache.get(
            (course_id, course["clazzid"])
        )
        if cached_base is not None and (folder_id == "0" or folder_enc):
            base = cached_base
        else:
            root = await self._material_root(course_id, class_id)
            if folder_id != "0" and not folder_enc:
                folder = next(
                    (f for f in root["folders"] if f["folder_id"] == folder_id), None
                )
                if folder:
                    folder_enc = folder["folder_enc"]
                else:
                    raise ChaoxingError(
                        "子文件夹请提供父目录返回的 folder_id 和 folder_enc，或直接 inspect_page(folder.url)。",
                        code=INVALID_INPUT,
                    )
            base = root

        url = update_query(
            base["url"],
            dataId=folder_id,
            pages=page,
            **({"enc": folder_enc} if folder_enc else {}),
        )
        result = await self._material_page(url)
        self._tag_resource_meta(result["files"], base["course_name"])
        return {
            **result,
            **{k: base[k] for k in ("course_id", "class_id", "course_name")},
        }

    async def find_course_materials(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        max_depth: int = 8,
        max_pages: int = 100,
        include_urls: bool = False,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 0 <= max_depth <= 20 or not 1 <= max_pages <= 500:
            raise ChaoxingError(
                "max_depth 必须为 0～20，max_pages 必须为 1～500。",
                code=INVALID_INPUT,
            )
        root = await self._material_root(course_id, class_id)
        queue = deque([(root["url"], "", 0, root)])
        seen_pages, seen_folders, seen_files = set(), {"0"}, set()
        files, folders, errors, warnings = [], [], [], []
        pages_read, depth_limited = 0, False
        while queue and pages_read < max_pages:
            url, path, depth, cached = queue.popleft()
            pages_read += 1
            await _report(
                progress,
                pages_read,
                max_pages,
                f"正在扫描资料目录：{path or '根目录'}",
            )
            try:
                result = cached if cached is not None else await self._material_page(url)
            except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                message = (
                    str(e)
                    if isinstance(e, ChaoxingError)
                    else (
                        f"HTTP {e.response.status_code}"
                        if isinstance(e, httpx.HTTPStatusError)
                        else "网络请求失败"
                    )
                )
                errors.append({"folder_path": path, "error": message})
                continue
            key = (result["folder_id"], result["page"])
            if key in seen_pages:
                errors.append(
                    {
                        "folder_path": path,
                        "error": "接口重复返回已读取页面，已停止重复遍历。",
                    }
                )
                continue
            seen_pages.add(key)
            warnings.extend(result["warnings"])
            for item in result["files"]:
                file_key = item["data_id"]
                if file_key not in seen_files:
                    seen_files.add(file_key)
                    if keyword.casefold() in (path + "/" + item["filename"]).casefold():
                        self._tag_resource_meta([item], root["course_name"], path)
                        entry = {**item, "folder_path": path}
                        if not include_urls:
                            entry.pop("url", None)
                        files.append(entry)
            for folder in result["folders"]:
                if folder["folder_id"] in seen_folders:
                    continue
                seen_folders.add(folder["folder_id"])
                child_path = path + "/" + folder["name"] if path else folder["name"]
                folders.append({**folder, "folder_path": child_path})
                if depth < max_depth:
                    queue.append((folder["url"], child_path, depth + 1, None))
                else:
                    depth_limited = True
            if result["has_more"]:
                queue.append((result["next_page_url"], path, depth, None))
        return {
            "course_id": course_id,
            "class_id": root["class_id"],
            "course_name": root["course_name"],
            "files": files,
            "folders": folders,
            "keyword": keyword,
            "pages_read": pages_read,
            "matched_files": len(files),
            "complete": not (errors or queue or depth_limited),
            "page_limit_reached": bool(queue),
            "depth_limit_reached": depth_limited,
            "errors": errors,
            "warnings": warnings,
        }

    async def _get_course_menu(self, course: dict) -> dict:
        cache_key = (course["courseid"], course["clazzid"])
        cached = self.session.course_menu_cache.get(cache_key)
        if cached is not None:
            return cached

        mooc2_url = update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse",
            courseid=course["courseid"],
            clazzid=course["clazzid"],
            cpi=course["cpi"],
            ut="s",
        )
        text = ""
        final_url = ""
        try:
            text, final_url = await self.get_page(mooc2_url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (404, 405, 500, 502, 503):
                raise
        except ChaoxingAuthError:
            raise
        except ChaoxingError:
            pass

        if not text:
            text, final_url = await self.get_page(course["url"])

        menu = parse_course_menu(text, final_url)
        self.session.course_menu_cache[cache_key] = menu
        return menu

    async def _list_chapters_for_course(self, course: dict) -> dict:
        mooc2_url = update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse",
            courseid=course["courseid"],
            clazzid=course["clazzid"],
            cpi=course["cpi"],
            ut="s",
        )
        parsed = None
        try:
            text, final_url = await self.get_page(mooc2_url)
            self.session.course_menu_cache[(course["courseid"], course["clazzid"])] = (
                parse_course_menu(text, final_url)
            )
            candidate = parse_chapters(text, final_url)
            if candidate["recognized"]:
                parsed = candidate
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (404, 405, 500, 502, 503):
                raise
        if parsed is None:
            text, final_url = await self.get_page(course["url"])
            candidate = parse_chapters(text, final_url)
            if not candidate["recognized"]:
                raise ChaoxingError(
                    "未识别课程章节目录（可能无权限或平台结构变化），不能视为空课程。",
                    code=PARSE_FAILED,
                )
            parsed = candidate
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "chapter_count": len(parsed["chapters"]),
            "chapters": parsed["chapters"],
            "warnings": parsed["warnings"],
        }

    async def list_course_chapters(self, course_id: str, class_id: str = "") -> dict:
        course = await self._resolve_course(course_id, class_id)
        return await self._list_chapters_for_course(course)

    async def _fetch_chapter_cards(
        self,
        course: dict,
        chapter_id: str,
        max_cards: int = 20,
        throttle: bool = False,
    ) -> dict:
        ajax_url = update_query(
            "https://mooc1.chaoxing.com/mycourse/studentstudyAjax",
            courseId=course["courseid"],
            clazzid=course["clazzid"],
            chapterId=chapter_id,
            cpi=course["cpi"],
            verificationcode="",
            mooc2="1",
        )
        warnings: list[str] = []
        errors: list[dict] = []
        card_count: int | None = None
        probing = False
        if throttle:
            await self.session.throttle()
        try:
            ajax_text, _ = await self.get_page(ajax_url)
            card_count = parse_card_count(ajax_text)
        except ChaoxingAuthError:
            raise
        except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
            warnings.append(
                f"章节 {chapter_id} 卡片数接口不可用，已进入卡片探测模式（最多 {max_cards} 张）：{e}"
            )
            probing = True

        if card_count is None and not probing:
            warnings.append(
                f"章节 {chapter_id} 未返回明确卡片数，已进入卡片探测模式（最多 {max_cards} 张）。"
            )
            probing = True

        if not probing and card_count == 0:
            return {
                "cards_checked": 0,
                "cards": [],
                "errors": errors,
                "warnings": warnings,
            }

        if not probing and card_count is not None and card_count > max_cards:
            warnings.append(
                f"章节 {chapter_id} 共有 {card_count} 张卡片，仅检查前 {max_cards} 张。"
            )
        limit = max_cards if probing else min(card_count or 0, max_cards)
        cards: list[dict] = []
        cards_checked = 0

        for num in range(limit):
            if throttle or num > 0:
                await self.session.throttle()
            cards_url = update_query(
                "https://mooc1.chaoxing.com/knowledge/cards",
                clazzid=course["clazzid"],
                courseid=course["courseid"],
                knowledgeid=chapter_id,
                num=num,
                ut="s",
                cpi=course["cpi"],
                mooc2="1",
            )
            try:
                ctext, cfinal_url = await self.get_page(cards_url)
            except ChaoxingAuthError:
                raise
            except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                message = (
                    str(e)
                    if isinstance(e, ChaoxingError)
                    else (
                        f"HTTP {e.response.status_code}"
                        if isinstance(e, httpx.HTTPStatusError)
                        else "网络请求失败"
                    )
                )
                errors.append(
                    {"chapter_id": chapter_id, "card_index": num, "error": message}
                )
                if probing:
                    break
                cards_checked += 1
                continue

            card_data = parse_chapter_cards(ctext, cfinal_url)
            if (
                probing
                and num > 0
                and not card_data["has_marg"]
                and not card_data["text_content"]
            ):
                break
            cards_checked += 1
            cards.append({"card_index": num, **card_data})

        return {
            "cards_checked": cards_checked,
            "cards": cards,
            "errors": errors,
            "warnings": warnings,
        }

    async def _fetch_chapter_quizzes(
        self,
        course: dict,
        chapter_id: str,
        max_cards: int = 20,
        throttle: bool = False,
    ) -> dict:
        cards_res = await self._fetch_chapter_cards(
            course, chapter_id, max_cards=max_cards, throttle=throttle
        )
        warnings = list(cards_res["warnings"])
        errors = list(cards_res["errors"])
        seen_works: set[tuple[str, str]] = set()
        quizzes: list[dict] = []

        for card in cards_res["cards"]:
            num = card["card_index"]
            for work in card["works"]:
                wkey = (work["work_id"], work["job_id"])
                if wkey in seen_works:
                    continue
                seen_works.add(wkey)
                if throttle:
                    await self.session.throttle()
                try:
                    wtext, wfinal_url = await self.get_page(work["url"])
                except ChaoxingAuthError:
                    raise
                except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                    message = (
                        str(e)
                        if isinstance(e, ChaoxingError)
                        else (
                            f"HTTP {e.response.status_code}"
                            if isinstance(e, httpx.HTTPStatusError)
                            else "网络请求失败"
                        )
                    )
                    errors.append(
                        {
                            "chapter_id": chapter_id,
                            "card_index": num,
                            "work_id": work["work_id"],
                            "title": work["title"],
                            "error": message,
                        }
                    )
                    continue
                parsed_quiz = parse_quiz_page(
                    wtext, wfinal_url, font_decoder=self.font_decoder
                )
                if not parsed_quiz["recognized"]:
                    errors.append(
                        {
                            "chapter_id": chapter_id,
                            "card_index": num,
                            "work_id": work["work_id"],
                            "title": work["title"],
                            "error": parsed_quiz["error"]
                            or "未识别测验页面结构（可能无权限或平台接口变化）。",
                        }
                    )
                    continue
                quiz_title = work["title"] or parsed_quiz["title"]
                quizzes.append(
                    {
                        "work_id": work["work_id"],
                        "job_id": work["job_id"],
                        "title": quiz_title,
                        "card_index": num,
                        "status": parsed_quiz["status"],
                        "full_score": parsed_quiz["full_score"],
                        "font_obfuscated": parsed_quiz["font_obfuscated"],
                        "font_decoded": parsed_quiz["font_decoded"],
                        "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
                        "question_count": len(parsed_quiz["questions"]),
                        "questions": parsed_quiz["questions"],
                        "warnings": parsed_quiz["warnings"],
                    }
                )
                warnings.extend(parsed_quiz["warnings"])

        return {
            "cards_checked": cards_res["cards_checked"],
            "quizzes": quizzes,
            "errors": errors,
            "warnings": warnings,
        }

    def _register_card_attachments(
        self,
        card: dict,
        course_name: str,
        folder_path: str,
        seen_oids: set[str],
        warnings: list[str],
    ) -> list[dict]:
        items: list[dict] = []
        num = card["card_index"]
        for att in card["attachments"]:
            oid = att["object_id"]
            if oid in seen_oids:
                continue
            seen_oids.add(oid)
            filename = att["name"] or oid
            url = object_url(oid)
            try:
                reg = self.register(
                    {
                        "url": url,
                        "object_id": oid,
                        "filename": filename,
                        "course_name": course_name,
                        "folder_path": folder_path,
                    }
                )
                items.append(
                    {
                        "card_index": num,
                        "type": att["type"],
                        "filename": filename,
                        "object_id": oid,
                        "size": att.get("size", ""),
                        "file_type": att.get("file_type", ""),
                        "downloadable": True,
                        "resource_id": reg["resource_id"],
                        "folder_path": folder_path,
                    }
                )
            except ChaoxingError as e:
                warnings.append(str(e))
                items.append(
                    {
                        "card_index": num,
                        "type": att["type"],
                        "filename": filename,
                        "object_id": oid,
                        "size": att.get("size", ""),
                        "file_type": att.get("file_type", ""),
                        "downloadable": False,
                        "folder_path": folder_path,
                    }
                )
        return items

    async def get_chapter_content(
        self, course_id: str, chapter_id: str, class_id: str = ""
    ) -> dict:
        if not chapter_id.isdecimal():
            raise ChaoxingError(
                "chapter_id 必须为章节列表返回的数字 ID。", code=INVALID_INPUT
            )
        course = await self._resolve_course(course_id, class_id)
        cards_res = await self._fetch_chapter_cards(course, chapter_id)
        warnings = list(cards_res["warnings"])
        seen_oids: set[str] = set()
        attachments: list[dict] = []
        text_sections: list[dict] = []
        quiz_summaries: list[dict] = []
        seen_works: set[tuple[str, str]] = set()
        folder_path = f"chapter_{chapter_id}"

        for card in cards_res["cards"]:
            attachments.extend(
                self._register_card_attachments(
                    card, course["name"], folder_path, seen_oids, warnings
                )
            )
            card_images: list[dict] = []
            for img_url in card["images"]:
                try:
                    reg = self.register(
                        {
                            "url": img_url,
                            "filename": "",
                            "course_name": course["name"],
                            "folder_path": folder_path,
                        }
                    )
                    card_images.append(
                        {"url": img_url, "resource_id": reg["resource_id"]}
                    )
                except ChaoxingError:
                    card_images.append({"url": img_url})
            if card["text_content"] or card_images:
                text_sections.append(
                    {
                        "card_index": card["card_index"],
                        "text": card["text_content"],
                        "images": card_images,
                    }
                )
            for work in card["works"]:
                wkey = (work["work_id"], work["job_id"])
                if wkey in seen_works:
                    continue
                seen_works.add(wkey)
                quiz_summaries.append(
                    {
                        "work_id": work["work_id"],
                        "job_id": work["job_id"],
                        "title": work["title"],
                        "card_index": card["card_index"],
                    }
                )

        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "chapter_id": chapter_id,
            "cards_checked": cards_res["cards_checked"],
            "attachment_count": len(attachments),
            "attachments": attachments,
            "text_sections": text_sections,
            "quizzes": quiz_summaries,
            "complete": not cards_res["errors"],
            "errors": cards_res["errors"],
            "warnings": warnings,
        }

    async def find_course_chapter_files(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        chapter_ids: list[str] | None = None,
        max_chapters: int = 100,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 1 <= max_chapters <= 300:
            raise ChaoxingError("max_chapters 必须在 1～300 之间。", code=INVALID_INPUT)
        wanted_ids: list[str] | None = None
        if chapter_ids is not None:
            wanted_ids = list(dict.fromkeys(str(cid).strip() for cid in chapter_ids))
            if not wanted_ids or not all(cid.isdecimal() for cid in wanted_ids):
                raise ChaoxingError(
                    "chapter_ids 必须是非空的数字章节 ID 列表。", code=INVALID_INPUT
                )

        course = await self._resolve_course(course_id, class_id)
        catalog = await self._list_chapters_for_course(course)
        all_chapters = catalog["chapters"]
        if wanted_ids is not None:
            by_id = {ch["chapter_id"]: ch for ch in all_chapters}
            matched = [by_id[cid] for cid in wanted_ids if cid in by_id]
            missing = [cid for cid in wanted_ids if cid not in by_id]
        else:
            matched = list(all_chapters)
            missing = []

        target = matched[:max_chapters]
        chapter_limit_reached = len(matched) > max_chapters
        files: list[dict] = []
        errors: list[dict] = []
        warnings: list[str] = list(catalog["warnings"])
        if missing:
            warnings.append(f"以下 chapter_id 未在课程章节目录中找到：{', '.join(missing)}")

        kw = keyword.casefold()
        chapters_scanned = 0
        stopped_early = False
        for idx, ch in enumerate(target):
            chapters_scanned += 1
            await _report(
                progress,
                idx + 1,
                len(target),
                f"正在扫描章节附件 {ch['number']} {ch['title']}".strip(),
            )
            try:
                cards_res = await self._fetch_chapter_cards(
                    course, ch["chapter_id"], throttle=(idx > 0 or len(target) > 1)
                )
            except ChaoxingAuthError as e:
                stopped_early = True
                errors.append(
                    {
                        "chapter_id": ch["chapter_id"],
                        "chapter_title": ch["title"],
                        "error": (
                            f"{e} 已停止扫描剩余章节以防触发更多风控；"
                            "建议使用 keyword 或 chapter_ids 缩小范围，或稍后重试。"
                        ),
                    }
                )
                break

            unit_label = " ".join(
                p for p in (ch["unit_number"], ch["unit_title"]) if p
            ).strip()
            chapter_label = " ".join(
                p for p in (ch["number"], ch["title"]) if p
            ).strip()
            folder_path = "/".join(p for p in (unit_label, chapter_label) if p)

            seen_oids: set[str] = set()
            for card in cards_res["cards"]:
                for att in card["attachments"]:
                    oid = att["object_id"]
                    if oid in seen_oids:
                        continue
                    seen_oids.add(oid)
                    filename = att["name"] or oid
                    if kw and kw not in (folder_path + "/" + filename).casefold():
                        continue
                    registered = self._register_card_attachments(
                        {
                            "card_index": card["card_index"],
                            "attachments": [att],
                        },
                        course["name"],
                        folder_path,
                        set(),
                        warnings,
                    )
                    for item in registered:
                        files.append(
                            {
                                "chapter_id": ch["chapter_id"],
                                "chapter_number": ch["number"],
                                "chapter_title": ch["title"],
                                **item,
                            }
                        )
            errors.extend(cards_res["errors"])
            warnings.extend(cards_res["warnings"])

        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "keyword": keyword,
            "total_chapters": len(all_chapters),
            "chapters_scanned": chapters_scanned,
            "matched_files": len(files),
            "files": files,
            "complete": not (errors or chapter_limit_reached or stopped_early),
            "chapter_limit_reached": chapter_limit_reached,
            "stopped_early": stopped_early,
            "errors": errors,
            "warnings": warnings,
        }

    async def get_chapter_quizzes(
        self,
        course_id: str,
        chapter_id: str,
        class_id: str = "",
        only_wrong: bool = False,
    ) -> dict:
        if not chapter_id.isdecimal():
            raise ChaoxingError(
                "chapter_id 必须为章节列表返回的数字 ID。", code=INVALID_INPUT
            )
        course = await self._resolve_course(course_id, class_id)
        fetched = await self._fetch_chapter_quizzes(course, chapter_id)
        quizzes = (
            filter_wrong_quizzes(fetched["quizzes"])
            if only_wrong
            else fetched["quizzes"]
        )
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "chapter_id": chapter_id,
            "cards_checked": fetched["cards_checked"],
            "only_wrong": only_wrong,
            "quiz_count": len(quizzes),
            "question_count": sum(q["question_count"] for q in quizzes),
            "quizzes": quizzes,
            "complete": not fetched["errors"],
            "errors": fetched["errors"],
            "warnings": fetched["warnings"],
        }

    async def get_course_quizzes(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        chapter_ids: list[str] | None = None,
        max_chapters: int = 100,
        only_wrong: bool = False,
        export_format: str = "inline",
        offset: int = 0,
        limit: int | None = None,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 1 <= max_chapters <= 300:
            raise ChaoxingError("max_chapters 必须在 1～300 之间。", code=INVALID_INPUT)
        if export_format not in ("inline", "markdown", "json"):
            raise ChaoxingError(
                "export_format 必须为 inline、markdown 或 json。",
                code=INVALID_INPUT,
            )
        if offset < 0 or (limit is not None and limit < 1):
            raise ChaoxingError("offset 必须非负，limit 必须为正整数。", code=INVALID_INPUT)

        wanted_ids: list[str] | None = None
        if chapter_ids is not None:
            wanted_ids = list(dict.fromkeys(str(cid).strip() for cid in chapter_ids))
            if not wanted_ids or not all(cid.isdecimal() for cid in wanted_ids):
                raise ChaoxingError(
                    "chapter_ids 必须是非空的数字章节 ID 列表。", code=INVALID_INPUT
                )
        course = await self._resolve_course(course_id, class_id)
        catalog = await self._list_chapters_for_course(course)
        all_chapters = catalog["chapters"]
        if wanted_ids is not None:
            by_id = {ch["chapter_id"]: ch for ch in all_chapters}
            matched = [by_id[cid] for cid in wanted_ids if cid in by_id]
            missing = [cid for cid in wanted_ids if cid not in by_id]
        else:
            kw = keyword.casefold()
            matched = [
                ch
                for ch in all_chapters
                if not kw
                or kw
                in " ".join(
                    (ch["unit_number"], ch["unit_title"], ch["number"], ch["title"])
                ).casefold()
            ]
            missing = []
        target = matched[:max_chapters]
        chapter_limit_reached = len(matched) > max_chapters

        quizzes: list[dict] = []
        errors: list[dict] = []
        warnings: list[str] = list(catalog["warnings"])
        if missing:
            warnings.append(f"以下 chapter_id 未在课程章节目录中找到：{', '.join(missing)}")

        chapters_scanned = 0
        stopped_early = False
        for idx, ch in enumerate(target):
            chapters_scanned += 1
            await _report(
                progress,
                idx + 1,
                len(target),
                f"正在扫描章节 {ch['number']} {ch['title']}".strip(),
            )
            try:
                fetched = await self._fetch_chapter_quizzes(
                    course, ch["chapter_id"], throttle=(idx > 0 or len(target) > 1)
                )
            except ChaoxingAuthError as e:
                stopped_early = True
                errors.append(
                    {
                        "chapter_id": ch["chapter_id"],
                        "chapter_title": ch["title"],
                        "error": (
                            f"{e} 已停止扫描剩余章节以防触发更多风控；"
                            "建议使用 keyword 或 chapter_ids 缩小范围，或稍后重试。"
                        ),
                    }
                )
                break
            for q in fetched["quizzes"]:
                quizzes.append(
                    {
                        "chapter_id": ch["chapter_id"],
                        "chapter_number": ch["number"],
                        "chapter_title": ch["title"],
                        "unit_number": ch["unit_number"],
                        "unit_title": ch["unit_title"],
                        **q,
                    }
                )
            errors.extend(fetched["errors"])
            warnings.extend(fetched["warnings"])

        if only_wrong:
            quizzes = filter_wrong_quizzes(quizzes)

        base_meta = {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "keyword": keyword,
            "only_wrong": only_wrong,
            "total_chapters": len(all_chapters),
            "matched_chapters": len(matched),
            "chapters_scanned": chapters_scanned,
            "complete": not (errors or chapter_limit_reached or stopped_early),
            "chapter_limit_reached": chapter_limit_reached,
            "stopped_early": stopped_early,
            "errors": errors,
            "warnings": warnings,
        }

        if export_format in ("markdown", "json"):
            export_info = export_quizzes_to_file(
                self.settings.download_dir,
                course["name"],
                f"quizzes_{course['courseid']}",
                quizzes,
                {"title": "章节测验题库", **base_meta},
                export_format,
            )
            summaries = [
                {k: v for k, v in q.items() if k != "questions"} for q in quizzes
            ]
            return {
                **base_meta,
                **export_info,
                "quiz_count": len(quizzes),
                "question_count": sum(q["question_count"] for q in quizzes),
                "quiz_summaries": summaries,
            }

        total_quizzes = len(quizzes)
        sliced = (
            quizzes[offset : offset + limit]
            if limit is not None
            else quizzes[offset:]
        )
        return {
            **base_meta,
            "total_quizzes": total_quizzes,
            "offset": offset,
            "limit": limit,
            "has_more": (offset + len(sliced)) < total_quizzes,
            "quiz_count": len(sliced),
            "question_count": sum(q["question_count"] for q in sliced),
            "quizzes": sliced,
        }

    # --- v0.5 Read-only Assignments, Exams, Notices & Upcoming Deadlines ---

    async def list_course_assignments(
        self, course_id: str, class_id: str = "", status: str = "all"
    ) -> dict:
        if status not in (
            "all",
            "pending",
            "unsubmitted",
            "submitted",
            "graded",
            "expired",
            "redo",
        ):
            raise ChaoxingError("无效的作业状态筛选参数。", code=INVALID_INPUT)

        course = await self._resolve_course(course_id, class_id)
        menu = await self._get_course_menu(course)
        candidates: list[str] = []
        if menu["links"].get("work"):
            candidates.append(menu["links"]["work"])
        candidates.append(
            update_query(
                "https://mooc1.chaoxing.com/mooc2/work/list",
                courseId=course["courseid"],
                classId=course["clazzid"],
                cpi=course["cpi"],
                ut="s",
                enc=menu["work_enc"] or menu["enc"],
                isdisplaytable="2",
            )
        )
        candidates.append(
            update_query(
                "https://mooc2-ans.chaoxing.com/mooc2-ans/work/stu-work",
                courseid=course["courseid"],
                clazzid=course["clazzid"],
                cpi=course["cpi"],
                ut="s",
            )
        )

        parsed = None
        for url in dict.fromkeys(candidates):
            try:
                text, final_url = await self.get_page(url)
            except ChaoxingAuthError:
                raise
            except (ChaoxingError, httpx.HTTPStatusError):
                continue
            cand = parse_assignments_list(text, final_url)
            if cand["recognized"]:
                parsed = cand
                break

        if parsed is None:
            raise ChaoxingError(
                "未识别课程作业列表（可能无权限或平台接口变化）。",
                code=PARSE_FAILED,
            )

        all_items = parsed["assignments"]
        for item in all_items:
            if item["detail_url"]:
                self.session.assignment_urls[
                    (course["courseid"], course["clazzid"], item["work_id"])
                ] = item["detail_url"]

        if status == "pending":
            filtered = [i for i in all_items if i["status"] in ("unsubmitted", "redo")]
        elif status != "all":
            filtered = [i for i in all_items if i["status"] == status]
        else:
            filtered = all_items

        cleaned = [
            {k: v for k, v in item.items() if k != "detail_url"}
            | {"has_detail": bool(item["detail_url"])}
            for item in filtered
        ]
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "assignment_count": len(cleaned),
            "assignments": cleaned,
        }

    async def get_assignment_detail(
        self,
        course_id: str,
        work_id: str,
        class_id: str = "",
        only_wrong: bool = False,
        export_format: str = "inline",
    ) -> dict:
        if not work_id.strip():
            raise ChaoxingError("work_id 不能为空。", code=INVALID_INPUT)
        if export_format not in ("inline", "markdown", "json"):
            raise ChaoxingError(
                "export_format 必须为 inline、markdown 或 json。",
                code=INVALID_INPUT,
            )

        course = await self._resolve_course(course_id, class_id)
        key = (course["courseid"], course["clazzid"], work_id.strip())
        detail_url = self.session.assignment_urls.get(key)
        if not detail_url:
            await self.list_course_assignments(course["courseid"], course["clazzid"])
            detail_url = self.session.assignment_urls.get(key)
        if not detail_url:
            raise ChaoxingError(
                f"未找到 work_id={work_id} 的作业详情入口。",
                code=COURSE_NOT_FOUND,
            )

        text, final_url = await self.get_page(detail_url)
        parsed_quiz = parse_quiz_page(
            text, final_url, font_decoder=self.font_decoder
        )
        page_files = parse_page(text, final_url)["files"]
        attachments: list[dict] = []
        for f in page_files:
            try:
                reg = self.register(
                    {
                        **f,
                        "course_name": course["name"],
                        "folder_path": f"assignment_{work_id}",
                    }
                )
                attachments.append(
                    {
                        "filename": reg["filename"],
                        "object_id": reg.get("object_id", ""),
                        "resource_id": reg["resource_id"],
                        "downloadable": True,
                    }
                )
            except ChaoxingError:
                pass

        if not parsed_quiz["recognized"] and not attachments:
            raise ChaoxingError(
                parsed_quiz.get("error") or "未识别作业详情页面结构。",
                code=PARSE_FAILED,
            )

        quiz_obj = {
            "work_id": work_id,
            "title": parsed_quiz["title"],
            "status": parsed_quiz["status"],
            "full_score": parsed_quiz["full_score"],
            "font_obfuscated": parsed_quiz["font_obfuscated"],
            "font_decoded": parsed_quiz["font_decoded"],
            "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
            "question_count": len(parsed_quiz["questions"]),
            "questions": parsed_quiz["questions"],
            "warnings": parsed_quiz["warnings"],
        }
        if only_wrong:
            filtered = filter_wrong_quizzes([quiz_obj])
            questions = filtered[0]["questions"] if filtered else []
        else:
            questions = quiz_obj["questions"]

        base_meta = {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "work_id": work_id,
            "title": parsed_quiz["title"],
            "status": parsed_quiz["status"],
            "full_score": parsed_quiz["full_score"],
            "only_wrong": only_wrong,
            "font_obfuscated": parsed_quiz["font_obfuscated"],
            "font_decoded": parsed_quiz["font_decoded"],
            "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
            "attachment_count": len(attachments),
            "attachments": attachments,
            "warnings": parsed_quiz["warnings"],
        }

        if export_format in ("markdown", "json"):
            export_info = export_quizzes_to_file(
                self.settings.download_dir,
                course["name"],
                f"assignment_{work_id}",
                [{**quiz_obj, "question_count": len(questions), "questions": questions}],
                base_meta,
                export_format,
            )
            return {
                **base_meta,
                **export_info,
                "question_count": len(questions),
            }

        return {
            **base_meta,
            "question_count": len(questions),
            "questions": questions,
        }

    async def list_course_exams(
        self, course_id: str, class_id: str = "", status: str = "all"
    ) -> dict:
        if status not in (
            "all",
            "pending",
            "not_started",
            "in_progress",
            "submitted",
            "graded",
            "expired",
        ):
            raise ChaoxingError("无效的考试状态筛选参数。", code=INVALID_INPUT)

        course = await self._resolve_course(course_id, class_id)
        menu = await self._get_course_menu(course)
        candidates: list[str] = []
        if menu["links"].get("exam"):
            candidates.append(menu["links"]["exam"])
        candidates.append(
            update_query(
                "https://mooc1.chaoxing.com/mooc2/exam/list",
                courseId=course["courseid"],
                classId=course["clazzid"],
                cpi=course["cpi"],
                ut="s",
                enc=menu["exam_enc"] or menu["enc"],
            )
        )
        candidates.append(
            update_query(
                "https://mooc1.chaoxing.com/exam-ans/mooc2/exam/test",
                courseId=course["courseid"],
                classId=course["clazzid"],
                cpi=course["cpi"],
                ut="s",
            )
        )

        parsed = None
        for url in dict.fromkeys(candidates):
            try:
                text, final_url = await self.get_page(url)
            except ChaoxingAuthError:
                raise
            except (ChaoxingError, httpx.HTTPStatusError):
                continue
            cand = parse_exams_list(text, final_url)
            if cand["recognized"]:
                parsed = cand
                break

        if parsed is None:
            raise ChaoxingError(
                "未识别课程考试列表（可能无权限或平台接口变化）。",
                code=PARSE_FAILED,
            )

        all_exams = parsed["exams"]
        for item in all_exams:
            self.session.exam_records[
                (course["courseid"], course["clazzid"], item["exam_id"])
            ] = item

        if status == "pending":
            filtered = [i for i in all_exams if i["status"] in ("not_started", "in_progress")]
        elif status != "all":
            filtered = [i for i in all_exams if i["status"] == status]
        else:
            filtered = all_exams

        cleaned = [
            {k: v for k, v in item.items() if k != "detail_url"}
            for item in filtered
        ]
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "exam_count": len(cleaned),
            "exams": cleaned,
        }

    async def get_exam_detail(
        self,
        course_id: str,
        exam_id: str,
        class_id: str = "",
        only_wrong: bool = False,
        export_format: str = "inline",
    ) -> dict:
        if not exam_id.strip():
            raise ChaoxingError("exam_id 不能为空。", code=INVALID_INPUT)
        if export_format not in ("inline", "markdown", "json"):
            raise ChaoxingError(
                "export_format 必须为 inline、markdown 或 json。",
                code=INVALID_INPUT,
            )

        course = await self._resolve_course(course_id, class_id)
        key = (course["courseid"], course["clazzid"], exam_id.strip())
        exam = self.session.exam_records.get(key)
        if exam is None:
            await self.list_course_exams(course["courseid"], course["clazzid"])
            exam = self.session.exam_records.get(key)
        if exam is None:
            raise ChaoxingError(
                f"未找到 exam_id={exam_id} 的考试记录。", code=COURSE_NOT_FOUND
            )

        # HARD READ-ONLY GATE: never visit unstarted, in-progress, or non-review exam URLs.
        if (
            not exam.get("can_view_paper")
            or exam.get("status") not in ("graded", "submitted")
            or not is_safe_exam_review_url(exam.get("detail_url", ""))
        ):
            raise ChaoxingError(
                f"考试「{exam.get('title', exam_id)}」当前状态为 {exam.get('status')}，"
                "不可安全只读查阅试卷；为避免触发开考或计时，已拒绝访问。",
                code=UNSAFE_OPERATION,
            )

        text, final_url = await self.get_page(exam["detail_url"])
        parsed_quiz = parse_quiz_page(
            text, final_url, font_decoder=self.font_decoder
        )
        if not parsed_quiz["recognized"]:
            raise ChaoxingError(
                parsed_quiz.get("error") or "未识别试卷复盘页面结构。",
                code=PARSE_FAILED,
            )

        quiz_obj = {
            "exam_id": exam_id,
            "title": exam["title"] or parsed_quiz["title"],
            "status": exam["status"],
            "full_score": parsed_quiz["full_score"],
            "font_obfuscated": parsed_quiz["font_obfuscated"],
            "font_decoded": parsed_quiz["font_decoded"],
            "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
            "question_count": len(parsed_quiz["questions"]),
            "questions": parsed_quiz["questions"],
            "warnings": parsed_quiz["warnings"],
        }
        if only_wrong:
            filtered = filter_wrong_quizzes([quiz_obj])
            questions = filtered[0]["questions"] if filtered else []
        else:
            questions = quiz_obj["questions"]

        base_meta = {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "exam_id": exam_id,
            "title": quiz_obj["title"],
            "status": exam["status"],
            "score": exam.get("score", ""),
            "full_score": parsed_quiz["full_score"],
            "only_wrong": only_wrong,
            "font_obfuscated": parsed_quiz["font_obfuscated"],
            "font_decoded": parsed_quiz["font_decoded"],
            "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
            "warnings": parsed_quiz["warnings"],
        }

        if export_format in ("markdown", "json"):
            export_info = export_quizzes_to_file(
                self.settings.download_dir,
                course["name"],
                f"exam_{exam_id}",
                [{**quiz_obj, "question_count": len(questions), "questions": questions}],
                base_meta,
                export_format,
            )
            return {
                **base_meta,
                **export_info,
                "question_count": len(questions),
            }

        return {
            **base_meta,
            "question_count": len(questions),
            "questions": questions,
        }

    def _register_notice_attachments(
        self, notices: list[dict], course_name: str
    ) -> list[dict]:
        enriched: list[dict] = []
        for notice in notices:
            atts: list[dict] = []
            cname = course_name or notice.get("course_name", "") or "通知附件"
            for att in notice.get("attachments", []):
                try:
                    reg = self.register(
                        {
                            **att,
                            "course_name": cname,
                            "folder_path": "notices",
                        }
                    )
                    atts.append(
                        {
                            "filename": reg["filename"],
                            "object_id": reg.get("object_id", ""),
                            "resource_id": reg["resource_id"],
                            "downloadable": True,
                        }
                    )
                except ChaoxingError:
                    pass
            enriched.append({**notice, "attachments": atts})
        return enriched

    async def list_course_notices(
        self,
        course_id: str = "",
        class_id: str = "",
        keyword: str = "",
        limit: int = 30,
    ) -> dict:
        if not 1 <= limit <= 100:
            raise ChaoxingError("limit 必须在 1～100 之间。", code=INVALID_INPUT)

        if course_id:
            course = await self._resolve_course(course_id, class_id)
            menu = await self._get_course_menu(course)
            candidates: list[str] = []
            if menu["links"].get("notice"):
                candidates.append(menu["links"]["notice"])
            candidates.append(
                update_query(
                    "https://mooc2-ans.chaoxing.com/mooc2-ans/course/notice",
                    courseId=course["courseid"],
                    classId=course["clazzid"],
                    cpi=course["cpi"],
                    ut="s",
                )
            )
            parsed = None
            for url in dict.fromkeys(candidates):
                try:
                    text, final_url = await self.get_page(url)
                except ChaoxingAuthError:
                    raise
                except (ChaoxingError, httpx.HTTPStatusError):
                    continue
                stripped = text.lstrip()
                if stripped.startswith("{"):
                    try:
                        cand = parse_notices_json(json.loads(stripped), final_url)
                    except ValueError:
                        cand = {"recognized": False}
                else:
                    cand = parse_notices_html(text, final_url)
                if cand["recognized"]:
                    parsed = cand
                    break

            if parsed is None:
                raise ChaoxingError(
                    "未识别课程通知页面（可能无权限或平台接口变化）。",
                    code=PARSE_FAILED,
                )
            notices = self._register_notice_attachments(
                parsed["notices"], course["name"]
            )
            scope = "course"
            meta = {
                "course_id": course["courseid"],
                "class_id": course["clazzid"],
                "course_name": course["name"],
            }
        else:
            payload = await self.session.post_readonly_json(
                "https://notice.chaoxing.com/pc/notice/getNoticeList",
                {"type": "0", "notice_type": "0", "lastValue": "", "sort": "1"},
                "https://notice.chaoxing.com/pc/notice/myNotice",
            )
            parsed = parse_notices_json(
                payload, "https://notice.chaoxing.com/pc/notice/myNotice"
            )
            if not parsed["recognized"]:
                raise ChaoxingError("未识别全局通知接口数据。", code=PARSE_FAILED)
            notices = self._register_notice_attachments(parsed["notices"], "")
            scope = "global"
            meta = {}

        if keyword:
            kw = keyword.casefold()
            notices = [
                n
                for n in notices
                if kw
                in " ".join(
                    (n["title"], n["content"], n["author"], n.get("course_name", ""))
                ).casefold()
            ]
        notices = notices[:limit]
        return {
            **meta,
            "scope": scope,
            "notice_count": len(notices),
            "notices": notices,
        }

    async def list_upcoming_deadlines(
        self,
        days: int = 14,
        include_exams: bool = True,
        max_courses: int = 30,
        course_ids: list[str] | None = None,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 1 <= days <= 365 or not 1 <= max_courses <= 100:
            raise ChaoxingError(
                "days 必须在 1～365 之间，max_courses 必须在 1～100 之间。",
                code=INVALID_INPUT,
            )
        wanted: set[str] | None = None
        if course_ids is not None:
            wanted = {str(cid).strip() for cid in course_ids if str(cid).strip()}
            if not wanted or not all(cid.isdecimal() for cid in wanted):
                raise ChaoxingError(
                    "course_ids 必须是非空的数字课程 ID 列表。",
                    code=INVALID_INPUT,
                )

        active_courses = await self.list_courses(include_ended=False)
        if wanted is not None:
            active_courses = [c for c in active_courses if c["courseid"] in wanted]
        target_courses = active_courses[:max_courses]
        course_limit_reached = len(active_courses) > max_courses

        now = datetime.now(_CHINA_TZ)
        cutoff = now + timedelta(days=days)
        items: list[dict] = []
        undated_items: list[dict] = []
        errors: list[dict] = []
        stopped_early = False
        courses_scanned = 0

        for idx, course in enumerate(target_courses):
            courses_scanned += 1
            await _report(
                progress,
                idx + 1,
                len(target_courses),
                f"正在检查课程待办：{course['name']}",
            )
            if idx > 0:
                await self.session.throttle()
            try:
                asg_res = await self.list_course_assignments(
                    course["courseid"], course["clazzid"], status="pending"
                )
                for a in asg_res["assignments"]:
                    entry = {
                        "kind": "assignment",
                        "course_id": course["courseid"],
                        "class_id": course["clazzid"],
                        "course_name": course["name"],
                        "item_id": a["work_id"],
                        "title": a["title"],
                        "status": a["status"],
                        "deadline": a["deadline"],
                        "deadline_iso": a["deadline_iso"],
                    }
                    if a["deadline_iso"]:
                        dt = datetime.fromisoformat(a["deadline_iso"])
                        if dt <= cutoff:
                            entry["hours_remaining"] = round(
                                (dt - now).total_seconds() / 3600, 1
                            )
                            items.append(entry)
                    else:
                        undated_items.append(entry)
            except ChaoxingAuthError as e:
                stopped_early = True
                errors.append(
                    {
                        "course_id": course["courseid"],
                        "course_name": course["name"],
                        "error": str(e),
                    }
                )
                break
            except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                errors.append(
                    {
                        "course_id": course["courseid"],
                        "course_name": course["name"],
                        "scope": "assignments",
                        "error": str(e),
                    }
                )

            if include_exams:
                await self.session.throttle()
                try:
                    ex_res = await self.list_course_exams(
                        course["courseid"], course["clazzid"], status="pending"
                    )
                    for ex in ex_res["exams"]:
                        entry = {
                            "kind": "exam",
                            "course_id": course["courseid"],
                            "class_id": course["clazzid"],
                            "course_name": course["name"],
                            "item_id": ex["exam_id"],
                            "title": ex["title"],
                            "status": ex["status"],
                            "deadline": ex["deadline"],
                            "deadline_iso": ex["deadline_iso"],
                        }
                        if ex["deadline_iso"]:
                            dt = datetime.fromisoformat(ex["deadline_iso"])
                            if dt <= cutoff:
                                entry["hours_remaining"] = round(
                                    (dt - now).total_seconds() / 3600, 1
                                )
                                items.append(entry)
                        else:
                            undated_items.append(entry)
                except ChaoxingAuthError as e:
                    stopped_early = True
                    errors.append(
                        {
                            "course_id": course["courseid"],
                            "course_name": course["name"],
                            "error": str(e),
                        }
                    )
                    break
                except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                    errors.append(
                        {
                            "course_id": course["courseid"],
                            "course_name": course["name"],
                            "scope": "exams",
                            "error": str(e),
                        }
                    )

        items.sort(key=lambda x: x["deadline_iso"])
        return {
            "days": days,
            "courses_scanned": courses_scanned,
            "upcoming_count": len(items),
            "items": items,
            "undated_count": len(undated_items),
            "undated_items": undated_items,
            "complete": not (errors or course_limit_reached or stopped_early),
            "course_limit_reached": course_limit_reached,
            "stopped_early": stopped_early,
            "errors": errors,
        }

    async def resolve_object(self, object_id: str, filename: str = "") -> dict:
        if not re.fullmatch(r"[\w-]{1,128}", object_id):
            raise ChaoxingError("object_id 格式无效。", code=INVALID_INPUT)
        await self.load_cookies()
        return self.register(
            {
                "url": object_url(object_id),
                "object_id": object_id,
                "filename": filename or object_id,
            }
        )

    async def download(
        self,
        resource_id: str,
        filename: str = "",
        subdir: str = "",
        preserve_structure: bool = False,
        on_conflict: str = "error",
    ) -> dict:
        return await download_resource(
            self.session,
            resource_id,
            filename=filename,
            subdir=subdir,
            preserve_structure=preserve_structure,
            on_conflict=on_conflict,
        )
