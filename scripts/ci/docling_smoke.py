"""真实 SDK 离线 DOCX 冒烟；不访问数据库、模型接口或真实业务文件。"""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ai.knowledge.docling_runner import convert


def main():
    from docx import Document
    with tempfile.TemporaryDirectory(prefix='docling-smoke-') as directory:
        path = Path(directory) / 'sample.docx'
        document = Document()
        document.add_heading('Knowledge guide', level=1)
        document.add_heading('Approval', level=2)
        document.add_paragraph('Check the contract amount before submission.')
        table = document.add_table(rows=2, cols=2)
        for row, values in zip(table.rows, [('Field', 'Meaning'), ('Amount', 'Total price')]):
            for cell, value in zip(row.cells, values):
                cell.text = value
        document.save(path)
        result = convert({'path': str(path), 'ocr': False, 'threads': 2,
            'artifacts_path': '', 'max_pages': 100, 'timeout': 60})
        assert '# Knowledge guide' in result['markdown']
        assert 'Check the contract amount' in result['markdown']
        assert 'Total price' in result['markdown']
        assert result['structure']['texts']
        assert result['structure']['tables']
    print('Docling SDK offline DOCX smoke passed (headings, body, table, structured JSON).')


if __name__ == '__main__':
    main()
