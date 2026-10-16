from cryptography.fernet import Fernet, InvalidToken

from .conf import option
from .errors import AIError


def cipher():
    """使用独立部署密钥构造加密器，不复用 Django SECRET_KEY。"""
    try:
        key = option('ENCRYPTION_KEY', '')
        return Fernet(key.encode() if isinstance(key, str) else key)
    except (ValueError, TypeError):
        raise AIError('encryption_unavailable', '请配置独立的 AI_ENCRYPTION_KEY。', 503) from None


def encrypt(value):
    """将模型凭证或任务输入加密为可保存到数据库的文本。"""
    return cipher().encrypt(value.encode('utf-8')).decode('ascii')


def decrypt(value):
    """在后端使用密文时解密，密钥不匹配时返回统一错误。"""
    try:
        return cipher().decrypt(value.encode('ascii')).decode('utf-8')
    except (InvalidToken, UnicodeError, ValueError):
        raise AIError('credential_unavailable', '无法解密 AI 凭证，请检查加密密钥。', 503) from None
