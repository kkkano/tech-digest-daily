"""
模板模块
提供温暖纸质杂志风 HTML 邮件模板
"""

from .email_template import EditorialEmailTemplate, EmailTemplate, MAX_HTML_BYTES

__all__ = ["EditorialEmailTemplate", "EmailTemplate", "MAX_HTML_BYTES"]
