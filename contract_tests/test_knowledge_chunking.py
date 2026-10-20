"""知识切分回归：问题边界、完整答案、长答案上下文及原文位置。"""
import re

from django.test import SimpleTestCase

from ai.errors import AIError
from ai.knowledge.services import split_segments


FAQ = '''# 发票同步手册

## 9. 常见返回问题

## 9.1 发票已被报销怎么办？

### 处理方法
1. 进入发票追溯。
2. 查询该发票被哪张单据引用。
3. 如果确需重新关联，需要先在原单据上删除关联发票。
4. 确认发票恢复为未报销状态后，再重新关联。

---

## 9.2 返回“发票类型为空”怎么办？

### 问题说明
部分发票识别过程中未识别到发票类型，推送报账时会被校验拦截。

### 处理方法
1. 进入发票追溯业务。
2. 找到对应发票。
3. 编辑发票信息。
4. 根据实际发票情况补充发票类型。
5. 保存后重新同步。

### 注意事项
发票类型必须根据实际发票准确选择，否则即使推送到报账系统也可能被驳回。

---

## 9.3 返回“制单人缺少主数据编号”怎么办？

### 问题说明
制单人在主数据中缺少编号或人员主数据未同步。

### 处理建议
提交人工处理，由管理员检查制单人人员主数据和主数据编号。

---

## 9.4 返回“合同编号不能为空 / 合同必填”怎么办？

### 问题说明
报账系统要求相关业务必须带合同编号，但当前单据合同信息为空。

### 处理方法
1. 检查金蝶 EAS 中原始单据是否已关联合同。
2. 检查合同是否属于可同步或可引用状态。
3. 如合同确实为空，需补充合同信息或按业务规则重新发起。

### 转人工条件
用户无法判断该业务是否必须关联合同，或合同主数据无法选择。

---

## 9.5 返回“结算方式不是现金时，收款账户不能为空”怎么办？

### 适用单据
费用报销。

### 问题说明
当结算方式不是现金时，系统要求填写收款账户。

### 处理方法
补充收款账户信息后重新同步。

---
'''


class KnowledgeChunkingTests(SimpleTestCase):
    def split(self, text, location='text'):
        return split_segments([{'text': text, 'location': location}])

    def test_adjacent_invoice_questions_are_complete_and_separate(self):
        chunks = self.split(FAQ)
        self.assertEqual(len(chunks), 5)
        for number, chunk in enumerate(chunks, 1):
            self.assertEqual(re.findall(r'^## (9\.\d+) ', chunk['text'], re.M), ['9.' + str(number)])
            self.assertIn('# 发票同步手册', chunk['text'])
            self.assertNotIn('---', chunk['text'])
        self.assertIn('### 问题说明', chunks[1]['text'])
        self.assertIn('5. 保存后重新同步。', chunks[1]['text'])
        self.assertIn('即使推送到报账系统也可能被驳回。', chunks[1]['text'])
        self.assertIn('### 转人工条件', chunks[3]['text'])

    def test_deep_question_headings_keep_answer_subheadings(self):
        text = '# 手册\n## 发票\n### 类型为空怎么办？\n#### 原因分析\n类型未识别。\n#### 解决步骤\n补充类型。\n### 合同必填怎么办？\n#### 处理方法\n补充合同。'
        chunks = self.split(text)
        self.assertEqual(len(chunks), 2)
        self.assertIn('#### 解决步骤\n补充类型。', chunks[0]['text'])
        self.assertNotIn('合同必填', chunks[0]['text'])
        self.assertIn('## 发票', chunks[1]['text'])

    def test_generic_headings_and_named_answer_fields(self):
        chunks = self.split('# 手册\n## 发票类型为空\n### 问题说明\n未识别类型。\n### 处理方法\n补充类型。\n## 制单人缺编号\n### 处理建议\n联系管理员。')
        self.assertEqual(len(chunks), 2)
        self.assertIn('未识别类型。', chunks[0]['text'])
        self.assertIn('补充类型。', chunks[0]['text'])
        self.assertNotIn('联系管理员', chunks[0]['text'])

    def test_long_answer_keeps_question_and_never_overlaps_next_question(self):
        answer = '\n\n'.join('步骤%03d：检查发票并补充准确资料。' % i for i in range(90))
        text = '# 手册\n## 发票类型为空怎么办？\n\n' + answer + '\n\n## 合同必填怎么办？\n只需补充合同。'
        chunks = self.split(text)
        self.assertGreater(len(chunks), 2)
        prefix = '# 手册\n## 发票类型为空怎么办？\n\n'
        covered = set()
        for chunk in chunks[:-1]:
            self.assertTrue(chunk['text'].startswith(prefix))
            self.assertLessEqual(len(chunk['text']), 700)
            self.assertNotIn('合同必填', chunk['text'])
            offset = int(chunk['location'].rsplit(':', 1)[1])
            body = chunk['text'][len(prefix):]
            self.assertEqual(text[offset:offset + len(body)], body)
            covered.update(range(offset, offset + len(body)))
        start = text.index(answer)
        self.assertTrue(all(start + i in covered for i, char in enumerate(answer) if not char.isspace()))
        self.assertNotIn('发票类型为空', chunks[-1]['text'])
        self.assertEqual(chunks[-1]['text'], '# 手册\n## 合同必填怎么办？\n\n只需补充合同。')

    def test_plain_text_and_page_offsets_preserve_every_character(self):
        text = '  \n' + '普通文字内容。' * 220 + '\n '
        chunks = self.split(text, 'page:2')
        covered = set()
        for chunk in chunks:
            self.assertLessEqual(len(chunk['text']), 700)
            self.assertTrue(chunk['location'].startswith('page:2:'))
            offset = int(chunk['location'].rsplit(':', 1)[1])
            self.assertEqual(text[offset:offset + len(chunk['text'])], chunk['text'])
            covered.update(range(offset, offset + len(chunk['text'])))
        self.assertTrue(all(i in covered for i, char in enumerate(text) if not char.isspace()))

    def test_fenced_code_is_not_mistaken_for_question_or_separator(self):
        for fence in ('```', '~~~~'):
            with self.subTest(fence=fence):
                text = '# 手册\n## 示例\n说明。\n' + fence + '\n## 示例中的标题\n---\n' + fence + '\n后续说明。\n## 另一节\n其他内容。'
                chunks = self.split(text)
                self.assertEqual(len(chunks), 2)
                self.assertIn('## 示例中的标题\n---', chunks[0]['text'])
                self.assertIn('后续说明。', chunks[0]['text'])

    def test_unheaded_separators_are_hard_boundaries(self):
        for prefix in ('', '# 常见问题\n\n'):
            with self.subTest(prefix=prefix):
                chunks = self.split(prefix + '第一个问题及答案。\n\n---\n\n第二个问题及答案。')
                self.assertEqual([chunk['text'] for chunk in chunks],
                                 [prefix + '第一个问题及答案。', prefix + '第二个问题及答案。'])

    def test_question_in_document_title_does_not_merge_top_level_sections(self):
        chunks = self.split('# 如何使用系统？\n## 发票同步\n先选择发票。\n## 合同同步\n先选择合同。')
        self.assertEqual(len(chunks), 2)
        self.assertNotIn('合同同步', chunks[0]['text'])

    def test_unclosed_code_fence_does_not_lose_trailing_rule(self):
        chunks = self.split('## 示例\n```\n## 代码标题\n---')
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0]['text'].endswith('## 代码标题\n---'))

    def test_overlong_heading_is_rejected_before_embedding(self):
        with self.assertRaises(AIError) as failure:
            self.split('## ' + '标题' * 400 + '\n正文。')
        self.assertEqual(failure.exception.code, 'knowledge_capacity')

    def test_separate_pages_never_share_overlap(self):
        chunks = split_segments([{'location': 'page:1', 'text': '第一页。'},
                                 {'location': 'page:2', 'text': '第二页。'}])
        self.assertEqual(chunks, [{'location': 'page:1:0', 'text': '第一页。'},
                                  {'location': 'page:2:0', 'text': '第二页。'}])

    def test_empty_and_excessive_sections_keep_existing_errors(self):
        with self.assertRaises(AIError) as empty:
            self.split(' \n\n')
        self.assertEqual(empty.exception.code, 'empty_file')
        with self.assertRaises(AIError) as capacity:
            self.split('\n'.join('## 问题%d\n答案。' % i for i in range(251)))
        self.assertEqual(capacity.exception.code, 'knowledge_capacity')
