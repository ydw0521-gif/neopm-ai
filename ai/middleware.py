class RequestBoundary:
    """在原调试中间件执行前移除 AI 请求的身份切换参数。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.startswith('/api/ai/') and 'debug' in request.GET:
            query = request.GET.copy()
            query.pop('debug', None)
            request.GET = query
        return self.get_response(request)
