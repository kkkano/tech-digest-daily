"""
邮件发送模块
支持 Resend（支持可选 RESEND_FROM_EMAIL）与 SMTP（QQ邮箱 / Gmail / 163 / Outlook）
邮件标题日期统一使用 DIGEST_TIMEZONE（默认 Asia/Shanghai）
"""

from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional
import os
import smtplib

import requests

from config import DigestConfig
from models import AISummary, DailyDigest, SourceResult
from templates.email_template import EditorialEmailTemplate, EmailTemplate


DEFAULT_RESEND_FROM = "Tech Digest <onboarding@resend.dev>"


def send_via_resend(
    to_email: str,
    subject: str,
    html_content: str,
    api_key: str,
    from_email: str = DEFAULT_RESEND_FROM,
) -> bool:
    """使用 Resend API 发送 HTML 邮件"""
    url = "https://api.resend.com/emails"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    data = {
        "from": from_email or DEFAULT_RESEND_FROM,
        "to": [to_email],
        "subject": subject,
        "html": html_content,
    }

    response = requests.post(url, json=data, headers=headers, timeout=30)
    if response.status_code in (200, 201):
        print(f"邮件发送成功 (Resend) -> {to_email}")
        return True
    print(f"邮件发送失败 (Resend HTTP {response.status_code}): {response.text[:300]}")
    return False


def send_via_smtp(
    to_email: str,
    subject: str,
    html_content: str,
    smtp_server: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    from_name: str = "Tech Digest Daily",
) -> bool:
    """使用 SMTP 发送 HTML 邮件（支持 SSL 465 与 STARTTLS 587）"""
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"{from_name} <{smtp_user}>"
        msg["To"] = to_email
        msg.attach(MIMEText(html_content, "html", "utf-8"))

        if smtp_port == 587:
            with smtplib.SMTP(smtp_server, smtp_port, timeout=30) as server:
                server.starttls()
                server.login(smtp_user, smtp_password)
                server.sendmail(smtp_user, to_email, msg.as_string())
        else:
            with smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=30) as server:
                server.login(smtp_user, smtp_password)
                server.sendmail(smtp_user, to_email, msg.as_string())

        print(f"邮件发送成功 (SMTP) -> {to_email}")
        return True
    except Exception as exc:
        print(f"邮件发送失败 (SMTP): {exc}")
        return False


def send_html_email(
    to_email: str,
    subject: str,
    html_content: str,
    config: Optional[DigestConfig] = None,
) -> bool:
    """自动选择发件通道：优先 Resend，其次 SMTP"""
    resend_api_key = (config.resend_api_key if config else os.environ.get("RESEND_API_KEY", "")).strip()
    resend_from = (
        config.resend_from_email if config else os.environ.get("RESEND_FROM_EMAIL", DEFAULT_RESEND_FROM)
    ).strip() or DEFAULT_RESEND_FROM

    if resend_api_key:
        return send_via_resend(to_email, subject, html_content, resend_api_key, from_email=resend_from)

    smtp_server = (config.smtp_server if config else os.environ.get("SMTP_SERVER", "")).strip()
    smtp_port = config.smtp_port if config else int(os.environ.get("SMTP_PORT", "465"))
    smtp_user = (config.smtp_user if config else os.environ.get("SMTP_USER", "")).strip()
    smtp_password = (config.smtp_password if config else os.environ.get("SMTP_PASSWORD", "")).strip()

    if smtp_server and smtp_user and smtp_password:
        return send_via_smtp(
            to_email, subject, html_content,
            smtp_server, smtp_port, smtp_user, smtp_password,
        )

    print("未配置邮件服务，请设置 RESEND_API_KEY 或 SMTP_* 环境变量")
    return False


def render_daily_digest_html(digest: DailyDigest) -> str:
    """渲染 DailyDigest 为最终兼容 HTML"""
    template = EditorialEmailTemplate()
    return template.render(digest)


def save_preview_html(html_content: str, output_dir: Path, filename: str = "preview_digest.html") -> Path:
    """将渲染后的 HTML 写入预览目录（不污染源码目录）"""
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / filename
    target.write_text(html_content, encoding="utf-8")
    return target


def send_daily_digest(
    digest: DailyDigest,
    config: DigestConfig,
    html_content: Optional[str] = None,
) -> bool:
    """发送新版 AI 情报日报"""
    rendered = html_content if html_content is not None else render_daily_digest_html(digest)
    subject = f"AI 技术情报日报 | {digest.date_display} - {digest.headline[:36]}"
    return send_html_email(config.to_email, subject, rendered, config=config)


def send_digest_email(
    results: list[SourceResult],
    to_email: str,
    ai_summary: Optional[AISummary] = None,
) -> bool:
    """向后兼容旧版发件入口"""
    cfg = DigestConfig.from_env()
    date_str = cfg.today_display()
    subject = f"AI 技术情报日报 - {date_str}"
    template = EmailTemplate()
    html_content = template.generate(results, date_str, ai_summary)
    return send_html_email(to_email, subject, html_content, config=cfg)
