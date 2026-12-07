"""从部署明确授权的共享或租户目录读取附件，不接受绝对路径或 URL。"""
import json
import os
import stat
from contextlib import ExitStack
from pathlib import Path, PureWindowsPath

from .conf import integer, option
from .errors import AIError


def read_attachment(tenant_id, relative_path):
    roots = option('ATTACHMENT_ROOTS', '{}')
    try:
        roots = json.loads(roots) if isinstance(roots, str) else roots
        if not isinstance(roots, dict):
            raise ValueError
        # 非空映射启用隔离模式；未登记租户不能回退到共享目录。
        root_value = roots.get(str(tenant_id)) if roots else option('ATTACHMENT_ROOT', '')
        if not isinstance(root_value, str) or not root_value or not Path(root_value).is_absolute():
            raise ValueError
    except (ValueError, TypeError):
        raise AIError('attachment_storage_unavailable', '未配置可用的附件读取目录。', 503) from None

    # 同时拒绝 Windows 路径语法，保证跨部署环境的路径含义一致。
    if (not isinstance(relative_path, str) or not relative_path or '\\' in relative_path
            or ':' in relative_path or '\x00' in relative_path
            or PureWindowsPath(relative_path).drive or relative_path.startswith('/')
            or any(part in ('', '.', '..') for part in relative_path.split('/'))):
        raise AIError('invalid_attachment_path', '附件必须使用目录内的相对路径。')
    parts = relative_path.split('/')
    try:
        root = Path(root_value).resolve(strict=True)
        with ExitStack() as stack:
            if os.open in os.supports_dir_fd and hasattr(os, 'O_NOFOLLOW'):
                # Linux 用目录描述符逐层打开，拒绝符号链接，也避免父目录替换竞态。
                directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                stack.callback(os.close, directory)
                for part in parts[:-1]:
                    directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    stack.callback(os.close, directory)
                descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            else:
                target = root
                for part in parts:
                    target = target / part
                    if target.is_symlink() or (hasattr(target, 'is_junction') and target.is_junction()):
                        raise ValueError
                target.resolve(strict=True).relative_to(root)
                descriptor = os.open(target, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
            stream = stack.enter_context(os.fdopen(descriptor, 'rb'))
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError
            maximum = integer('MAX_FILE_BYTES', 10 * 1024 * 1024)
            if info.st_size > maximum:
                raise AIError('file_too_large', '文件超过大小限制。')
            raw = stream.read(maximum + 1)
            if len(raw) > maximum:
                raise AIError('file_too_large', '文件超过大小限制。')
            return parts[-1], raw
    except (OSError, ValueError):
        raise AIError('attachment_unavailable', '附件不存在、不可读取或不在授权目录内。', 400) from None
