# -*- coding: utf-8 -*-
"""生成真实运行截图：用微软雅黑渲染中文，捕获 unittest 与 demo 的真实输出。

必须用带 PIL 的解释器运行：
  C:/Users/mayuzhou/.workbuddy/binaries/python/envs/default/Scripts/python.exe tests/make_screenshots.py
"""
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.join(ROOT, "screenshots")
WORK = os.path.join(ROOT, ".work")
FONT_PATH = "C:/Windows/Fonts/msyh.ttc"
PY = sys.executable

os.makedirs(SHOTS, exist_ok=True)
os.makedirs(WORK, exist_ok=True)


def font(size):
    return ImageFont.truetype(FONT_PATH, size)


def run(cmd, cwd):
    """subprocess 必须 stderr=subprocess.STDOUT 才能捕获 unittest 输出。"""
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    return p.stdout, p.returncode


def render(lines, title, out_path, width=1000, line_h=26, max_lines=34):
    lines = lines[:max_lines]
    height = 70 + line_h * len(lines) + 30
    img = Image.new("RGB", (width, height), (18, 22, 30))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, 56], fill=(30, 41, 59))
    d.text((20, 15), title, font=font(20), fill=(125, 211, 252))
    y = 70
    for ln in lines:
        ln = ln.replace("\t", "    ")
        if len(ln) > 110:
            ln = ln[:107] + "..."
        d.text((20, y), ln, font=font(15), fill=(220, 226, 235))
        y += line_h
    img.save(out_path)
    return out_path


def main():
    # 截图 1：单元测试真实输出
    out, rc = run([PY, "-m", "unittest", "discover", "-s", "tests", "-v"], ROOT)
    lines = out.splitlines()
    render(lines, "context-budget-planner - unittest (exit %d)" % rc,
           os.path.join(SHOTS, "01-tests.png"))

    # 截图 2：demo 真实运行输出
    out2, rc2 = run([PY, "src/context_budget.py"], ROOT)
    render(out2.splitlines(), "context-budget-planner - demo (exit %d)" % rc2,
           os.path.join(SHOTS, "02-demo.png"))

    print("screenshots written:")
    for f in sorted(os.listdir(SHOTS)):
        print(" ", f, os.path.getsize(os.path.join(SHOTS, f)), "bytes")


if __name__ == "__main__":
    main()
