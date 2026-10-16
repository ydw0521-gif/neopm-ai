"""首次创建私有开发配置；已有配置不会被覆盖。"""
import base64
import json
from pathlib import Path
import secrets


def main():
    root = Path(__file__).resolve().parent.parent
    directory = root / '.local'
    directory.mkdir(exist_ok=True)
    target = directory / 'settings.json'
    if target.exists():
        print('本地配置已存在，未覆盖。')
        return
    config = {'DJANGO_SECRET_KEY': secrets.token_urlsafe(64),
              'AI_ENCRYPTION_KEY': base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
              'AI_ENABLED': False, 'AI_ALLOWED_MODEL_HOSTS': ''}
    with target.open('x', encoding='utf-8') as output:
        json.dump(config, output, indent=2)
    print('已创建 .local/settings.json；密钥未输出。配置模型域名并显式启用后才允许调用。')


if __name__ == '__main__':
    main()
