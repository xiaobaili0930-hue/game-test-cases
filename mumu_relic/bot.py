import argparse
import sys
import queue
import threading
import json
from pathlib import Path
import re
import subprocess
import time
import unicodedata
from io import BytesIO

BOT_VERSION = "1.3.1"
GUI_COMMANDS = None
GUI_STATUS = None
GUI_STOP = threading.Event()


def report_state(state):
    if GUI_STATUS is not None:
        GUI_STATUS.put(state)




def base_rate(text):
    text = unicodedata.normalize("NFKC", text).replace(" ", "")
    match = re.search(
        r"胜率[:：]?(\d{1,3})%(?:\+\d{1,3}%)?$",
        text,
    )
    if not match:
        return None

    value = int(match[1])
    return value if 0 <= value <= 100 else None


def decide(rows):
    reward_continue = [r for r in rows
        if '点击任意位置继续' in r[0].replace(' ', '')
        and r[1] >= 0.50 and 0.20 < r[2] < 0.80
        and 0.80 < r[3] < 0.98]
    if len(reward_continue) == 1:
        return '关闭宝物展示', None, 0.50, 0.50
    happy_collect = [r for r in rows
        if r[0].replace(' ', '') in ('开心收下', '再开一组', '确定')
        and r[1] >= 0.50 and 0.25 < r[2] < 0.75
        and 0.80 < r[3] < 0.98]
    if len(happy_collect) == 1:
        return happy_collect[0][0].replace(' ', ''), None, happy_collect[0][2], happy_collect[0][3]
    if len(happy_collect) > 1:
        return None
    finished = any(
        '探险结束' in text and score >= 0.60 and y < 0.20
        for text, score, x, y in rows
    )
    collect = [r for r in rows if r[0].replace(' ', '') == '收下'
               and r[1] >= 0.50 and 0.30 < r[2] < 0.70
               and 0.80 < r[3] < 0.98]
    if finished:
        if len(collect) == 1:
            return '收下', None, collect[0][2], collect[0][3]
        return None
    home_title = any(
        '遗迹探险' in text and score >= 0.65 and y < 0.15
        for text, score, x, y in rows
    )
    home = [r for r in rows if '去探险' in r[0].replace(' ', '')
            and r[1] >= 0.55 and 0.30 < r[2] < 0.80
            and 0.75 < r[3] < 0.93]
    if home_title and len(home) == 1:
        return '去探险', None, home[0][2], home[0][3]

    def button(word, left, right):
        hits = [r for r in rows if r[0].replace(' ', '') == word
                and r[1] >= 0.50 and left < r[2] < right
                and 0.65 < r[3] < 0.92]
        return hits[0] if len(hits) == 1 else None

    fight = button('战斗', 0.55, 0.95)
    leave = button('撤离', 0.05, 0.45)
    # The stylized fight label can disappear from OCR. Use independent
    # Boss-page anchors, with the visible left button providing button height.
    if fight is None and leave is not None:
        boss_banner = any(
            '挡住了去路' in text.replace(' ', '') and score >= 0.65
            and 0.25 < x < 0.75 and 0.50 < y < 0.65
            for text, score, x, y in rows
        )
        fight_details = [
            r for r in rows
            if '失败会损失部分宝藏' in r[0].replace(' ', '')
            and r[1] >= 0.75 and 0.55 < r[2] < 0.95
            and 0.01 < r[3] - leave[3] < 0.065
        ]
        if boss_banner and len(fight_details) == 1:
            detail = fight_details[0]
            fight = ('战斗', detail[1], detail[2], leave[3])
    boss_hint = any('胜率' in r[0] or r[0].strip() in ('战斗', '撤离')
                    for r in rows if r[3] > 0.5)
    if fight and leave:
        anchors = [r for r in rows if '我方胜率' in r[0].replace(' ', '')
                   and r[1] >= 0.60 and r[2] > 0.50 and r[3] > 0.75]
        values = []
        for r in rows:
            if r[1] < 0.65 or not (0.50 < r[2] < 0.98 and 0.75 < r[3] < 0.98):
                continue
            text = unicodedata.normalize('NFKC', r[0]).replace(' ', '')
            value = base_rate(text)
            if value is None and re.fullmatch(r'\d{1,3}%(?:\+\d{1,3}%)?', text):
                if any(a[2] < r[2] and abs(a[3] - r[3]) < 0.035 for a in anchors):
                    value = base_rate('胜率' + text)
            if value is not None:
                values.append(value)
        if len(values) != 1:
            return None
        rate = values[0]
        hit = fight if rate >= 30 else leave
        return ('战斗' if rate >= 30 else '撤离'), rate, hit[2], hit[3]
    if boss_hint:
        return None

    title = any('探险第' in t and '层' in t and s >= 0.60 and y < 0.15
                for t, s, x, y in rows)
    forward = [r for r in rows if r[0].replace(' ', '') == '前进'
               and r[1] >= 0.50 and 0.35 < r[2] < 0.65
               and 0.78 < r[3] < 0.92]
    if title and len(forward) == 1:
        return '前进', None, forward[0][2], forward[0][3]
    return None


def image_forward_action(rows, image):
    """Fallback for a missed OCR label: verify the green torch button."""
    import numpy as np

    # Keep overlays and Boss decisions out of this fallback.
    if any(any(word in text.replace(' ', '') for word in
               ('胜率', '战斗', '撤离', '点击任意', '探险结束', '收下', '再开一组', '确定', '点金之触', '价值提升'))
           for text, score, x, y in rows):
        return None
    if not any('探险第' in text and '层' in text and score >= 0.60
               and y < 0.15 for text, score, x, y in rows):
        return None
    width, height = image.size
    if width >= height:
        return None
    yy, xx = np.mgrid[-1:1:96j, -1:1:96j]
    radius = np.sqrt(xx * xx + yy * yy)
    ring = (radius > 0.48) & (radius < 0.83)
    core = radius < 0.45
    for cy in (0.81, 0.82, 0.83, 0.84):
        for scale in (0.15, 0.165, 0.18):
            r = width * scale
            cx, center_y = width * 0.5, height * cy
            crop = image.crop((round(cx-r), round(center_y-r),
                               round(cx+r), round(center_y+r)))
            a = np.asarray(crop.convert('RGB').resize((96, 96)), dtype=float)
            red, green, blue = a[:, :, 0], a[:, :, 1], a[:, :, 2]
            emerald = ((green > 110) & (green > red * 1.20)
                       & (green > blue * 0.95))
            flame = ((red > 175) & (green > 65) & (green < red * 0.92)
                     & (blue < green * 0.75))
            # The ring must surround the center on all four sides. This
            # excludes the off-center green evacuation panel on Boss pages.
            if emerald[ring].mean() < 0.65 or flame[core].mean() < 0.025:
                continue
            quadrants = [(xx < 0) & (yy < 0), (xx >= 0) & (yy < 0),
                         (xx < 0) & (yy >= 0), (xx >= 0) & (yy >= 0)]
            if all(emerald[ring & quadrant].mean() >= 0.45
                   for quadrant in quadrants):
                return '前进', None, 0.50, cy
    return None


def read_console_key():
    if GUI_STOP.is_set():
        raise KeyboardInterrupt
    if GUI_COMMANDS is not None:
        try:
            return GUI_COMMANDS.get_nowait()
        except queue.Empty:
            return ''
    # Windows console input; does not require Enter.
    try:
        import msvcrt
    except ImportError:
        return ''
    if msvcrt.kbhit():
        return msvcrt.getwch().lower()
    return ''


def wait_for_resume(read_key=None):
    read_key = read_key or read_console_key
    report_state('已暂停')
    print('已暂停。点击悬浮窗的继续，或在控制台按 R。', flush=True)
    while True:
        if read_key() == 'r':
            report_state('运行中')
            print('已继续，将重新截图并确认后再点击。', flush=True)
            return
        time.sleep(0.05)


def wait_with_controls(seconds=0, read_key=None):
    read_key = read_key or read_console_key
    deadline = time.monotonic() + seconds
    while True:
        if read_key() == 'p':
            wait_for_resume(read_key)
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))


def main():
    print(f"脚本版本：{BOT_VERSION}（基础胜率判断版，忽略右侧加成）", flush=True)
    print("运行文件：" + str(Path(__file__).resolve()), flush=True)
    import numpy as np
    from PIL import Image
    from rapidocr_onnxruntime import RapidOCR

    parser = argparse.ArgumentParser()
    parser.add_argument("--adb", required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--console", action="store_true", help="不显示悬浮控制窗")
    parser.add_argument("--floating", action="store_true", help="显示悬浮控制窗")
    args = parser.parse_args()

    if not re.fullmatch(r"127\.0\.0\.1:\d{1,5}", args.serial):
        parser.error("连接地址应为 127.0.0.1:16416")

    def adb(*parts):
        return subprocess.run(
            [args.adb, *parts],
            check=True,
            capture_output=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout

    adb("connect", args.serial)

    def device(*parts):
        return adb("-s", args.serial, *parts)

    if device("get-state").strip() != b"device":
        raise RuntimeError("未连接到模拟器，请检查 ADB 设置")

    ocr = RapidOCR()
    previous = None
    unknown = 0
    unknown_since = None

    print(
        "实际点击模式" if args.run else "试运行：只识别，不点击",
        flush=True,
    )
    print("请打开游戏竖屏探险主页。P 暂停，R 继续，Ctrl+C 退出（按键前先点击本窗口）。", flush=True)

    report_state("运行中" if args.run else "试运行")
    try:
        while True:
            if wait_with_controls():
                previous = None
                unknown = 0
                unknown_since = None
            loop_delay = 0.5
            raw = device("exec-out", "screencap", "-p")
            image = Image.open(BytesIO(raw)).convert("RGB")
            width, height = image.size

            if width >= height:
                raise RuntimeError("请将游戏切换为竖屏")

            pixels = np.array(image)[:, :, ::-1].copy()
            result, _ = ocr(pixels)

            rows = []
            for box, text, score in result or []:
                x = sum(p[0] for p in box) / 4 / width
                y = sum(p[1] for p in box) / 4 / height
                rows.append((text, float(score), x, y))

            action = decide(rows)
            if action is None:
                action = image_forward_action(rows, image)
                if action is not None:
                    print('图像识别：前进按钮（不读取倍率和火把数量）', flush=True)

            if action is None:
                previous = None
                unknown += 1
                if unknown_since is None:
                    unknown_since = time.monotonic()
                print("等待画面 / 无法可靠识别", flush=True)

                if unknown >= 12 and time.monotonic() - unknown_since >= 25:
                    image.save("unrecognized.png")
                    Path("unrecognized.json").write_text(
                        json.dumps(rows, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    print(
                        "已暂停，截图保存为 unrecognized.png。",
                        flush=True,
                    )
                    print(
                        "识别到的文字：",
                        [(r[0], round(r[1], 3)) for r in rows],
                        flush=True,
                    )
                    wait_for_resume()
                    previous = None
                    unknown = 0
                    unknown_since = None
                    continue
            else:
                unknown = 0
                unknown_since = None
                name, rate, x, y = action

                stable = (
                    previous is not None
                    and action[:2] == previous[:2]
                    and abs(x - previous[2]) < 0.025
                    and abs(y - previous[3]) < 0.025
                )

                print(
                    f"{name}，基础胜率={rate}，"
                    f"位置=({x:.3f},{y:.3f})",
                    flush=True,
                )

                if stable and args.run:
                    if wait_with_controls():
                        previous = None
                        continue
                    device(
                        "shell", "input", "tap",
                        str(round(x * width)),
                        str(round(y * height)),
                    )
                    previous = None
                    loop_delay = 2.5 if name in ("战斗", "撤离") else 1.2
                else:
                    previous = action

            if wait_with_controls(loop_delay):
                previous = None
                unknown = 0
                unknown_since = None

    except KeyboardInterrupt:
        print("\n已停止", flush=True)


def run_floating():
    """Keep all Tk calls on the main thread; the bot runs in one worker."""
    import tkinter as tk
    from tkinter import messagebox
    global GUI_COMMANDS, GUI_STATUS
    GUI_COMMANDS, GUI_STATUS = queue.Queue(), queue.Queue()
    GUI_STOP.clear()
    root = tk.Tk()
    root.title(f'遗迹探险 {BOT_VERSION} · 启动中')
    root.attributes('-topmost', True)
    root.resizable(False, False)
    root.configure(bg='#202736')
    root.geometry('300x66+40+120')
    finished = threading.Event()
    closing = False
    errors = queue.Queue()

    def command(key):
        if not finished.is_set() and not closing:
            GUI_COMMANDS.put(key)

    def close():
        nonlocal closing
        if closing:
            return
        closing = True
        GUI_STOP.set()
        root.title('遗迹探险 · 正在退出')
        pause_button.configure(state='disabled')
        resume_button.configure(state='disabled')
        exit_button.configure(state='disabled')

    pause_button = tk.Button(root, text='暂停', command=lambda: command('p'),
                             bg='#f2ba4c', fg='#182030')
    resume_button = tk.Button(root, text='继续', command=lambda: command('r'),
                              bg='#53ce9a', fg='#182030')
    exit_button = tk.Button(root, text='退出', command=close,
                            bg='#e7737e', fg='#182030')
    for i, button in enumerate((pause_button, resume_button, exit_button)):
        button.configure(font=('Microsoft YaHei UI', 11), relief='flat',
                         cursor='hand2', takefocus=False)
        button.grid(row=0, column=i, padx=6, pady=13, sticky='nsew')
        root.columnconfigure(i, weight=1)
    root.protocol('WM_DELETE_WINDOW', close)

    def worker():
        try:
            main()
        except (KeyboardInterrupt, SystemExit):
            pass
        except Exception:
            import traceback
            details = traceback.format_exc()
            try:
                Path(__file__).resolve().with_name('bot_error.log').write_text(
                    details, encoding='utf-8')
            except OSError:
                pass
            errors.put(details)
        finally:
            finished.set()
            report_state('已停止')

    def refresh():
        while not GUI_STATUS.empty():
            status = GUI_STATUS.get_nowait()
            if not closing:
                root.title(f'遗迹探险 {BOT_VERSION} · ' + status)
        if not errors.empty() and not closing:
            details = errors.get_nowait()
            messagebox.showerror('运行失败',
                '已停止，错误记录在 bot_error.log。\n\n' + details[-1500:], parent=root)
        if finished.is_set():
            pause_button.configure(state='disabled')
            resume_button.configure(state='disabled')
            if closing:
                root.destroy()
                return
        root.after(100, refresh)

    threading.Thread(target=worker, daemon=True).start()
    root.after(100, refresh)
    try:
        root.mainloop()
    finally:
        GUI_STOP.set()


if __name__ == "__main__":
    try:
        if '--floating' in sys.argv or (sys.platform == 'win32' and '--console' not in sys.argv):
            run_floating()
        else:
            main()
    except Exception:
        import traceback
        details = traceback.format_exc()
        log_path = Path(__file__).resolve().with_name("bot_error.log")
        try:
            log_path.write_text(details, encoding="utf-8")
            print("程序异常，已保存日志：" + str(log_path), flush=True)
        except OSError:
            print("无法写入异常日志。", flush=True)
        print(details, flush=True)
        try:
            input("请保存报错信息，按回车退出。")
        except (EOFError, KeyboardInterrupt):
            pass
        raise SystemExit(1)

