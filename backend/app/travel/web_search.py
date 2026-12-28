"""可选 web 搜索工具（原 StayOrRun agent.py::_web_search 的 best-effort Bing/Baidu HTML 抓取）。

结果只作参考，不代表已核实事实；失败返回空结果与中文 error，不抛出异常、不阻塞规划。
"""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote_plus

import httpx


async def web_search(query: str, num_results: int = 5) -> dict[str, Any]:
    """best-effort 网页搜索；任何异常都降级为 {engine:'none', results:[], error}。"""
    query = str(query or "").strip()
    try:
        count = min(max(int(num_results or 5), 1), 8)
    except (TypeError, ValueError):
        count = 5
    if not query:
        return {"engine": "none", "query": query, "results": [], "error": "搜索关键词为空"}
    engines = [
        ("bing", f"https://cn.bing.com/search?q={quote_plus(query)}&count={count}"),
        ("baidu", f"https://www.baidu.com/s?wd={quote_plus(query)}&rn={count}"),
    ]
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": "WhimNote/0.6 (travel; best-effort)"}) as client:
            for engine, url in engines:
                try:
                    response = await client.get(url)
                    response.raise_for_status()
                    text = response.text
                    if engine == "bing":
                        pattern = r'<li class="b_algo"[\s\S]*?<h2><a href="([^"]+)"[^>]*>([\s\S]*?)</a></h2>[\s\S]*?<p>([\s\S]*?)</p>'
                    else:
                        pattern = r'<h3[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>[\s\S]*?</h3>'
                    results: list[dict[str, str]] = []
                    for match in re.finditer(pattern, text, re.I):
                        url_value = html.unescape(match.group(1))
                        title = re.sub(r"<[^>]+>", "", html.unescape(match.group(2))).strip()
                        snippet = ""
                        if len(match.groups()) >= 3:
                            snippet = re.sub(r"<[^>]+>", "", html.unescape(match.group(3))).strip()
                        if title and url_value:
                            results.append({"title": title, "url": url_value, "snippet": snippet})
                        if len(results) >= count:
                            break
                    if results:
                        return {"engine": engine, "query": query, "results": results}
                except Exception:  # noqa: BLE001 - 单个引擎失败则换下一个
                    continue
    except Exception:  # noqa: BLE001 - 网络/客户端初始化失败统一降级
        pass
    return {"engine": "none", "query": query, "results": [], "error": "网页搜索暂时不可用"}
