#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
绩效得分重算器 —— 按《李家村月度任务进度.xlsx》个人表的公式原样精算。

背景：底表带 <calcPr fullCalcOnLoad="1"/>，不含公式缓存值；而管线里的
      update_xs / update_sales_analysis 等脚本用 openpyxl 回写底表后，
      公式缓存会被彻底清空 → openpyxl 的 data_only 读 L18(=SUM(L4:L17)) 恒为 None，
      看板「绩效」因此长期空缺。

本模块不改底表，只按底表公式逐项还原：

  个人表（邵乐乐/杨丽华/李泽…）行 4~11 —— 8 个考核项，每项 L = 得分：
      L = MIN((K/C)*M, M)              （r9/r10/r11 为 IF(C=0, 5, MIN(...))）
      K = 该项「完成量」，C = 月度任务!对应列（任务量），M = 权重
      r4 毛利     K=SUMIFS(XS!N, 业务员)                      C=月度任务!D  M=35
      r5 手机     K=SUMIFS(XS!I, 业务员, 分类="01手机")          C=月度任务!E  M=15
      r6 增值     K=SUMIFS(XS!N,分类含增值/运营商业) + 太力*0.14 + 乐机收U
                                                             C=月度任务!F  M=20
      r7 智慧办公  K=SUMIFS(分类="05电脑")+SUMIFS(分类="06平板电脑")
                                                             C=月度任务!H+I M=读底表(现为8)
      r8 音频穿戴  K=SUMIFS(分类="08穿戴")+SUMIFS(分类="07音频")  C=月度任务!J+K M=读底表(现为8)
      r9 HD      K=SUMIFS(SKU编码="12*")                       C=月度任务!L  M=读底表(现为4)
      r10 合约    K=SUMIFS(sku分类="合约入网")                   C=月度任务!G  M=读底表(现为5)
      r11 课程    —— 底表 M11/L11 为空，不考核 → 脚本不计分（旧版写死 M=5 白送分，已修）
  ⚠️ 2026-12-01：权重 M 一律读各人底表个人表真实值，不再写死；IF(C=0,X) 默认值也按各人
     公式解析（邵/杨 HD=4、合约=5；李泽 HD=5、合约=4），不再统一给 5。
  行 12~17 为人工项（投诉/执行力/学习/晨读/全科生加减分），直接取个人表 L 列常量。
  L18 = SUM(L4:L17) → 即绩效得分。

  店长（张博晨）取「店长」表 J4:J22 常量之和（= 店长!J24）。

用法：
    from perf_score import compute_perf
    res = compute_perf("/path/李家村9月任务进度.xlsx")   # -> {姓名: 分数 or None}
"""
import openpyxl
import re

# ⚠️ 权重不再写死（2026-12-01 修）：旧版 W=[35,15,20,5,5,5,5,5] 是老口径，
#    与底表真实权重（智慧办公8/音频穿戴8/HD4，课程项根本不计分）不符，导致看板虚高。
#    现在逐人直接读个人表 M4:M11 的真实权重；M 为空的项（如课程行11）跳过、不白送分。
# 月度任务表：C..M 列 → 列号
TC = {"收入": 3, "毛利": 4, "手机": 5, "增值": 6, "合约": 7,
      "智慧办公a": 8, "智慧办公b": 9, "音频穿戴a": 10, "音频穿戴b": 11,
      "HD": 12, "课程": 13}
MANAGER_SHEET = "店长"

# 个人表行 4~11 对应考核项顺序（与 K/C 列表下标一一对应）
#   4 毛利 / 5 手机 / 6 增值 / 7 智慧办公 / 8 音频穿戴 / 9 HD / 10 合约 / 11 课程
ITEM_ROWS = list(range(4, 12))


def _if_default(formula):
    """从 L 列公式解析 IF(C=0,X,...) 的默认值 X；无 IF 返回 None（C=0 时计 0）。"""
    if not isinstance(formula, str):
        return None
    m = re.search(r"IF\(\s*C\d+\s*=\s*0\s*,\s*([\d.]+)", formula)
    return float(m.group(1)) if m else None


def _cell_ref_value(wbv, wbf, formula, _depth=0):
    """解析个人表 K/C 单元格公式的数值，忠实复刻底表 L18。

    支持 =李家村销售!C4 / =月度任务!D4 / =月度任务!H4+月度任务!I4 等。
    🔴 2026-12-02 修：定时任务写底表会把公式缓存清成 None（如 B15=月度任务!G5
    缓存空 → 曾当 0 算，杨/李各少 5 分）。现在缓存为空时，用公式视图 wbf 顺着
    引用链递归解析到底层静态值；遇到 XS 的 SUMIFS（完成量，底表缓存空）才返回
    None 让上层走 XS 明细聚合兜底。这样缓存有无都算出同一个底表真值，不再跳分。"""
    if _depth > 8:                       # 防循环引用
        return None
    if formula is None:
        return None
    if isinstance(formula, (int, float)) and not isinstance(formula, bool):
        return float(formula)
    # openpyxl ArrayFormula 对象 → 取其 text
    if hasattr(formula, "text"):
        formula = formula.text
    if not isinstance(formula, str):
        return None
    s = formula.strip()
    if not s.startswith("="):
        return _num(s)
    expr = s[1:].strip()
    # XS 完成量 SUMIFS：底表缓存空时无法静态求值，交回上层用 XS 明细聚合兜底
    if "SUMIFS" in expr.upper() or "SUMIF(" in expr.upper():
        return None
    total = 0.0
    got = False
    for part in expr.split("+"):
        part = part.strip().strip("'")
        if not part:
            continue
        if "!" in part:
            sheet, addr = part.rsplit("!", 1)
            sheet = sheet.strip("'")
            if sheet not in wbv.sheetnames:
                return None
            # ① 先读数值视图缓存
            v = _num(wbv[sheet][addr].value)
            # ② 缓存为空 → 用公式视图递归解析该格的公式
            if v is None and sheet in wbf.sheetnames:
                sub = wbf[sheet][addr].value
                if hasattr(sub, "text"):
                    sub = sub.text
                if isinstance(sub, str) and sub.startswith("="):
                    v = _cell_ref_value(wbv, wbf, sub, _depth + 1)
            if v is None:
                return None
            total += v
            got = True
        else:
            v = _num(part)
            if v is not None:
                total += v
                got = True
    return total if got else None


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if s == "" or s.startswith("#"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _task_sheet(wb):
    for s in wb.sheetnames:
        if s.endswith("月任务") or s.endswith("度任务"):
            return wb[s]
    raise KeyError("底表缺少「X月任务 / 月度任务」sheet")


def compute_perf(xlsx):
    """返回 {姓名: 绩效分}；算不出的给 None。绝不修改 xlsx。"""
    wb = openpyxl.load_workbook(xlsx, data_only=True)      # 数值视图
    wbf = openpyxl.load_workbook(xlsx, data_only=False)    # 公式视图（读 M 权重 / L 公式）

    # ---------- 1. 人员 & 任务量 ----------
    tk = _task_sheet(wb)
    people = []                                  # [(姓名, 月度任务行号)]
    for r in range(4, 8):
        nm = tk.cell(r, 2).value
        if nm and str(nm).strip() and str(nm).strip() != "合计":
            people.append((str(nm).strip(), r))
    if not people:
        return {}

    def task(r, key):
        return _num(tk.cell(r, TC[key]).value)

    # ---------- 2. XS 明细单遍聚合 ----------
    names = {n for n, _ in people}
    agg = {n: dict(maoli=0.0, phone=0.0, pc=0.0, pad=0.0, wear=0.0, audio=0.0,
                   hd=0.0, hetong=0.0, kecheng=0.0, zz=0.0) for n in names}
    if "XS" in wb.sheetnames:
        xs = wb["XS"]
        for row in range(2, xs.max_row + 1):
            who = str(xs.cell(row, 16).value or "").strip()   # P 业务员
            if who not in agg:
                continue
            qty = _num(xs.cell(row, 9).value) or 0.0          # I 数量
            gm = _num(xs.cell(row, 14).value) or 0.0          # N 毛利
            cat = str(xs.cell(row, 4).value or "")            # D 商品分类
            scat = str(xs.cell(row, 5).value or "")           # E 商品sku分类
            sku = str(xs.cell(row, 6).value or "")            # F 商品SKU编码
            gname = str(xs.cell(row, 7).value or "")          # G 商品名称
            a = agg[who]
            a["maoli"] += gm
            if cat == "01手机":        a["phone"] += qty
            elif cat == "05电脑":      a["pc"] += qty
            elif cat == "06平板电脑":  a["pad"] += qty
            elif cat == "08穿戴":      a["wear"] += qty
            elif cat == "07音频":      a["audio"] += qty
            if sku.startswith("12"):                          a["hd"] += qty
            if scat == "合约入网":     a["hetong"] += qty
            if ("大师课" in gname) and gm > 0:                 a["kecheng"] += qty
            if ("增值" in cat) or ("运营商业" in cat):         a["zz"] += gm

    # ---------- 3. 太力回收增值 + 乐机收（U 列） ----------
    taili = {n: 0.0 for n in names}
    if "太力回收" in wb.sheetnames:
        tl = wb["太力回收"]
        for row in range(2, tl.max_row + 1):
            who = str(tl.cell(row, 22).value or "").strip()   # V 销售员
            if who in taili:
                taili[who] += _num(tl.cell(row, 29).value) or 0.0   # AC 回收价

    leji = {}
    if "李家村销售" in wb.sheetnames:
        ljs = wb["李家村销售"]
        for n, r in people:
            leji[n] = _num(ljs.cell(r + 10, 21).value) or 0.0      # U 列（乐机收金额）

    # ---------- 4. 逐人计分（权重/公式按底表个人表真实值读）----------
    # K/C 列表下标 → 个人表行：0→4 毛利, 1→5 手机, 2→6 增值, 3→7 智慧办公,
    #                          4→8 音频穿戴, 5→9 HD, 6→10 合约, 7→11 课程
    out = {}
    for n, r in people:
        a = agg[n]
        # 兜底：从 XS 明细自己汇总（当底表 K/C 缓存为空时用）
        K_fallback = [a["maoli"], a["phone"],
                      a["zz"] + taili[n] * 0.14 + leji[n],
                      a["pc"] + a["pad"], a["wear"] + a["audio"],
                      a["hd"], a["hetong"], a["kecheng"]]
        C_fallback = [task(r, "毛利"), task(r, "手机"), task(r, "增值"),
                      (task(r, "智慧办公a") or 0) + (task(r, "智慧办公b") or 0),
                      (task(r, "音频穿戴a") or 0) + (task(r, "音频穿戴b") or 0),
                      task(r, "HD"), task(r, "合约"), task(r, "课程")]
        wsf = wbf[n] if n in wbf.sheetnames else None
        total = 0.0
        for i, rr in enumerate(ITEM_ROWS):
            if wsf is None:
                break
            m = _num(wsf.cell(rr, 13).value)          # M 列真实权重
            if m is None:                             # 权重空（如课程行11）→ 不计分
                continue
            # K/C 优先读个人表公式实际引用的单元格值（缓存空则递归解析公式，忠实复刻底表 L18）
            k = _cell_ref_value(wb, wbf, wsf.cell(rr, 11).value)
            c = _cell_ref_value(wb, wbf, wsf.cell(rr, 3).value)
            if k is None:
                k = K_fallback[i]
            if c is None:
                c = C_fallback[i]
            if not c:                                 # 任务为 0 → 用该项 IF(C=0,X) 默认值
                dflt = _if_default(wsf.cell(rr, 12).value)
                total += dflt if dflt is not None else 0.0
            else:
                total += min(k / c * m, m)
        # 手工行 L12:L17（投诉/执行力/学习/晨读/全科生…）
        if n in wb.sheetnames:
            ws = wb[n]
            for rr in range(12, 18):
                v = _num(ws.cell(rr, 12).value)
                if v:
                    total += v
        out[n] = round(total, 6)

    # ---------- 5. 张博晨 → 店长表 J4:J22 ----------
    if MANAGER_SHEET in wb.sheetnames:
        zd = wb[MANAGER_SHEET]
        s = 0.0
        for rr in range(4, 23):
            s += _num(zd.cell(rr, 10).value) or 0.0
        out["张博晨"] = round(s, 6)

    return out


if __name__ == "__main__":
    import sys, json
    p = sys.argv[1] if len(sys.argv) > 1 else \
        "/Users/mac/Desktop/李家村销售/李家村9月任务进度.xlsx"
    res = compute_perf(p)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    vals = [v for v in res.values() if v is not None]
    print("门店均值:", round(sum(vals) / len(vals), 6) if vals else None)
