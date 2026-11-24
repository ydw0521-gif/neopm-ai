"""Channel-independent client for the existing Agent API."""
import asyncio
import sqlite3
import time
import uuid

from aiohttp import BasicAuth


class AgentError(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


class AgentClient:
    def __init__(self, http, url, client_id, secret, namespace):
        self.http = http
        self.url = url.rstrip('/')
        self.credentials = BasicAuth(client_id, secret)
        self.namespace = namespace
        self.token = ''
        self.expires = 0
        self.token_lock = asyncio.Lock()

    async def access_token(self):
        async with self.token_lock:
            if time.monotonic() >= self.expires:
                async with self.http.post(self.url + '/api/integration/token/',
                        data={'grant_type': 'client_credentials'}, auth=self.credentials,
                        allow_redirects=False) as response:
                    if response.status != 200:
                        raise AgentError(response.status, 'token_failed')
                    result = await response.json()
                self.token = result['access_token']
                self.expires = time.monotonic() + max(0, result['expires_in'] - 30)
            return self.token

    async def request(self, method, path, user, body=None):
        token = await self.access_token()
        headers = {'Authorization': 'Bearer ' + token, 'X-External-User-Id': user}
        async with self.http.request(method, self.url + '/api/ai/agent/' + path,
                headers=headers, json=body, allow_redirects=False) as response:
            if response.status == 401 and self.token == token:
                self.expires = 0
            if response.content_type != 'application/json':
                raise AgentError(response.status, 'invalid_response')
            result = await response.json()
            if response.status >= 300 or result.get('result') != '1':
                raise AgentError(response.status, result.get('code'))
            return result['data']

    async def reply(self, sender, message_id, text, conversation_id=None, on_conversation=None):
        user_id = uuid.uuid5(uuid.NAMESPACE_URL, f'{self.namespace}:{sender}')
        user = str(user_id)
        request_id = str(uuid.uuid5(user_id, message_id))
        if conversation_id:
            conversation = {'id': str(conversation_id)}
        else:
            conversations = await self.request('GET', 'conversations/', user)
            conversation = next(iter(conversations), None)
        for attempt in range(2):
            if conversation is None:
                conversation = await self.request('POST', 'conversations/', user, {})
            if on_conversation:
                # 在发送问题前持久化会话，恢复时不因会话排序改变而重复执行。
                await on_conversation(conversation['id'])
            try:
                result = await self.request('POST', f"conversations/{conversation['id']}/messages/",
                    user, {'request_id': request_id, 'message': text})
                break
            except AgentError as error:
                if error.code == 'message_already_received':
                    result = await self.request('GET', f"conversations/{conversation['id']}/", user)
                    if any(item['id'] == request_id and item['role'] == 'user' for item in result['messages']):
                        for question, answer in zip(result['messages'], result['messages'][1:]):
                            if question['id'] == request_id and answer['role'] == 'assistant':
                                return answer['content']
                    raise
                if attempt or (error.code not in ('conversation_full', 'conversation_unavailable')):
                    raise
                conversation = None

        messages = result['messages']
        for question, answer in zip(messages, messages[1:]):
            if question['id'] == request_id and answer['role'] == 'assistant':
                return answer['content']
        raise AgentError(502, 'missing_reply')


class MessageReceipts:
    """Persist delivery claims across restarts, without storing message text."""
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, received INTEGER NOT NULL)')
        self.db.execute('CREATE INDEX IF NOT EXISTS receipts_received ON receipts(received)')

    def claim(self, message_id):
        now = int(time.time())
        with self.db:
            self.db.execute('DELETE FROM receipts WHERE received < ?', (now - 7 * 86400,))
            result = self.db.execute('INSERT OR IGNORE INTO receipts VALUES (?, ?)', (message_id, now))
            return result.rowcount == 1
