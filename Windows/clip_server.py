import asyncio
import ctypes
import os
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
import winreg
from PIL import Image
import pyperclip
from pystray import Icon, Menu, MenuItem
import websockets
import subprocess

APP_NAME = "ClipSync"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

HOST = "0.0.0.0"
PORT = 5765
last_clip = ""
ws_loop = None
ws_stop = None
clients = set()
server_thread = None
is_running = False
tray_icon = None
window_instance = None


def is_autostart_enabled():
  try:
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ
    ) as key:
      winreg.QueryValueEx(key, APP_NAME)
      return True
  except FileNotFoundError:
    return False
  except Exception:
    return False

def ensure_firewall_rule():
  if not getattr(sys, "frozen", False):
    return

  exe_path = sys.executable
  rule_name = "ClipSync"

  # Check if a rule already exists for this exact executable
  check = subprocess.run(
      [
          "netsh",
          "advfirewall",
          "firewall",
          "show",
          "rule",
          f"name={rule_name}",
          "verbose",
      ],
      capture_output=True,
      text=True,
      creationflags=subprocess.CREATE_NO_WINDOW,
  )
  if check.returncode == 0 and exe_path.lower() in check.stdout.lower():
    return

  # Delete any outdated rule (e.g., if ClipSync.exe was moved) and add the current path
  ps_cmd = (
      f"Remove-NetFirewallRule -DisplayName '{rule_name}' -ErrorAction"
      f" SilentlyContinue; New-NetFirewallRule -DisplayName '{rule_name}'"
      f" -Direction Inbound -Program '{exe_path}' -Action Allow -Profile"
      " Private,Public"
  )
  ctypes.windll.shell32.ShellExecuteW(
      None, "runas", "powershell.exe", f'-NoProfile -Command "{ps_cmd}"', None, 0
  )

def set_autostart(enable: bool):
  if getattr(sys, "frozen", False):
    cmd = f'"{sys.executable}" --autostart'
  else:
    cmd = f'"{sys.executable}" "{os.path.abspath(__file__)}" --autostart'

  try:
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
    ) as key:
      if enable:
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
      else:
        winreg.DeleteValue(key, APP_NAME)
  except FileNotFoundError:
    pass
  except Exception as e:
    print(f"[ClipSync] Autostart registry error: {e}")


def get_local_ip():
  s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  try:
    s.connect(("8.8.8.8", 80))
    return s.getsockname()[0]
  except Exception:
    return "127.0.0.1"
  finally:
    s.close()


def create_tray_icon():
  if hasattr(sys, "_MEIPASS"):
    path = os.path.join(sys._MEIPASS, "logo.png")
  else:
    path = "logo.png"
  return Image.open(path)


async def ws_handler(ws):
  global last_clip
  clients.add(ws)
  try:
    if last_clip:
      await ws.send(last_clip)
    async for msg in ws:
      if isinstance(msg, str) and msg and msg != last_clip:
        last_clip = msg
        pyperclip.copy(msg)
  except websockets.ConnectionClosed:
    pass
  finally:
    clients.discard(ws)


async def broadcast(text):
  for ws in list(clients):
    try:
      await ws.send(text)
    except Exception:
      pass


def clipboard_monitor():
  global last_clip
  while True:
    if is_running:
      try:
        current = pyperclip.paste()
        if current != last_clip:
          last_clip = current
          if current and ws_loop and clients:
            asyncio.run_coroutine_threadsafe(broadcast(current), ws_loop)
      except Exception:
        pass
    time.sleep(0.5)


async def _serve():
  global ws_stop
  ws_stop = asyncio.get_running_loop().create_future()
  async with websockets.serve(
      ws_handler, HOST, PORT, ping_interval=30, ping_timeout=15
  ):
    await ws_stop


def start_server():
  global ws_loop
  ws_loop = asyncio.new_event_loop()
  asyncio.set_event_loop(ws_loop)
  ws_loop.run_until_complete(_serve())
  ws_loop = None


def do_start():
  global server_thread, is_running
  if not is_running:
    ensure_firewall_rule()
    is_running = True
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    update_tray_menu()

def do_stop():
  global is_running
  if is_running:
    is_running = False
    if ws_loop and ws_stop:
      ws_loop.call_soon_threadsafe(
          lambda: ws_stop.done() or ws_stop.set_result(None)
      )
    update_tray_menu()

def on_autostart_toggle(icon=None, item=None):
  new_state = not is_autostart_enabled()
  set_autostart(new_state)
  update_tray_menu()

def update_tray_menu():
  if tray_icon:
    local_ip = get_local_ip()
    status = "● Running" if is_running else "○ Stopped"
    toggle_label = "Stop Connection" if is_running else "Start Connection"
    tray_icon.menu = Menu(
        MenuItem(f"ClipSync  —  {status}", None, enabled=False),
        MenuItem(f"Address: {local_ip}", None, enabled=False),
        MenuItem("Open ClipSync", on_open_window, default=True),
        MenuItem(toggle_label, on_tray_toggle),
        MenuItem(
            "Start with Windows",
            on_autostart_toggle,
            checked=lambda item: is_autostart_enabled(),
        ),
        MenuItem("Quit", on_quit),
    )


def on_tray_toggle(icon, item):
  if is_running:
    do_stop()
  else:
    do_start()


def on_quit(icon, item):
  do_stop()
  icon.stop()
  os._exit(0)


def on_open_window(icon=None, item=None):
  threading.Thread(target=_open_window_thread, daemon=True).start()


def _open_window_thread():
  global window_instance
  try:
    if window_instance and window_instance.winfo_exists():
      window_instance.lift()
      window_instance.focus_force()
      return
  except Exception:
    pass

  window_instance = tk.Tk()
  window = window_instance

  if hasattr(sys, "_MEIPASS"):
    icon_path = os.path.join(sys._MEIPASS, "logo.ico")
  else:
    icon_path = "logo.ico"
  if os.path.exists(icon_path):
    window.iconbitmap(icon_path)
  ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
      "danielezeobinna.clipsync.0.9.0"
  )

  window.title("ClipSync")
  window.geometry("360x220")
  window.resizable(False, False)
  window.configure(bg="#1a1a2e")

  local_ip = get_local_ip()

  title_font = tkfont.Font(family="Segoe UI", size=16, weight="bold")
  label_font = tkfont.Font(family="Segoe UI", size=10)
  btn_font = tkfont.Font(family="Segoe UI", size=11, weight="bold")

  tk.Label(
      window, text="ClipSync", font=title_font, bg="#1a1a2e", fg="white"
  ).pack(pady=(20, 4))

  tk.Label(
      window,
      text="Connect Android to:",
      font=label_font,
      bg="#1a1a2e",
      fg="#aaaaaa",
  ).pack()

  tk.Label(
      window, text=f"{local_ip}", font=label_font, bg="#1a1a2e", fg="#1e90ff"
  ).pack(pady=(2, 16))

  toggle_btn = tk.Button(
      window, width=18, font=btn_font, bd=0, cursor="hand2", relief="flat"
  )

  def refresh_button():
    if is_running:
      toggle_btn.config(
          text="⏹️  Stop Connection",
          bg="#e74c3c",
          fg="white",
          command=lambda: [do_stop(), refresh_button()],
      )
    else:
      toggle_btn.config(
          text="▶️  Start Connection",
          bg="#1e90ff",
          fg="white",
          command=lambda: [do_start(), refresh_button()],
      )

  refresh_button()
  toggle_btn.pack(pady=4)

  tk.Label(
      window,
      text="Tray icon stays active when window is closed",
      font=tkfont.Font(family="Segoe UI", size=8),
      bg="#1a1a2e",
      fg="#555555",
  ).pack(pady=(12, 0))

  window.mainloop()


if __name__ == "__main__":
  lock_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
  try:
    lock_socket.bind(("localhost", 5766))
  except OSError:
    print("[ClipSync] Already running!")
    sys.exit(0)

  myappid = "danielezeobinna.clipsync.0.9.0"
  ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)

  # Refresh registry path if autostart is already enabled (in case .exe was moved)
  if is_autostart_enabled():
    set_autostart(True)

  monitor_thread = threading.Thread(target=clipboard_monitor, daemon=True)
  monitor_thread.start()

  is_autostart_launch = "--autostart" in sys.argv

  tray_icon = Icon("ClipSync", create_tray_icon(), "ClipSync")
  update_tray_menu()
  tray_icon.run_detached()

  if is_autostart_launch:
    do_start()
    # Refresh tray IP label 10 seconds after boot once Wi-Fi connects
    threading.Timer(10.0, update_tray_menu).start()
  else:
    on_open_window()
