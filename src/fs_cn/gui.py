#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gui.py — 辐射避难所 一键汉化 GUI（EXE 主程序，fs_cn 包）。

功能：
  1) 自动定位游戏目录（game_dir 的多源扫描）；找不到则让玩家浏览选择
  2) 「一键汉化」：先提醒备份 data.unity3d -> data.unity3d.bak.v5，再跑版本自适应手术
  3) 实时进度（跑在后台线程，queue 回主线程刷新）
  4) 「一键还原」：从 .bak.v5 还原原版
  5) 内置自检汇报：写入条数 / 缺译保留原文 / 警告 / 字体 / 残留

入口：源码 python -m fs_cn.gui；EXE 由 tools/build_exe.spec 打包。
（仅 Windows/Tk 用；纯 stdlib，无额外依赖。）
"""
import os
import sys
import time
import threading
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from . import __version__
from .patcher import patch_bundle, STAGE_WEIGHTS, STAGE_NAMES
from .resources import load_default_resources, load_extra_terms
from .game_dir import find_game_dir, backup_bundle, restore_bundle

# Windows 控制台编码兼容：selfcheck 输出中文时，cp1252 等旧编码会抛
# UnicodeEncodeError（GitHub Actions runner / cmd 默认非 UTF-8）——兜底 replace。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass


class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.game_dir = tk.StringVar()
        self.status = tk.StringVar(value="就绪")
        self.busy = False
        self._stage_base = 0.0
        self._stage_weight = 0.0
        self._warn_count = 0

        root.title(f"辐射避难所 一键汉化 v{__version__}")
        root.geometry("680x460")
        root.minsize(600, 420)

        pad = {"padx": 10, "pady": 4}

        # 游戏目录
        frm_dir = tk.Frame(root)
        frm_dir.pack(fill="x", **pad)
        tk.Label(frm_dir, text="游戏目录:").pack(side="left")
        self.ent_dir = tk.Entry(frm_dir, textvariable=self.game_dir, width=40)
        self.ent_dir.pack(side="left", fill="x", expand=True)
        tk.Button(frm_dir, text="浏览", command=self.browse).pack(side="left", padx=(6, 0))
        tk.Button(frm_dir, text="自动定位", command=self.auto_find).pack(side="left", padx=(6, 0))

        # 引导提示
        tk.Label(root, justify="left", fg="#b03a2e", anchor="w",
                 text="请选择 Fallout Shelter 游戏安装文件夹（含 FalloutShelter_Data 子文件夹）",
                 font=("Microsoft YaHei", 9, "bold")).pack(fill="x", **pad)

        # 按钮
        frm_btn = tk.Frame(root)
        frm_btn.pack(fill="x", **pad)
        self.btn_patch = tk.Button(frm_btn, text="一键汉化", width=14,
                                   command=lambda: threading.Thread(target=self.do_patch, daemon=True).start())
        self.btn_patch.pack(side="left")
        self.btn_restore = tk.Button(frm_btn, text="一键还原", width=14,
                                     command=lambda: threading.Thread(target=self.do_restore, daemon=True).start())
        self.btn_restore.pack(side="left", padx=(10, 0))
        tk.Label(frm_btn, textvariable=self.status, fg="#555", anchor="w").pack(side="left", fill="x", expand=True, padx=(10, 0))

        # ---- 进度区 ----
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
        style.configure("Big.Horizontal.TProgressbar", thickness=22)
        style.configure("Stage.Horizontal.TProgressbar", thickness=10)

        frm_prog = tk.Frame(root, bd=1, relief="groove")
        frm_prog.pack(fill="x", **pad)

        # 当前步骤文字（主信息）
        self.stage_var = tk.StringVar(value="就绪")
        tk.Label(frm_prog, textvariable=self.stage_var, anchor="w", justify="left",
                 font=("Microsoft YaHei", 10, "bold"), fg="#1a5276").pack(fill="x", padx=8, pady=(6, 2))

        # 总进度条
        self.total_var = tk.DoubleVar(value=0.0)
        self.total_bar = ttk.Progressbar(frm_prog, variable=self.total_var, maximum=100.0,
                                         style="Big.Horizontal.TProgressbar")
        self.total_bar.pack(fill="x", padx=8, pady=(2, 1))
        self.total_lbl = tk.Label(frm_prog, text="总进度 0%", anchor="e",
                                  font=("Microsoft YaHei", 8), fg="#666")
        self.total_lbl.pack(fill="x", padx=8)

        # 阶段进度条
        self.stage_var2 = tk.DoubleVar(value=0.0)
        self.stage_bar = ttk.Progressbar(frm_prog, variable=self.stage_var2, maximum=100.0,
                                         style="Stage.Horizontal.TProgressbar")
        self.stage_bar.pack(fill="x", padx=8, pady=(4, 1))
        self.detail_var = tk.StringVar(value="")
        self.detail_lbl = tk.Label(frm_prog, textvariable=self.detail_var, anchor="w",
                                   font=("Microsoft YaHei", 8), fg="#666")
        self.detail_lbl.pack(fill="x", padx=8, pady=(0, 6))

        # ---- 详情日志（默认折叠） ----
        frm_hdr = tk.Frame(root)
        frm_hdr.pack(fill="x", padx=10)
        self.show_log = tk.BooleanVar(value=False)
        self.btn_log = tk.Button(frm_hdr, text="▸ 显示详细日志", bd=0, relief="flat",
                                 fg="#555", cursor="hand2", command=self._toggle_log,
                                 font=("Microsoft YaHei", 9))
        self.btn_log.pack(side="left")
        self.warn_var = tk.StringVar(value="")
        tk.Label(frm_hdr, textvariable=self.warn_var, fg="#b9770e", anchor="e",
                 font=("Microsoft YaHei", 9)).pack(side="right")

        self.log_frame = tk.Frame(root)
        self.txt = scrolledtext.ScrolledText(self.log_frame, height=12, state="disabled",
                                             font=("Consolas", 9))
        self.txt.pack(fill="both", expand=True)

        self.hint = tk.Label(
            root, justify="left", fg="#666", anchor="w",
            text="提示：汉化会先备份 data.unity3d → data.unity3d.bak.v5；\n"
                 "若游戏更新导致汉化失效，可点「一键还原」恢复原版后重跑。",
            font=("Microsoft YaHei", 9))
        self.hint.pack(fill="x", side="bottom", **pad)

        self.log(f"辐射避难所 一键汉化工具 v{__version__}\n")
        self.auto_find()

        self.root.after(80, self._drain)
        # 拦截窗口关闭：汉化进行中先确认，然后强制结束进程
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------- UI 辅助 ----------------
    def _on_close(self):
        """窗口 X 关闭：汉化中先确认；随后 destroy + 强制退出进程。

        为什么强制退出：tkinter + PyInstaller windowed 下 mainloop 返回后
        Tcl/Tk 资源与后台线程可能让解释器挂起不退出（任务管理器残留、
        2GB 内存不释放）。os._exit 绕过清理直接结束进程，内存全部归还 OS。
        """
        if self.busy and not messagebox.askyesno(
                "汉化进行中", "汉化仍在进行，确定现在退出？\n"
                "（中断的汉化可能不完整，原版备份 data.unity3d.bak.v5 可一键还原）",
                parent=self.root):
            return
        try:
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def log(self, msg):
        self.txt.configure(state="normal")
        self.txt.insert("end", msg + "\n")
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def _toggle_log(self):
        if self.show_log.get():
            self.log_frame.pack_forget()
            self.btn_log.configure(text="▸ 显示详细日志")
            self.show_log.set(False)
        else:
            self.log_frame.pack(fill="both", expand=True, padx=10, pady=(0, 4))
            self.btn_log.configure(text="▾ 隐藏详细日志")
            self.show_log.set(True)
            self.txt.see("end")

    def _reset_progress(self):
        """开始新一轮任务前清空进度显示。"""
        self.total_var.set(0.0)
        self.stage_var2.set(0.0)
        self.total_lbl.configure(text="总进度 0%")
        self.stage_var.set("准备中…")
        self.detail_var.set("")
        self.warn_var.set("")
        self._warn_count = 0

    def _on_progress(self, kind, **kw):
        """结构化进度事件 → UI（在 _drain 主线程里调用）。"""
        if kind == "stage":
            self.stage_var.set(kw.get("label", ""))
            self.stage_var2.set(0.0)
            self.detail_var.set(kw.get("msg", ""))
            self._stage_base = float(kw.get("base", 0.0))
            self._stage_weight = float(kw.get("weight", 0.0))
            pct = self._stage_base * 100.0
            self.total_var.set(pct)
            self.total_lbl.configure(text=f"总进度 {pct:.0f}%")
        elif kind == "step":
            frac = float(kw.get("frac", 0.0))
            self.stage_var2.set(frac * 100.0)
            self.detail_var.set(kw.get("msg", ""))
            base = getattr(self, "_stage_base", 0.0)
            weight = getattr(self, "_stage_weight", 0.0)
            pct = (base + weight * frac) * 100.0
            self.total_var.set(pct)
            self.total_lbl.configure(text=f"总进度 {pct:.0f}%")
        elif kind == "text":
            msg = kw.get("msg", "")
            if kw.get("detail"):
                # 过程明细：只进折叠日志区，不在主界面打扰用户
                self.log(msg)
                return
            self.log(msg)
            # 异常/注意 单独计数，折叠展示，不淹没主日志
            if "警告" in msg or "注意" in msg or "失败" in msg:
                self._warn_count = getattr(self, "_warn_count", 0) + 1
                self.warn_var.set(f"⚠ 有 {self._warn_count} 条提示（详见日志）")

    def _set_busy(self, busy):
        self.busy = busy
        self.btn_patch.configure(state="disabled" if busy else "normal")
        self.btn_restore.configure(state="disabled" if busy else "normal")

    def _drain(self):
        try:
            while True:
                item = self.q.get_nowait()
                if isinstance(item, tuple) and item and item[0] == "__prog__":
                    _, kind, kw = item
                    self._on_progress(kind, **kw)
                else:
                    self.log(str(item))
        except queue.Empty:
            pass
        self.root.after(80, self._drain)

    def _prog_cb(self, kind, **kw):
        """传给 patch_bundle 的结构化回调（在工作线程里被调用 → 入队）。"""
        self.q.put(("__prog__", kind, kw))

    def _err(self, msg):
        self.q.put(f"\n[错误] {msg}")

    def browse(self):
        d = filedialog.askdirectory(
            title="请选择 Fallout Shelter 游戏安装文件夹（含 FalloutShelter_Data 子文件夹）")
        if d:
            self.game_dir.set(d)

    def auto_find(self):
        g = find_game_dir(None)
        if g:
            self.game_dir.set(g)
            self.log(f"自动定位到游戏目录：{g}")
        else:
            self.log("未自动定位到游戏目录。\n请点「浏览」，选择 Fallout Shelter 游戏安装文件夹"
                     "（含 FalloutShelter_Data 子文件夹）。")

    # ---------------- 操作 ----------------
    def do_patch(self):
        if self.busy: return
        g = self.game_dir.get().strip()
        if not g or not find_game_dir(g):
            self._err("游戏目录无效（未找到 FalloutShelter_Data\\data.unity3d）。\n"
                      "请点「浏览」，选择 Fallout Shelter 游戏安装文件夹（含 FalloutShelter_Data 子文件夹）。")
            return
        self._set_busy(True)
        self._reset_progress()
        self.q.put("\n===== 开始汉化 =====")
        self.q.put(f"游戏目录：{g}")

        # 1) 备份提醒 + 备份
        ok = messagebox.askyesno(
            "备份 data.unity3d",
            "汉化前将备份原版 data.unity3d → data.unity3d.bak.v5。\n"
            "若后续想还原原版（如游戏更新），点「一键还原」即可。\n\n继续汉化？",
            parent=self.root)
        if not ok:
            self._set_busy(False)
            self.stage_var.set("已取消")
            self.log("已取消。")
            return
        try:
            bak, created = backup_bundle(g, progress=lambda m: self.q.put(str(m)))
        except Exception as e:
            self._set_busy(False)
            self.stage_var.set("备份失败")
            self._err(str(e)); self.log("汉化中止：备份失败。"); return

        # 2) 手术
        try:
            cn, font = load_default_resources()
            extra = load_extra_terms()
            bundle = os.path.join(g, "FalloutShelter_Data", "data.unity3d")
            try:
                result = patch_bundle(
                    src=bundle, out=bundle,      # 原地改写（已备份到 .bak.v5）
                    translations=cn, font_bytes=font,
                    allow_unmatched=False, validate=True, packer="lz4",
                    progress=self._prog_cb, extra_terms=extra,
                )
            except ValueError as e:
                # 游戏版本比译文表旧（表里有新版才有的词条）→ 跳过这些词条继续
                if "翻译表含" not in str(e):
                    raise
                self.log("检测到游戏版本较旧：跳过译文表中本包不存在的词条后继续 …")
                result = patch_bundle(
                    src=bundle, out=bundle,
                    translations=cn, font_bytes=font,
                    allow_unmatched=True, validate=True, packer="lz4",
                    progress=self._prog_cb, extra_terms=extra,
                )
        except ValueError as e:
            self._set_busy(False)
            self.stage_var.set("汉化中止")
            self.detail_var.set("")
            self._err(str(e))
            self.log("\n汉化中止：结构校验失败或表有包无（游戏可能已大改）。\n"
                     f"原版仍备份在 data.unity3d.bak.v5，可点「一键还原」。")
            return
        except Exception as e:
            self._set_busy(False)
            self.stage_var.set("汉化失败")
            self.detail_var.set("")
            self._err(str(e)); self.log("\n汉化失败（详细信息见上）。原版已备份，可「一键还原」。"); return

        self._set_busy(False)
        # 完成态：进度条拉满 + 主标题改为成功提示
        self.total_var.set(100.0)
        self.stage_var2.set(100.0)
        self.total_lbl.configure(text="总进度 100%")
        self.stage_var.set("✓ 汉化完成，可从 Steam 启动游戏")
        self.detail_var.set(f"写入 {result['patched_terms']} 条 · 新增 "
                            f"{result.get('added', 0)} 条 · 缺译保留原文 "
                            f"{result['fallback']} 条 · 字体 {result['fonts']}")
        self.q.put("\n===== 汉化完成 =====")
        self.q.put(f"写入 {result['patched_terms']} 条 | 缺译保留原文 {result['fallback']} 条"
                   f" | 字体 {result['fonts']} | 静态标签 {result['static_labels']}"
                   + (f" | 机器人名 {result['robot_names']}" if result.get('robot_names') else ""))
        if result.get("warnings"):
            self.q.put(f"自适应警告 {result['warnings']} 条（换行/按键标记，不影响使用）")
        self.q.put("现在可从 Steam 启动游戏。启动失败/想还原 → 点「一键还原」。")
        # 释放汉化期间的占用（UnityPy 对象树等），减少关闭前的驻留内存
        try:
            import gc
            del cn, font
            gc.collect()
        except Exception:
            pass

    def do_restore(self):
        if self.busy: return
        g = self.game_dir.get().strip()
        if not g or not find_game_dir(g):
            self._err("游戏目录无效。"); return
        if not messagebox.askyesno("一键还原", f"确认从\n{g}\\FalloutShelter_Data\\data.unity3d.bak.v5\n还原原版？", parent=self.root):
            return
        self._set_busy(True)
        self._reset_progress()
        self.stage_var.set("正在还原原版…")
        self.q.put("\n===== 还原原版 =====")
        try:
            p, ok = restore_bundle(g, progress=lambda m: self.q.put(str(m)))
            self.q.put(f"已还原：{p}")
            self.q.put("现在可从 Steam 启动游戏（原版）。")
            self.total_var.set(100.0); self.stage_var2.set(100.0)
            self.total_lbl.configure(text="总进度 100%")
            self.stage_var.set("✓ 已还原为原版")
            self.detail_var.set(p)
        except Exception as e:
            self.stage_var.set("还原失败")
            self._err(str(e))
        finally:
            self._set_busy(False)


def main():
    import argparse
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--selfcheck", nargs="?", const="", metavar="BUNDLE_DIR",
                    help="无头自检：加载内嵌资源+UnityPy；若给 BUNDLE_DIR 则对其内 data.unity3d 做一次性汉化（原地）")
    a, rest = ap.parse_known_args()
    if a.selfcheck is not None:
        selfcheck(a.selfcheck)
        os._exit(0)          # selfcheck 后强制退出（防 windowed 残留）
    root = tk.Tk()
    App(root)
    root.mainloop()
    os._exit(0)              # 任一出口都强制结束进程，内存归还 OS


def selfcheck(bundle_dir):
    """自检模式（EXE 无头验证用）：验证内嵌资源 + UnityPy + 可选真patch。"""
    import hashlib
    print("== FalloutShelterCN.exe 自检 ==")
    print(f"版本: {__version__}")
    print(f"frozen={getattr(sys, 'frozen', False)} meipass={getattr(sys, '_MEIPASS', 'N/A')}")
    # 1) 资源
    cn, font = load_default_resources()
    extra = load_extra_terms()
    print(f"资源: translations={len(cn)} extra_terms={len(extra)} font={len(font)}B  "
          f"font_md5={hashlib.md5(font).hexdigest()[:12]}")
    # 2) UnityPy (含 Boost)
    import UnityPy
    import UnityPy.UnityPyBoost as boost
    print(f"UnityPy={getattr(UnityPy, '__file__', '?')}  Boost={getattr(boost, '__file__', '?')}")
    # 3) 可选真 patch
    if bundle_dir:
        b = os.path.join(bundle_dir, "FalloutShelter_Data", "data.unity3d")
        if not os.path.isfile(b):
            print(f"[错误] 未找到 {b}"); sys.exit(2)
        print(f"对 {b} 做一次汉化（原地）…")
        kw = dict(src=b, out=b, translations=cn, font_bytes=font,
                  validate=True, packer="lz4",
                  progress=lambda m: print("  ", m, flush=True),
                  extra_terms=load_extra_terms())
        try:
            r = patch_bundle(allow_unmatched=False, **kw)
        except ValueError as e:
            if "翻译表含" not in str(e):
                raise
            print("检测到游戏版本较旧：跳过本包不存在的词条后继续 …")
            r = patch_bundle(allow_unmatched=True, **kw)
        print("RESULT:", r)
    print("自检通过 ✓")


if __name__ == "__main__":
    main()