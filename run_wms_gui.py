import tkinter as tk
from tkinter import messagebox
import subprocess
import webbrowser
import os
import sys
import signal


class WMSApp:
    def __init__(self, master):
        self.master = master
        master.title("仓储管理系统启动器")
        master.geometry("320x120")
        self.app_process = None

        self.label = tk.Label(master, text="点击下方按钮启动仓储管理系统")
        self.label.pack(pady=10)

        self.run_button = tk.Button(master, text="运行系统", command=self.run_app, width=20, height=2)
        self.run_button.pack(pady=5)

        master.protocol("WM_DELETE_WINDOW", self.on_close)

    def run_app(self):
        if self.app_process is None:
            # 以可执行/脚本所在目录作为基准路径，避免依赖当前工作目录 (cwd)
            if getattr(sys, 'frozen', False):
                base_dir = os.path.dirname(sys.executable)
            else:
                base_dir = os.path.dirname(os.path.abspath(__file__))

            # 优先查找同目录下的可执行文件 app.exe（用于 PyInstaller 打包后的部署）
            app_exe = os.path.join(base_dir, "app.exe")
            python_exe = os.path.join(base_dir, ".venv", "Scripts", "python.exe")
            app_py = os.path.join(base_dir, "app.py")

            if os.path.exists(app_exe):
                # 启动 app.exe，并把工作目录设为 app 所在目录，确保相对资源路径/DB 正确
                self.app_process = subprocess.Popen([app_exe], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, cwd=base_dir)
            else:
                # 回退：通过虚拟环境的 python 运行 app.py（开发时使用）
                if not os.path.exists(python_exe):
                    messagebox.showerror("错误", f"未找到虚拟环境 python.exe: {python_exe}")
                    return
                if not os.path.exists(app_py):
                    messagebox.showerror("错误", f"未找到 app.py 文件: {app_py}")
                    return
                # 启动 app.py，工作目录同样设为 base_dir
                self.app_process = subprocess.Popen([python_exe, app_py], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, cwd=base_dir)

            self.run_button.config(state=tk.DISABLED)
            self.label.config(text="系统已启动，正在打开浏览器...")
            self.master.after(1500, lambda: webbrowser.open("http://127.0.0.1:5000"))
        else:
            messagebox.showinfo("提示", "系统已在运行！")

    def on_close(self):
        if self.app_process:
            try:
                # Windows 下优雅终止 Flask 或 app.exe
                os.kill(self.app_process.pid, signal.CTRL_BREAK_EVENT)
            except Exception as e:
                print(f"关闭 app.py 失败: {e}")
        self.master.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = WMSApp(root)
    root.mainloop()
