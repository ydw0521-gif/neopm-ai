"""一次转换一个本地文件；stdout 仅用于 JSON 协议，SDK 日志不进入业务日志。"""
import contextlib
from io import BytesIO
import json
from pathlib import Path
import sys


def convert(request):
    from docling.datamodel.base_models import DocumentStream, InputFormat, ConversionStatus
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    path = Path(request['path'])
    options = PdfPipelineOptions()
    options.do_ocr = request['ocr']
    options.do_table_structure = True
    options.enable_remote_services = False
    options.allow_external_plugins = False
    options.document_timeout = request['timeout']
    options.accelerator_options = AcceleratorOptions(num_threads=request['threads'], device=AcceleratorDevice.CPU)
    if request['artifacts_path']:
        options.artifacts_path = Path(request['artifacts_path'])
    if request['ocr']:
        options.ocr_options = RapidOcrOptions(backend='onnxruntime')
    converter = DocumentConverter(allowed_formats=[InputFormat.PDF, InputFormat.DOCX],
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
    with BytesIO(path.read_bytes()) as source:
        result = converter.convert(DocumentStream(name=path.name, stream=source),
            max_num_pages=request['max_pages'], max_file_size=10 * 1024 * 1024)
    if result.status != ConversionStatus.SUCCESS:
        raise ValueError('Incomplete conversion')
    return {'markdown': result.document.export_to_markdown(), 'structure': result.document.export_to_dict()}


def main():
    try:
        request = json.load(sys.stdin)
        with contextlib.redirect_stdout(sys.stderr):
            payload = convert(request)
    except ImportError:
        payload = {'error': 'docling_unavailable'}
    except Exception:
        payload = {'error': 'document_parse_failed'}
    json.dump(payload, sys.stdout, ensure_ascii=False)


if __name__ == '__main__':
    main()
