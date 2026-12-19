# -*- coding: utf-8 -*-
"""把模型目录里存在、但 model3.json 没登记的动作/表情补登记。

背景：Live2D 运行时只能通过 model3.json 里的 Motions/Expressions 启动动作，
LAppModel 没有 LoadExtraMotion（只有底层 Model 有）。所以"文件在、配置没写"
的动作等于不可用。本工具扫描目录，把漏登记的文件补进去，只追加、不改已有项，
写入前备份为 xxx.model3.orig.json。

用法：
    python tools/sync_model_assets.py                 # 只报告
    python tools/sync_model_assets.py --apply         # 实际写入
    python tools/sync_model_assets.py --apply --root Resources/v3
"""
from __future__ import print_function

import argparse
import io
import json
import os
import shutil
import sys

IDLE_HINTS = ("idle", "idel", "idle_", "stand", "wait")


def read_json(path):
    with io.open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path, data):
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent="\t"))
        f.write(u"\n")


def stem_of(filename):
    name = os.path.basename(filename)
    for suffix in (".motion3.json", ".exp3.json", ".motion3", ".exp3", ".json"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def guess_group(stem):
    lowered = stem.lower()
    if any(hint in lowered for hint in IDLE_HINTS):
        return "Idle"
    return "TapBody"


def scan(model_json):
    base = os.path.dirname(model_json)
    data = read_json(model_json)
    refs = data.setdefault("FileReferences", {})
    motions = refs.setdefault("Motions", {})
    expressions = refs.setdefault("Expressions", [])

    registered_motions = set()
    for items in motions.values():
        for item in items or []:
            name = (item.get("File") or "").replace("\\", "/")
            if name:
                registered_motions.add(name)
    registered_expressions = set(
        (e.get("File") or "").replace("\\", "/") for e in expressions)

    missing_motions = []
    missing_expressions = []
    for dirpath, _dirs, files in os.walk(base):
        for name in sorted(files):
            rel = os.path.relpath(os.path.join(dirpath, name), base).replace("\\", "/")
            if name.endswith(".motion3.json") and rel not in registered_motions:
                missing_motions.append(rel)
            elif name.endswith(".exp3.json") and rel not in registered_expressions:
                missing_expressions.append(rel)
    return data, motions, expressions, missing_motions, missing_expressions


def apply_changes(model_json, data, motions, expressions, missing_motions,
                  missing_expressions, dry_run=True):
    added_motions = []
    for rel in missing_motions:
        group = guess_group(stem_of(rel))
        motions.setdefault(group, []).append({
            "File": rel,
            "FadeInTime": 0.5,
            "FadeOutTime": 0.5,
        })
        added_motions.append((group, rel))

    added_expressions = []
    existing_names = set(e.get("Name") for e in expressions)
    for rel in missing_expressions:
        name = stem_of(rel)
        if name in existing_names:
            continue
        expressions.append({"Name": name, "File": rel})
        existing_names.add(name)
        added_expressions.append((name, rel))

    if dry_run or not (added_motions or added_expressions):
        return added_motions, added_expressions

    backup = os.path.join(os.path.dirname(model_json),
                          os.path.splitext(os.path.basename(model_json))[0] + ".orig.json")
    if not os.path.exists(backup):
        shutil.copy2(model_json, backup)
    write_json(model_json, data)
    return added_motions, added_expressions


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="写入 model3.json（默认只报告）")
    parser.add_argument("--root", default="Resources",
                        help="扫描根目录（默认 Resources；可传 Resources/v3 等子目录）")
    args = parser.parse_args()

    root = os.path.abspath(args.root)
    models = []
    for dirpath, _dirs, files in os.walk(root):
        if os.sep + ".git" in dirpath:
            continue
        for name in files:
            if name.endswith(".model3.json") and ".orig." not in name and ".bak" not in name:
                models.append(os.path.join(dirpath, name))
    models.sort()

    total = 0
    for path in models:
        data, motions, expressions, mm, me = scan(path)
        if not mm and not me:
            continue
        rel = os.path.relpath(path, root)
        print("== %s" % rel)
        for name in mm:
            print("   动作  + %-10s %s" % (guess_group(stem_of(name)), name))
        for name in me:
            print("   表情  + %-10s %s" % (stem_of(name), name))
        added_m, added_e = apply_changes(
            path, data, motions, expressions, mm, me, dry_run=not args.apply)
        total += len(added_m) + len(added_e)
        if args.apply and (added_m or added_e):
            print("   已写入（备份 %s）" % (
                os.path.basename(path).replace(".model3.json", ".model3.orig.json")))

    if total == 0:
        print("所有 model3.json 已登记目录下的全部动作/表情。")
    elif not args.apply:
        print("\n共 %d 项待补登记。加 --apply 写入。" % total)
    else:
        print("\n共补登记 %d 项。" % total)


if __name__ == "__main__":
    sys.exit(main())
