"""部署后端到端验收：触发两个真实系统请求，经运维 API 验证来源隔离；不调用模型。"""
import argparse
from datetime import datetime, timedelta, timezone
from getpass import getpass
import json
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


class CheckFailure(Exception):
    """仅包含本脚本固定的可展示错误提示。"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ai-url', required=True, help='AI 前端同域 API 入口，如 http://127.0.0.1:18081')
    parser.add_argument('--our-url', required=True, help='Our 入口，如 http://127.0.0.1:18080')
    args = parser.parse_args()
    for value in (args.ai_url, args.our_url):
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            parser.error('地址仅支持不含凭证和查询参数的 HTTP(S) 入口。')
    ai_url, our_url = args.ai_url.rstrip('/'), args.our_url.rstrip('/')
    username = input('统一运维账号：').strip()
    password = getpass('密码（不回显）：')

    def request(url, token=None, body=None):
        headers = {'Accept': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        data = None
        if body is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(body).encode()
        with urlopen(Request(url, headers=headers, data=data), timeout=15) as response:
            return json.load(response), response.headers

    token = request(ai_url + '/api/auth/token/', body={'username': username, 'password': password})[0]['access']
    password = None
    systems = request(ai_url + '/api/ops/log-systems/', token)[0]['data']['items']
    available = {item['id'] for item in systems if item['backend'] == 'loki'}
    if not {'neopm-ai', 'our'}.issubset(available):
        raise CheckFailure('当前账号或部署配置尚未启用两个集中日志来源。')
    ai_id = request(ai_url + '/api/auth/me/', token)[1].get('X-Request-ID')
    our_id = request(our_url + '/api/health')[1].get('X-Our-Request-Id')
    if not ai_id or not our_id:
        raise CheckFailure('请求未返回日志关联编号，请确认两个系统已更新部署。')
    start = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()

    def logs(system, request_id):
        params = urlencode({'system':system, 'scope':'all', 'date_from':start, 'request_id':request_id})
        result = request(ai_url + '/api/ops/central-logs/?' + params, token)[0]['data']['items']
        if any(item['system'] != system for item in result):
            raise CheckFailure('检测到跨系统日志混入。')
        return result

    for _ in range(15):
        ai_items, our_items = logs('neopm-ai', ai_id), logs('our', our_id)
        if ai_items and any(item['event_code'] == 'health.completed' for item in our_items):
            break
        time.sleep(2)
    else:
        raise CheckFailure('30 秒内未采集到两个系统的新请求日志，请检查容器标签、Alloy 和 Loki。')
    if logs('our', ai_id) or logs('neopm-ai', our_id):
        raise CheckFailure('请求编号查询跨越了系统边界。')
    print('通过：两个真实系统日志已采集，步骤可查询，交叉请求编号未返回另一系统记录；模型调用为 0。')


if __name__ == '__main__':
    try:
        main()
    except CheckFailure as error:
        raise SystemExit(str(error)) from None
    except Exception:
        # 避免认证或上游异常意外输出凭证、内网地址与响应正文。
        raise SystemExit('验收未通过。请核对系统健康状态、统一运维权限及 docs/DEPLOY_TWO_SYSTEMS.md 中的检查步骤。') from None
