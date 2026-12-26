# ============================================================
# Module: Panel compression (panel_gzip.py)
# 模块：面板压缩
#
# Gzip for the dashboard pages and their JSON only. MCP traffic (/mcp, /sse)
# streams events, so it passes through untouched.
# 只压缩面板页面和 /api/ 的 JSON；MCP 的流式连接原样放行。
# ============================================================

from starlette.middleware.gzip import GZipMiddleware

_PAGES = {"/dashboard", "/starmap", "/desire"}


class PanelGZipMiddleware:
    def __init__(self, app, minimum_size: int = 1000, compresslevel: int = 5):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (path in _PAGES or path.startswith("/api/")):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)
