# -*- coding: utf-8 -*-
"""生成编译用的 icon.ico（与运行时托盘图标同一套绘制逻辑）。"""
from pathlib import Path

from app import COLOR_RUN, make_icon_image, save_ico

if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "icon.ico"
    save_ico(make_icon_image(COLOR_RUN, 64), out)
    print(f"icon written: {out}")
