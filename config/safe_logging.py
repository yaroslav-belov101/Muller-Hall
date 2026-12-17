import logging


class SafeFormatter(logging.Formatter):
    def format(self, record):
        import copy
        record = copy.copy(record)
        record.msg = "server error"
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return super().format(record)
