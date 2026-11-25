"""群聊触发和会话隔离；只模拟平台事件，不连接真实机器人。"""
import importlib.util
from unittest import skipUnless
from django.test import SimpleTestCase


@skipUnless(importlib.util.find_spec('aiohttp'), '需安装渠道依赖')
class WecomGroupTests(SimpleTestCase):
    def frame(self, text='@助手 请问如何操作', chat_type='group', chat_id='group-one'):
        return {'cmd': 'aibot_msg_callback', 'headers': {'req_id': 'r'}, 'body': {
            'aibotid': 'bot', 'msgid': 'message', 'chattype': chat_type, 'chatid': chat_id,
            'from': {'userid': 'employee'}, 'msgtype': 'text', 'text': {'content': text}}}

    def parse(self, frame):
        from scripts.chat_gateway.wecom import parse_message
        return parse_message(frame, 'bot')

    def test_group_mention_is_accepted_and_removed_from_question(self):
        self.assertEqual(self.parse(self.frame()), ('employee', 'message', '请问如何操作'))
        self.assertEqual(self.parse(self.frame('请问 @助手 如何操作')), ('employee', 'message', '请问  如何操作'))

    def test_unmentioned_and_bare_mention_do_not_trigger(self):
        for text in ('普通聊天', '助手如何操作', 'mail@example.com', '@助手', ' @助手  '):
            self.assertIsNone(self.parse(self.frame(text)))

    def test_wrong_bot_or_invalid_group_context_is_ignored(self):
        for key, value in (('aibotid', 'other'), ('chatid', ''), ('chatid', 'bad group'), ('chattype', 'unknown')):
            frame = self.frame()
            frame['body'][key] = value
            self.assertIsNone(self.parse(frame))
        frame = self.frame()
        frame['cmd'] = 'aibot_event_callback'
        self.assertIsNone(self.parse(frame))

    def test_single_chat_remains_unchanged(self):
        from scripts.chat_gateway.wecom import agent_sender
        frame = self.frame('普通提问', 'single')
        self.assertEqual(self.parse(frame), ('employee', 'message', '普通提问'))
        self.assertEqual(agent_sender(frame, 'employee'), 'employee')

    def test_group_scope_is_stable_and_isolated_by_group_and_employee(self):
        from scripts.chat_gateway.wecom import agent_sender
        frame = self.frame()
        first = agent_sender(frame, 'employee')
        self.assertEqual(first, agent_sender(frame, 'employee'))
        self.assertNotEqual(first, agent_sender(self.frame(chat_id='other'), 'employee'))
        self.assertNotEqual(first, agent_sender(frame, 'other-employee'))
        self.assertNotEqual(first, agent_sender(self.frame(chat_type='single'), 'employee'))
