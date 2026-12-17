#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 Codex 生成的原始素材处理成网页用的素材，并自动测量"试穿对齐"所需的锚点。

  python3 tools/build_assets.py --raw <assets_raw 目录> --out web/assets

输出：
  web/assets/items/<item_id>.webp      商品图（裁掉透明边、最长边 560px）
  web/assets/bodies/<form>_<size>.webp 人台（高 900px）
  web/assets/backdrop.webp             背景
  web/assets/fit.json                  对齐锚点：人台的脖子/肩/腰/臀/脚，衣服的领口宽/腰宽，均为相对比例
需要 Pillow（只用于这个离线构建脚本；服务运行不依赖它）。
"""
import argparse
import csv
import glob
import json
import os

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(HERE), "data")


def trim(im):
    im = im.convert("RGBA")
    return im.crop(im.getchannel("A").point(lambda p: 255 if p > 24 else 0).getbbox())


def _mask(im):
    return np.array(im.getchannel("A")) > 40


def _runs(row):
    d = np.diff(np.r_[0, row.astype(np.int8), 0])
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0]))


def body_anchors(im):
    """人台锚点（相对人台裁剪后宽高的比例）。手臂与躯干分离时，只取包含中线的那一段作为躯干宽度。"""
    m = _mask(im)
    H, W = m.shape
    ry = int(H * 0.35)
    cols = np.where(m[ry])[0]
    cx = int((cols[0] + cols[-1]) / 2)
    r = max(2, W // 60)

    def central(y):
        for a, b in _runs(m[y]):
            if a <= cx < b:
                return b - a
        rs = _runs(m[y])
        if len(rs) >= 2:  # 中线落在两腿之间：取最中间两段的外沿
            rs = sorted(rs, key=lambda q: abs((q[0] + q[1]) / 2 - cx))[:2]
            return max(q[1] for q in rs) - min(q[0] for q in rs)
        return 0

    def extent(y):
        xs = np.where(m[y])[0]
        return (xs[-1] - xs[0] + 1) if len(xs) else 0

    head_top = next(y for y in range(H) if m[y].any())
    head_w = max(central(y) for y in range(int(H * 0.01), int(H * 0.09)))
    ys = range(int(H * 0.05), int(H * 0.20))
    neck_y = min(ys, key=central)
    neck_w = central(neck_y)
    shoulder_y = next((y for y in range(neck_y, int(H * 0.35)) if extent(y) > 2.6 * neck_w), int(H * 0.18))
    sy = min(H - 1, shoulder_y + int(H * 0.025))
    crotch_y = next((y for y in range(int(H * 0.38), int(H * 0.75)) if not m[y, cx - r:cx + r + 1].all()), int(H * 0.5))
    if not 0.45 * H <= crotch_y <= 0.52 * H:  # 大码人台两腿并拢时找不到裆部缝隙：按同一套生成规格（统一取景）取典型值
        crotch_y = int(H * 0.485)
    hip_y = crotch_y - int(H * 0.035)
    waist_y = min(range(sy + int(H * 0.08), hip_y - int(H * 0.04)), key=central)
    low = range(int(H * 0.85), H)
    widest = max(low, key=extent)
    base_w = extent(widest)
    base_top = next((y for y in range(widest, int(H * 0.7), -1) if extent(y) < 0.6 * base_w), widest)
    f = lambda v: round(float(v), 4)
    return {k: f(v) for k, v in {"w": W, "h": H, "head_top": head_top / H, "head_w": head_w / W, "neck_y": neck_y / H, "neck_w": neck_w / W, "shoulder_y": sy / H, "shoulder_w": extent(sy) / W,
            "waist_y": waist_y / H, "waist_w": central(waist_y) / W, "hip_y": hip_y / H, "hip_w": central(hip_y) / W,
            "crotch_y": crotch_y / H, "feet_y": base_top / H, "cx": cx / W, "aspect": W / H}.items()}


def item_kind(name_en, slot):
    n = name_en.lower()
    if slot == "shoes":
        return "shoes"
    if slot == "acc":
        for k, v in (("beanie", "hat"), ("hat", "hat"), ("cap", "hat"), ("earring", "ears"), ("necklace", "neck"),
                     ("long scarf", "scarf_long"), ("scarf", "scarf"), ("watch", "wrist"), ("bracelet", "wrist"),
                     ("suitcase", "floor"), ("carry-on", "floor"), ("luggage", "floor"), ("tote", "bag_l"), ("bag", "bag")):
            if k in n:
                return v
        return "bag"
    if any(k in n for k in ("trouser", "pants", "jeans", "skirt", "chino", "jogger")):
        return "bottom"
    if any(k in n for k in ("dress", "jumpsuit", "maxi")):
        return "dress"
    if "coat" in n:
        return "coat"
    return "top"


def item_anchor(im, kind):
    """衣服的参考宽度：上装取 15% 高度处（肩线附近）宽度，下装取 4% 高度处（腰头）宽度。"""
    m = _mask(im)
    H, W = m.shape
    if kind in ("top", "dress", "coat"):
        ys = [int(H * f) for f in (0.12, 0.15, 0.18)]
    elif kind == "bottom":
        ys = [int(H * f) for f in (0.02, 0.04, 0.06)]
    else:
        return {"ref_w": 1.0, "aspect": W / H}
    ws = []
    for y in ys:
        rs = _runs(m[y])
        if rs:
            ws.append(rs[-1][1] - rs[0][0])
    return {"ref_w": (max(ws) / W) if ws else 1.0, "aspect": W / H}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(os.path.join(a.out, "items"), exist_ok=True)
    os.makedirs(os.path.join(a.out, "bodies"), exist_ok=True)
    cat = {}
    with open(os.path.join(DATA, "catalog.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            slot = {"女装": "top", "男装": "top", "鞋履": "shoes", "箱包配饰": "acc"}.get(r["category"])
            if slot:
                cat[r["item_id"]] = (r["name_en"], slot)
    fit = {"items": {}, "bodies": {}}
    for p in sorted(glob.glob(os.path.join(a.raw, "C*.png"))):
        iid = os.path.basename(p)[:-4]
        if iid not in cat:
            continue
        im = trim(Image.open(p))
        kind = item_kind(*cat[iid])
        fit["items"][iid] = dict(item_anchor(im, kind), kind=kind)
        im.thumbnail((560, 560), Image.Resampling.LANCZOS)
        im.save(os.path.join(a.out, "items", iid + ".webp"), "WEBP", quality=80, method=4)
    bodies = sorted(glob.glob(os.path.join(a.raw, "bodies", "*.png")))
    if not bodies and os.path.exists(os.path.join(a.raw, "MANNEQUIN.png")):
        bodies = [os.path.join(a.raw, "MANNEQUIN.png")]
    for p in bodies:
        key = os.path.basename(p)[:-4]
        key = "N_M" if key == "MANNEQUIN" else key
        im = trim(Image.open(p))
        im.thumbnail((900, 900), Image.Resampling.LANCZOS)
        fit["bodies"][key] = body_anchors(im)
        im.save(os.path.join(a.out, "bodies", key + ".webp"), "WEBP", quality=82, method=4)
    bd = os.path.join(a.raw, "BACKDROP.png")
    if os.path.exists(bd):
        b = Image.open(bd).convert("RGB")
        b.thumbnail((900, 1350), Image.Resampling.LANCZOS)
        b.save(os.path.join(a.out, "backdrop.webp"), "WEBP", quality=78, method=6)
    with open(os.path.join(a.out, "fit.json"), "w", encoding="utf-8") as f:
        json.dump(fit, f, ensure_ascii=False, indent=1)
    print("items %d, bodies %s" % (len(fit["items"]), sorted(fit["bodies"])))


if __name__ == "__main__":
    main()
