#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把"人台单独穿一双鞋 / 戴一件配饰"的 AI 试穿图抠成可叠加的图层，让任意一套搭配都能真实"穿"在人台上。

  python3 tools/build_layers.py --raw <assets_raw 目录> --out web/assets

输入：assets_raw/bodies/<体型>.png（裸人台）、tryon/<体型>__<上装>.png、tryon_acc/<体型>__<鞋或配饰>.png（均 1024x1536，同一取景）
输出（与 web/assets/tryon/ 同一裁切框、同一尺寸，网页里直接重叠）：
  layers/<体型>__<鞋/配饰>.webp   透明图层：只保留鞋或配饰（鞋带底部渐变，配饰按差异抠出）
  cover/<体型>__<上装>.png        可见蒙版：鞋图层在哪些像素可见（衣服盖住的地方透明，网页据此让裤脚盖在鞋上）
原理：所有图由同一张裸人台改图得到，取景一致（头顶/底座偏移 ≤ 8px）。鞋：脚部区域整体换成"穿鞋"的那张图，
衣服盖住的地方除外；帽子、耳饰：头部区域整体替换；其余配饰：与裸人台逐像素比较，只取发生变化的区域并做形态学清理。
需要 numpy、scipy、Pillow（只在制作素材时使用，服务运行不依赖）。
"""
import argparse
import glob
import os

import numpy as np
from PIL import Image
from scipy import ndimage as nd

BOX = (200, 24, 824, 1512)      # 与 tryon 底图相同的裁切框
OUT_H = 900
SHOES = {"C025", "C026", "C027", "C028", "C029", "C030"}
HEAD = {"C036", "C038"}          # 耳饰、帽子：头部整体替换


def load(p):
    return np.asarray(Image.open(p).convert("RGBA")).astype(np.int16)


def diff(a, b):
    return np.abs(a[:, :, :3] - b[:, :, :3]).sum(2) + np.abs(a[:, :, 3] - b[:, :, 3]) * 2


def clean(m, r):
    st = np.ones((2 * r + 1, 2 * r + 1), bool)
    return nd.binary_closing(nd.binary_opening(m, st), st)


def anchors(bare):
    a = bare[:, :, 3] > 128
    H, W = a.shape
    ys = np.where(a.any(1))[0]
    cx = int(np.where(a[int(H * .35)])[0].mean())
    widths = [a[y].sum() for y in range(int(H * .05), int(H * .2))]
    neck = int(H * .05) + int(np.argmin(widths))
    # 底座上沿：从最宽的底部行往上，宽度骤减处
    low = range(int(H * .85), ys[-1] + 1)
    widest = max(low, key=lambda y: a[y].sum())
    base_top = next((y for y in range(widest, int(H * .7), -1) if a[y].sum() < .6 * a[widest].sum()), widest)
    return {"H": H, "W": W, "top": ys[0], "neck": neck, "cx": cx, "base_top": base_top}


def save(arr, path, alpha_only=False):
    if alpha_only:   # 遮挡蒙版存成"可见蒙版"：黑色 + alpha=255-遮挡，网页用 CSS mask-image 直接套在鞋图层上
        rgba = np.zeros(arr.shape + (4,), np.uint8)
        rgba[:, :, 3] = 255 - arr.clip(0, 255).astype("uint8")
        arr = rgba
    im = Image.fromarray(arr.clip(0, 255).astype("uint8"), "RGBA").crop(BOX)
    w = round(im.width * OUT_H / im.height)
    im = im.resize((w, OUT_H), Image.Resampling.LANCZOS)
    if alpha_only:
        im.save(path, optimize=True)
    else:
        im.save(path, "WEBP", quality=82, method=6)


def shoe_y0(an):
    return an["base_top"] - int(an["H"] * .105)      # 约到脚踝上方


def build_shoe(bare, img, an):
    H = an["H"]
    y0 = shoe_y0(an)
    ramp = np.clip((np.arange(H) - y0) / 40.0, 0, 1)[:, None]
    alpha = (img[:, :, 3] / 255.0) * ramp
    out = img.copy().astype(float)
    out[:, :, 3] = alpha * 255
    return out


def build_head(bare, img, an):
    H = an["H"]
    y1 = an["neck"] + int(H * .012)
    ramp = np.clip((y1 - np.arange(H)) / 24.0, 0, 1)[:, None]
    out = img.copy().astype(float)
    out[:, :, 3] = img[:, :, 3] * ramp
    return out


def region(item, an):
    H, W, cx, neck = an["H"], an["W"], an["cx"], an["neck"]
    m = np.zeros((H, W), bool)
    if item in ("C031", "C032"):                    # 手提包：右手（画面左侧）
        m[int(H * .38):int(H * .80), :cx - 40] = True
    elif item == "C037":                            # 登机箱：画面左侧落地
        m[int(H * .40):, :cx - 40] = True
    elif item == "C035":                            # 手表：左手腕（画面右侧）
        m[int(H * .38):int(H * .62), cx + 40:] = True
    elif item in ("C033", "C034"):                  # 围巾：颈部到胸前
        m[neck - int(H * .02):int(H * .50), cx - int(W * .22):cx + int(W * .22)] = True
    return m


def build_diff(bare, img, an, item):
    reg = region(item, an)
    d = diff(img, bare)
    # 只是变暗/变亮、色相没变的像素（配饰投在人台上的阴影）不算配饰
    ratio = (img[:, :, :3].astype(float) + 8) / (bare[:, :, :3].astype(float) + 8)
    shade = ((ratio.max(2) - ratio.min(2)) < .10) & (ratio.mean(2) > .55)
    m = (d > 70) & reg & (img[:, :, 3] > 40) & ~shade
    m = clean(m, 3)
    holes = nd.binary_fill_holes(m) & ~m           # 只补小洞（图案内部的细小缺口），不补两条围巾垂片之间那种大空隙
    lab_h, nh = nd.label(holes)
    if nh:
        hs = nd.sum(holes, lab_h, range(1, nh + 1))
        m |= np.isin(lab_h, [i + 1 for i, v in enumerate(hs) if v < 600])
    lab, n = nd.label(m)
    if n > 1:                                       # 只保留足够大的连通块，去掉零星噪点
        sizes = nd.sum(m, lab, range(1, n + 1))
        keep = [i + 1 for i, s in enumerate(sizes) if s >= max(400, .08 * sizes.max())]
        m = np.isin(lab, keep)
    m = nd.binary_erosion(m, np.ones((3, 3), bool), iterations=2)   # 边缘内收，避免带出一圈人台的象牙白
    soft = nd.gaussian_filter(m.astype(float), 1.0)
    out = img.copy().astype(float)
    out[:, :, 3] = img[:, :, 3] * soft
    return out


def cover_mask(bare, top_img, an):
    """衣服在脚部区域盖住了哪些像素（1=被衣服盖住，鞋要藏到下面）。"""
    H = an["H"]
    y0 = shoe_y0(an)
    m = np.zeros(bare.shape[:2], bool)
    m[y0:] = diff(top_img, bare)[y0:] > 70
    m = clean(m, 4)
    return nd.gaussian_filter(m.astype(float), 1.5) * 255


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    lay = os.path.join(a.out, "layers")
    cov = os.path.join(a.out, "cover")
    os.makedirs(lay, exist_ok=True)
    os.makedirs(cov, exist_ok=True)
    bares, ans = {}, {}
    for p in sorted(glob.glob(os.path.join(a.raw, "bodies", "?_?.png"))):
        k = os.path.basename(p)[:-4]
        bares[k] = load(p)
        ans[k] = anchors(bares[k])
    n_l = n_c = 0
    for p in sorted(glob.glob(os.path.join(a.raw, "tryon_acc", "*__C*.png"))):
        k, item = os.path.basename(p)[:-4].split("__")
        if k not in bares:
            continue
        img = load(p)
        if item in SHOES:
            out = build_shoe(bares[k], img, ans[k])
        elif item in HEAD:
            out = build_head(bares[k], img, ans[k])
        else:
            out = build_diff(bares[k], img, ans[k], item)
        save(out, os.path.join(lay, "%s__%s.webp" % (k, item)))
        n_l += 1
    for p in sorted(glob.glob(os.path.join(a.raw, "tryon", "*__C*.png"))):
        k, item = os.path.basename(p)[:-4].split("__")
        if k not in bares:
            continue
        save(cover_mask(bares[k], load(p), ans[k]), os.path.join(cov, "%s__%s.png" % (k, item)), alpha_only=True)
        n_c += 1
    # 在 fit.json 里登记每个人台有哪些图层、哪些上装有可见蒙版（网页据此决定用图层还是按锚点贴图）
    fp = os.path.join(a.out, "fit.json")
    import json
    fit = json.load(open(fp, encoding="utf-8"))
    fit["layers"], fit["cover"] = {}, {}
    for f in sorted(os.listdir(lay)):
        k, item = f[:-5].split("__")
        fit["layers"].setdefault(k, []).append(item)
    for f in sorted(os.listdir(cov)):
        k, item = f[:-4].split("__")
        fit["cover"].setdefault(k, []).append(item)
    json.dump(fit, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("layers", n_l, "cover masks", n_c)


if __name__ == "__main__":
    main()
