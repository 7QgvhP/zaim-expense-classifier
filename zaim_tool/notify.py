"""Windows の通知（画面の右下に出るトースト）を出す。

追加のライブラリを使わず、Windows に入っている PowerShell から、Windows の通知の機能（WinRT）を呼ぶ。
通知を出せなくても、本体の処理は止めない（記録のファイルに残す）。
"""

from __future__ import annotations

import base64
import subprocess
import sys
from xml.sax.saxutils import escape, quoteattr

# 通知を出すアプリの ID。PowerShell のものを借りる（自前の ID は、スタートメニューへの登録が必要なため）
APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

_SCRIPT = """
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml(@'
{xml}
'@)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app_id}').Show($toast)
"""


def toast_xml(title: str, lines: list[str], launch_uri: str | None = None) -> str:
    """通知の中身（XML）を作る。launch_uri があれば、通知を押したときにそれを開く。"""
    texts = "".join(f"<text>{escape(t)}</text>" for t in [title, *lines[:2]])
    launch = f' activationType="protocol" launch={quoteattr(launch_uri)}' if launch_uri else ""
    return f'<toast{launch}><visual><binding template="ToastGeneric">{texts}</binding></visual></toast>'


def show_toast(title: str, lines: list[str], launch_uri: str | None = None) -> bool:
    """通知を出す。出せたら True。Windows 以外や、失敗したときは False（例外にはしない）。"""
    if sys.platform != "win32":
        return False
    script = _SCRIPT.replace("{xml}", toast_xml(title, lines, launch_uri)).replace("{app_id}", APP_ID)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
