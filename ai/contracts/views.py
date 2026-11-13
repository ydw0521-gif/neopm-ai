from ai.views import AIView, response
from .schema import FIELDS


class FieldsView(AIView):
    def get(self, request):
        return response({'fields': list(FIELDS.values()), 'scenario': 'contract_autofill',
                         'file_types': ['txt', 'pdf', 'docx'], 'ocr_supported': False,
                         'notice': '扫描件需先完成 OCR；提取结果由调用系统核对和保存。'})
