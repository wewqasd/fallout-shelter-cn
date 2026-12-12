#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply_review.py — 落地 2026-12-12 全量复检结果（专名考据 + 32 批审校 + 8 路裁决）。

输入：accepted.json（最终采纳清单）、data/i2_dump.json（同英文统一用）
输出：data/translations.json + 重建 data/en_zh_pairs.tsv / data/translations.tsv
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
JSON = os.path.join(ROOT, "data", "translations.json")
TSV = os.path.join(ROOT, "data", "translations.tsv")
ACCEPTED = os.path.join(ROOT, "审校", "全量复检_20261212", "accepted.json")

# 同一英文在旧/新文本中的统一：篮球场 shirts/skins 梗（3 个 key 共用一句英文）
UNIFY_NOTE = "篮球场 shirts/skins 梗：旧译「没有衬衫，也没有皮肤」读者看不懂，统一为带分队的解释版"


def save_tsv(path, table):
    with open(path, "w", encoding="utf-8") as f:
        for k, v in table.items():
            parts = v.split("\n")
            f.write(k + "\t" + parts[0] + "\n")
            for x in parts[1:]:
                f.write(x + "\n")


def main():
    cn = json.load(open(JSON, encoding="utf-8"))
    orig = dict(cn)
    fixes = json.load(open(ACCEPTED, encoding="utf-8"))

    for f in fixes:
        k = f["key"]
        assert k in cn, f"缺 key: {k}"
        assert cn[k] == f["current"], f"{k} 现译与清单不符:\n{cn[k]!r}\n!=\n{f['current']!r}"
        cn[k] = f["new"]

    en = {k: v[0] for k, v in json.load(open(os.path.join(ROOT, "data", "i2_dump.json"),
                                            encoding="utf-8")).items()}
    joke_key = "MrHandycamDialog_Wasteland_66"
    joke_en = en[joke_key]
    joke_cn = cn[joke_key]
    unified = [k for k in cn if en.get(k) == joke_en and cn[k] != joke_cn]
    for k in unified:
        cn[k] = joke_cn

    changed = [k for k in cn if cn[k] != orig[k]]
    print(f"translations.json: {len(cn)} 键，改动 {len(changed)} 键；同英文统一 {len(unified)} 键")
    for k in unified:
        print("  同句统一:", k)
    with open(JSON, "w", encoding="utf-8") as f:
        f.write(json.dumps(cn, ensure_ascii=False, indent=1) + "\n")

    subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "make_pairs.py"), ROOT], check=True)
    save_tsv(TSV, cn)
    print("en_zh_pairs.tsv / translations.tsv 已重建")


if __name__ == "__main__":
    main()
