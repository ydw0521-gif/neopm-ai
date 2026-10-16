class AIError(Exception):
    """对外返回固定、脱敏的 AI 错误，不携带服务商原始响应。"""

    def __init__(self, code, message, status=400, retryable=False, unknown=False, usage=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable
        self.unknown = unknown
        # 失败响应也可能已计费，只携带校验后的 Token 计数，不携带模型正文。
        self.usage = usage or {}
