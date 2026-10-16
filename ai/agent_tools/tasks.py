"""任务工具：查询当前会话关联分析任务的进度。"""
from ..services import get_task


class TaskTools:
    labels = (
        ('get_analysis_status', '查询分析进度'),
    )

    def __init__(self, context):
        self.context = context

    def get_analysis_status(self, task_id: str) -> dict:
        """查看当前对话合同任务状态；完成后可以调用生成合同草稿工具。"""
        self.context.registered('tasks', task_id)
        task = get_task(self.context.user, self.context.tenant_id, task_id)
        return {'task_id': str(task.pk), 'status': task.status, 'error_message': task.error_message}

