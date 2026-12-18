"""本机系统“另存为”文件选择对话框（基于 Tkinter，延迟导入以便无 GUI 环境测试）。"""

from __future__ import annotations


def desktop_dir() -> str:
    """返回当前用户桌面目录（Windows 走 Shell API，失败回退 ~/Desktop）。"""
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_DESKTOPDIRECTORY = 0x0010
        hr = ctypes.windll.shell32.SHGetFolderPathW(0, 0x0010, 0, 0, buf)
        if hr == 0 and buf.value:
            return str(buf.value)
    except Exception:  # noqa: BLE001
        pass
    from pathlib import Path

    desktop = Path.home() / "Desktop"
    return str(desktop if desktop.is_dir() else Path.home())


def ask_save_path(
    *,
    title: str,
    initial_dir: str,
    initial_file: str,
    defaultextension: str,
    filetypes: list[tuple[str, str]],
) -> str | None:
    """弹出系统另存为对话框，返回用户选择的完整路径；取消返回 None。"""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"系统文件对话框不可用：{exc}") from exc

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        root.update()
        chosen = filedialog.asksaveasfilename(
            parent=root,
            title=title,
            initialdir=initial_dir,
            initialfile=initial_file,
            defaultextension=defaultextension,
            filetypes=filetypes,
            confirmoverwrite=True,
        )
    finally:
        root.destroy()
    return str(chosen) if chosen else None
