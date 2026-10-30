"""合同测试使用的日志索引上下文。"""
from contextlib import contextmanager
import logging

from ops.logging import DatabaseLogHandler


@contextmanager
def indexed_events():
    logger = logging.getLogger('neopm.runtime')
    previous = (logger.handlers[:], logger.level, logger.propagate, logger.disabled)
    handler = DatabaseLogHandler()
    logger.handlers = [handler]; logger.setLevel(logging.INFO); logger.propagate = False; logger.disabled = False
    try:
        yield
    finally:
        logger.handlers, logger.level, logger.propagate, logger.disabled = previous
        handler.close()

