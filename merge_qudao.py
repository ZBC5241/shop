#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
merge_qudao.py —— 把《李家村X月任务进度.xlsx》的「渠道挂账」sheet 抽取后并入 data.json。

为什么需要它：
  run_pipeline 主复算走 calc_data.py（从明细实时复算，数字最准），但 calc_data 不含渠道挂账；
  渠道挂账只有 build_data.py 的 read_qudao 抽。本脚本只补 qudao 字段，不动 calc_data 的其他指标，
  避免“为了接渠道而退回公式缓存口径”的旧问题。

用法：
  python merge_qudao.py [data.json] [xlsx路径]
"""
import sys, os, json
import openpyxl
import build_data as bd

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE, "data.json")
def _default_task_xlsx():
    try:
        from ljc_paths import find_task_xlsx
        return find_task_xlsx() or "/Users/mac/Desktop/李家村销售/李家村10月任务进度.xlsx"
    except ImportError:
        return "/Users/mac/Desktop/李家村销售/李家村10月任务进度.xlsx"

XLSX = sys.argv[2] if len(sys.argv) > 2 else _default_task_xlsx()

AUG_CACHE = os.path.join(BASE, "sa_aug_cache.json")   # 8 月李家村切片（纯HTTP 抓取后本地筛得）


def _num(v):
    try:
        f = float(v)
        return f if f == f else 0.0
    except Exception:
        return 0.0


# 业务类型黑名单：与《李家村销售分析_销售净额_不含垫付预订》口径一致，
# 渠道/业绩统计均剔除「垫付」「预订」（产品订金、非MSC垫付等不计入销售净额）。
EXCLUDE_BTYPE = {"垫付", "预订"}


def read_channels():
    """按【华为获客渠道名称】聚合 8 月李家村销售分析的渠道明细。

    口径：剔除业务类型 ∈ {垫付, 预订} 的记录（与用户 Excel「不含垫付预订」表一致）。

    来源优先级：
      1) sa_aug_cache.json（纯HTTP 抓取的 8 月切片，最干净、最可靠）
      2) xlsx「销售分析」sheet（列 P=渠道名, J=业务类型, AM=销售净额, AI=销售数量）
    返回按销额净额降序的列表：[{name, amount, qty, bills, share}]
    """
    outset = []
    # —— 来源 1：sa_aug_cache.json ——
    if os.path.exists(AUG_CACHE):
        try:
            recs = json.load(open(AUG_CACHE, encoding="utf-8")).get("records", [])
            agg = {}
            for r in recs:
                bt = str(r.get("iBusinesstypeid_name") or "").strip()
                if bt in EXCLUDE_BTYPE:
                    continue
                c = r.get("retailVouchHeaderDefineCharacter__HWHKQD_name") or ""
                c = str(c).strip()
                if not c:
                    continue
                d = agg.setdefault(c, {"amount": 0.0, "qty": 0.0, "bills": 0})
                d["amount"] += _num(r.get("fNetMoney"))
                d["qty"]    += _num(r.get("fQuantity"))
                d["bills"]  += 1
            outset = agg
        except Exception as e:
            print("  [渠道明细] sa_aug_cache 读取失败，转 xlsx: %s" % e)

    # —— 来源 2：xlsx「销售分析」sheet 兜底 ——
    if not outset:
        try:
            wb = openpyxl.load_workbook(XLSX, data_only=True)
            if "销售分析" in wb.sheetnames:
                ws = wb["销售分析"]
                agg = {}
                for r in range(3, ws.max_row + 1):
                    bt = str(ws.cell(r, 10).value or "").strip()   # J 列 = 业务类型名称
                    if bt in EXCLUDE_BTYPE:
                        continue
                    c = ws.cell(r, 16).value      # P 列 = 华为获客渠道名称
                    if c is None:
                        continue
                    c = str(c).strip()
                    if not c:
                        continue
                    d = agg.setdefault(c, {"amount": 0.0, "qty": 0.0, "bills": 0})
                    d["amount"] += _num(ws.cell(r, 39).value)   # AM = 销售净额
                    d["qty"]    += _num(ws.cell(r, 35).value)   # AI = 销售数量
                    d["bills"]  += 1
                outset = agg
        except Exception as e:
            print("  [渠道明细] xlsx 读取失败: %s" % e)

    if not outset:
        return []

    total = sum(d["amount"] for d in outset.values())
    rows = []
    for name, d in outset.items():
        rows.append({
            "name": name,
            "amount": round(d["amount"], 2),
            "qty": round(d["qty"], 2),
            "bills": d["bills"],
            "share": (d["amount"] / total) if total else 0.0,
        })

    # —— 渠道展示白名单：仅展示用户指定的获客渠道（其余不列入明细）——
    # 白名单内但本期无数据的渠道补 0 行展示；占比基于白名单合计。
    CHANNEL_WHITELIST = ["三大地图", "小红书", "大众点评", "异业", "社区", "企业上门购"]
    by_name = {r["name"]: r for r in rows}
    out_rows = []
    for name in CHANNEL_WHITELIST:
        if name in by_name:
            out_rows.append(by_name[name])
        else:
            out_rows.append({"name": name, "amount": 0.0, "qty": 0.0, "bills": 0, "share": 0.0})
    wl_total = sum(r["amount"] for r in out_rows)
    for r in out_rows:
        r["share"] = (r["amount"] / wl_total) if wl_total else 0.0
    return out_rows


def read_emp_channel():
    """按【员工 × 华为获客渠道】聚合 8 月李家村销售分析（员工渠道挂账完成额）。

    口径：与「渠道挂账」完成列公式一致（SUMIFS 从销售分析表提取白名单渠道净额，
          垫付/预订也算——晨哥 2026-08-19 拍板），保证逐人渠道明细合计 == 渠道挂账完成额；
          仅白名单获客渠道；按单据日期过滤 8 月切片；员工名单按底表
          「月任务」B4:B7+张博晨 过滤（2026-09-05 动态化改造，离职人员不再入榜）。
    来源优先级：
      1) sa_aug_cache.json（纯HTTP 抓取的 8 月全量切片，最新最全）
      2) xlsx「销售分析」sheet（用户导出，兑底）
    返回：( { 员工名: [ {channel, amount, bills}, ... 按白名单顺序 ] },
           { 员工名: { 渠道: [ {date, code, product, sku, qty, amount, member, phone}, ... ] } }, sa_lookup )
    """
    emp = {}
    items = {}
    sa_lookup = {}

    # 现役名单：从底表「月任务」B4:B7 动态读取（空名跳过）+ 张博晨（不背任务）。
    # sa_lookup 保持全量不过滤（品类明细补单号/会员/电话需要离职人员的历史流水）。
    active = set()
    try:
        _wbf = openpyxl.load_workbook(XLSX, data_only=False)
        _tk = _wbf[[s for s in _wbf.sheetnames if s.endswith("月任务") or s.endswith("度任务")][0]]
        _r = 4
        while True:
            _nm = _tk.cell(_r, 2).value
            if not (_nm and str(_nm).strip()):
                break
            _nm = str(_nm).strip()
            if _nm == "合计":
                break
            active.add(_nm)
            _r += 1
        _wbf.close()
    except Exception as e:
        print("  [员工×渠道] 底表现役名单读取失败，退回不过滤: %s" % e)
    active.add("张博晨")

    # —— 来源 1：sa_aug_cache.json（用友云 8 月切片，最全）——
    if os.path.exists(AUG_CACHE):
        try:
            recs = json.load(open(AUG_CACHE, encoding="utf-8")).get("records", [])
            n_emp = 0
            # ⚠️ 不去重（与 build_qudao_from_cache 同理）：AUG_CACHE 两写入者产出已干净，
            #   去重会误杀真两件（XT2 21999 同款同价两台）
            for r in recs:
                p = str(r.get("iEmployeeid_name") or "").strip()
                c = str(r.get("retailVouchHeaderDefineCharacter__HWHKQD_name") or "").strip()
                if not p or not c:
                    continue
                amt = _num(r.get("fNetMoney"))
                bd = str(r.get("dDate") or r.get("vouchdate") or "")[:10]
                if p in active:
                    d = emp.setdefault(p, {}).setdefault(c, {"amount": 0.0, "bills": 0})
                    d["amount"] += amt
                    d["bills"]  += 1
                    items.setdefault(p, {}).setdefault(c, []).append({
                        "date": bd,
                        "code": str(r.get("code") or r.get("id") or "").strip(),
                        "product": str(r.get("product_cName") or r.get("oid_userDefine_2394043221715451912") or "").strip(),
                        "sku": str(r.get("productsku_cCode") or r.get("product_cCode") or "").strip(),
                        "qty": _num(r.get("fQuantity")),
                        "amount": amt,
                        "member": str(r.get("iMemberid_name") or "").strip(),
                        "phone": str(r.get("iMemberid_cphone") or "").strip(),
                    })
                # 全量索引（含非白名单渠道与离职人员）：供品类明细补 单号/会员/电话
                # ⚠️ key 只用 (员工,日期,净额)：切片的 productsku_cCode 是「商品名称」，
                #    而 details 的 sku 是「SKU编码」，两者交集为 0，加 sku 会导致 0 命中。
                sa_lookup.setdefault((p, bd, amt), []).append({
                    "code": str(r.get("code") or r.get("id") or "").strip(),
                    "member": str(r.get("iMemberid_name") or "").strip(),
                    "phone": str(r.get("iMemberid_cphone") or "").strip(),
                })
                n_emp += 1
            if emp:
                print("  [员工×渠道] 用友云切片聚合完成（%d 行，员工 %d 人）" % (n_emp, len(emp)))
            else:
                print("  [员工×渠道] sa_aug_cache 为空，转 xlsx 兜底")
        except Exception as e:
            print("  [员工×渠道] sa_aug_cache 读取失败，转 xlsx: %s" % e)

    # —— 来源 2：xlsx「销售分析」sheet 兜底（仅当切片无数据）——
    if not emp and os.path.exists(XLSX):
        try:
            wb = openpyxl.load_workbook(XLSX, data_only=True)
            if "销售分析" not in wb.sheetnames:
                print("  [员工×渠道] 未找到「销售分析」sheet")
                return emp, items
            ws = wb["销售分析"]
            # 表头在第 2 行，动态定位关键列
            hdr = {}
            for c in range(1, ws.max_column + 1):
                v = ws.cell(2, c).value
                if v:
                    hdr[str(v).strip()] = c
            COL_P   = hdr.get("华为获客渠道名称")   # 渠道
            COL_G   = hdr.get("营业员名称")         # 员工
            COL_N   = hdr.get("销售净额")           # 净额
            COL_BD  = hdr.get("业务日期")           # 过滤 8 月
            COL_C   = hdr.get("单据编号")           # 单号
            COL_PRO = hdr.get("商品名称")           # 商品名称
            COL_SKU = hdr.get("商品sku名称")        # SKU
            COL_QTY = hdr.get("销售数量")           # 数量
            COL_MEM = hdr.get("会员姓名")           # 会员姓名
            COL_PH  = hdr.get("会员手机号")          # 会员手机号
            if not (COL_G and COL_P and COL_N):
                print("  [员工×渠道] 销售分析缺少关键列（员工/渠道/净额）")
                return emp, items
            import datetime as _dt
            for r in range(3, ws.max_row + 1):
                bd = ws.cell(r, COL_BD).value if COL_BD else None
                if isinstance(bd, (_dt.datetime, _dt.date)):
                    if not (bd.year == 2026 and bd.month == 8):
                        continue
                p = str(ws.cell(r, COL_G).value or "").strip()
                c = str(ws.cell(r, COL_P).value or "").strip()
                if not p or not c:
                    continue
                if p in active:
                    d = emp.setdefault(p, {}).setdefault(c, {"amount": 0.0, "bills": 0})
                    d["amount"] += _num(ws.cell(r, COL_N).value)
                    d["bills"]  += 1
                    # 单品明细（供下钻到订单/商品级）
                    items.setdefault(p, {}).setdefault(c, []).append({
                        "date": str(bd)[:10] if bd else "",
                        "code": str(ws.cell(r, COL_C).value or "").strip() if COL_C else "",
                        "product": str(ws.cell(r, COL_PRO).value or "").strip() if COL_PRO else "",
                        "sku": str(ws.cell(r, COL_SKU).value or "").strip() if COL_SKU else "",
                        "qty": _num(ws.cell(r, COL_QTY).value) if COL_QTY else 0,
                        "amount": _num(ws.cell(r, COL_N).value),
                        "member": str(ws.cell(r, COL_MEM).value or "").strip() if COL_MEM else "",
                        "phone": str(ws.cell(r, COL_PH).value or "").strip() if COL_PH else "",
                    })
                # 全量索引（含非白名单渠道与离职人员）：供品类明细补 单号/会员/电话
                # ⚠️ 与切片路径统一：key = (员工,日期,净额)，不加 sku（口径不一致会导致 0 命中）
                sa_lookup.setdefault((p, (str(bd)[:10] if bd else ""),
                                      _num(ws.cell(r, COL_N).value)), []).append({
                    "code": str(ws.cell(r, COL_C).value or "").strip() if COL_C else "",
                    "member": str(ws.cell(r, COL_MEM).value or "").strip() if COL_MEM else "",
                    "phone": str(ws.cell(r, COL_PH).value or "").strip() if COL_PH else "",
                })
        except Exception as e:
            print("  [员工×渠道] 销售分析读取失败: %s" % e)
            return emp, items, sa_lookup
    # 渠道展示白名单：仅展示用户指定的获客渠道
    CHANNEL_WHITELIST = ["三大地图", "小红书", "大众点评", "异业", "社区", "企业上门购"]
    out = {}
    for p, chans in emp.items():
        rows = []
        for ch in CHANNEL_WHITELIST:
            d = chans.get(ch)
            rows.append({
                "channel": ch,
                "amount": round(d["amount"], 2) if d else 0.0,
                "bills": d["bills"] if d else 0,
            })
        out[p] = rows
    # 仅保留白名单渠道的单品明细（去掉空渠道）
    items_out = {}
    for p, chans in items.items():
        items_out[p] = {ch: rows for ch, rows in chans.items() if ch in CHANNEL_WHITELIST}
    return out, items_out, sa_lookup


QUDAO_FORMULA = ('=SUM(SUMIFS(销售分析!$AM:$AM,销售分析!$G:$G,A{row},'
                 '销售分析!$P:$P,{{"三大地图","小红书","大众点评","异业","社区","企业上门购"}}))')


def restore_qudao_formulas(xlsx):
    """恢复「渠道挂账」sheet 完成(C)列 SUMIFS 公式，不写死数值。

    用户口径（2026-08-19 晨哥拍板）：挂账完成 = 渠道挂账 sheet「完成」列公式
    （SUMIFS 从销售分析表提取白名单渠道净额）的值，与预订/垫付无关。
    完成列必须保持为活公式，Excel/WPS 打开即自动重算；看板读数走 read_qudao
    的 _agg_qudao_done 兜底（同口径 Python 复算，数值与公式一致）。
    """
    try:
            wb_f = openpyxl.load_workbook(xlsx, data_only=False)
            ws = wb_f["渠道挂账"]
            hrow = None
            for r in range(1, min(ws.max_row, 40) + 1):
                if (str(ws.cell(r, 2).value or "").strip() == "任务"
                        and str(ws.cell(r, 3).value or "").strip() == "完成"):
                    hrow = r
                    break
            if not hrow:
                print("  [渠道公式] 未找到表头行，跳过恢复")
                return False
            restored = 0
            for r in range(hrow + 1, ws.max_row + 1):
                nm = ws.cell(r, 1).value
                if not nm:
                    continue
                nm = str(nm).strip()
                if nm in ("", "合计"):
                    continue
                ws.cell(r, 3).value = QUDAO_FORMULA.format(row=r)
                restored += 1
            wb_f.save(xlsx)
            print("  [渠道公式] 已恢复 C 列 SUMIFS 公式 %d 格（完成=销售分析白名单渠道净额）" % restored)
            return True
    except Exception as e:
        print("  [渠道公式] 恢复失败: %s" % e)
        return False


def build_qudao_from_cache():
    """从 sa_aug_cache.json（每日导出销售分析表的当月流水）聚合渠道达成。

    口径与「渠道挂账」C列公式一致：白名单渠道、含垫付/预订（晨哥 2026-08-19 拍板），
    月份边界 = 数据中最大日期所在自然月（避免跨月残留）。
    返回与 bd.read_qudao 同结构的 dict，失败返回 None。
    """
    import datetime
    if not os.path.exists(AUG_CACHE):
        return None
    try:
        recs = json.load(open(AUG_CACHE, encoding="utf-8")).get("records", [])
    except Exception as e:
        print("  [渠道达成] sa_cache 读取失败: %s" % e)
        return None
    if not recs:
        return None

    dates = sorted(str(r.get("dDate") or "")[:10] for r in recs if r.get("dDate"))
    month = dates[-1][:7]  # 以最新流水日期所在月为当月

    # 人员名单 + 任务额直接从底表「渠道挂账」sheet A/B 列读取，
    # 与底表合计公式 C9=SUM(C4:C8) 逐行一致（2026-12-27 晨哥拍板回归底表公式口径）：
    #   张博晨在 A8、B8 空（不背渠道任务），但 C8 的 SUMIFS 仍计入门店渠道总达成，
    #   必须保留在 people 中（task=0、done=其名下白名单渠道净额），不能按"有任务"过滤掉。
    import openpyxl as _opx
    _wbf = _opx.load_workbook(XLSX, data_only=False)
    _qd = _wbf["渠道挂账"] if "渠道挂账" in _wbf.sheetnames else None
    tasks = {}
    if _qd is not None:
        for qr in range(4, _qd.max_row + 1):
            qnm = str(_qd.cell(qr, 1).value or "").strip()
            if not qnm or qnm == "合计":
                continue
            t = 0.0
            _v = _qd.cell(qr, 2).value
            if _v is not None and not (isinstance(_v, str) and _v.startswith("=")):
                try:
                    t = float(_v)
                except (TypeError, ValueError):
                    pass
            tasks[qnm] = t
    if not tasks:
        # 兜底：底表无「渠道挂账」时退回「月任务」名单 + 张博晨
        _tk = _wbf[[s for s in _wbf.sheetnames if s.endswith("月任务") or s.endswith("度任务")][0]]
        r = 4
        while True:
            nm = _tk.cell(r, 2).value
            if not (nm and str(nm).strip()):
                break
            nm = str(nm).strip()
            if nm == "合计":
                break
            tasks[nm] = 0.0
            r += 1
        tasks["张博晨"] = 0.0
    _wbf.close()

    agg = {}
    # ⚠️ 此处不做去重（2026-10-11 23:45 定论）：sa_aug_cache 的两个写入者产出的数据
    #   本来就干净——update_sa_cache 读用友前端导出xlsx（天生去重）；
    #   storyos/fetch_sales_analysis_ljc 写入前已按业务key去重。
    #   加去重反而误杀真两件：Mate XT2 21999 同款同价两台被整行签名杀掉（55909事故），
    #   10字段版时 (code,"","","") 更把同单多行杀到只剩1行（1002事故）。
    #   API直拉的重复行问题在 fetch 层解决（storyos 已做），消费端不重复设防。
    for r in recs:
        d = str(r.get("dDate") or "")[:10]
        if not d.startswith(month):
            continue
        ch = str(r.get("retailVouchHeaderDefineCharacter__HWHKQD_name") or "").strip()
        if ch not in bd.QUDAO_CHANNELS:
            continue
        p = str(r.get("iEmployeeid_name") or "").strip()
        if not p:
            continue
        # 去重双轨（key 必须区分粒度，否则误杀同单多件）：
        #   API全字段版（product+SKU 齐全）→ 业务key验重（单据+明细行+SKU+SN，修26017.01多算）
        #   xlsx解析版（无这些字段）→ key会退化为(code,"","","")把同单多行杀到只剩1行
        #     （1002事故根因，与 verify「单号+SKU误去重」同类）→ 整行签名兜底
        agg[p] = agg.get(p, 0.0) + _num(r.get("fNetMoney"))

    people = []
    for nm, task in tasks.items():
        done = round(agg.get(nm, 0.0), 2)
        # task=0（不背渠道任务者，如新员工/店长）不参与完成率，rate 置 0 防零除
        rate = round(done / task, 6) if task else 0.0
        people.append({"name": nm, "task": task, "done": done,
                       "gap": round(task - done, 2), "rate": rate})
    t_task = sum(p["task"] for p in people)
    t_done = round(sum(p["done"] for p in people), 2)
    today = datetime.date.today()
    return {
        "timeDate": today.strftime("%Y-%m-%d"),
        "timeRate": today.day / _days_in_month(today),
        "total": {"task": t_task, "done": t_done,
                  "gap": round(t_task - t_done, 2),
                  "rate": round(t_done / t_task, 6) if t_task else 0.0},
        "people": people,
    }


def _days_in_month(d):
    import calendar
    return calendar.monthrange(d.year, d.month)[1]


def main():
    if not os.path.exists(DATA):
        print("✗ 找不到 data.json，请先运行 calc_data.py")
        return 1
    if not os.path.exists(XLSX):
        print("✗ 找不到表格: %s" % XLSX)
        return 1

    # Step A：恢复 C 列公式（保持「完成」为活公式，Excel 打开自动重算）
    restore_qudao_formulas(XLSX)

    # Step B：渠道达成不再读底表「渠道挂账」C列（其 SUMIFS 引用的底表内部「销售分析」
    # sheet 已停止更新，会拿到旧月份数据）。改为直接从 sa_aug_cache（每日导出的销售
    # 分析表解析出的当月流水）按白名单渠道聚合，口径与挂账公式一致（含垫付/预订）。
    qd = build_qudao_from_cache()
    if not qd:
        print("[渠道] sa_cache 无当月数据，回退底表口径")
        wb = openpyxl.load_workbook(XLSX, data_only=True)
        wb_f = openpyxl.load_workbook(XLSX, data_only=False)
        qd = bd.read_qudao(wb, wb_f)
    if not qd:
        print("[渠道] 未找到「渠道挂账」数据，跳过")
        return 0

    # 渠道挂账完成额/任务额/达成/逐人：全部按用户 xlsx「渠道挂账」sheet 公式提取
    # （read_qudao 已读到表格公式值，如合计 24539 / 杨丽华 0）。
    # 逐人下钻的【各渠道明细】则从桌面 xlsx「销售分析」sheet 聚合（口径与挂账完成一致：含全部业务类型），
    # 全程数据源都是用户桌面文件，不再经过用友抓取缓存。
    emp_ch, ch_items, sa_lookup = read_emp_channel()
    if emp_ch:
        qd["empChannel"] = emp_ch
        print("[员工×渠道] 已聚合 %d 名员工的渠道明细（来自桌面销售分析 sheet）" % len(emp_ch))
    if ch_items:
        qd["channelItems"] = ch_items
        print("[渠道单品] 已聚合各员工×渠道单品明细（%d 人）" % len(ch_items))

    with open(DATA, encoding="utf-8") as f:
        d = json.load(f)
    # 单品明细补充 毛利/成本/原价/毛利率
    # ⚠️ 口径坑：details 的 sku 是「SKU编码」，而渠道单品(销售分析)的 sku 是「商品名称」，
    #    两者交集为 0 → 按 sku 匹配恒 0 命中。改用 (日期,净额) 匹配（实测命中 ~99%）。
    det_idx = {}       # (date, sku) 兼容旧口径
    det_idx_amt = {}   # (date, amount)
    det_idx_full = {}  # (date, amount, qty) 最精确
    for _cat, rows in (d.get("details") or {}).items():
        for r in rows:
            _dt = r.get("date")
            _sku = r.get("sku", "")
            _amt = r.get("amount")
            det_idx.setdefault((_dt, _sku), r)
            det_idx_amt.setdefault((_dt, _amt), r)
            det_idx_full.setdefault((_dt, _amt, r.get("qty")), r)
    _enriched = 0
    for _p, _chans in (qd.get("channelItems") or {}).items():
        for _ch, _items in _chans.items():
            for it in _items:
                dr = (det_idx_full.get((it.get("date"), it.get("amount"), it.get("qty")))
                      or det_idx_amt.get((it.get("date"), it.get("amount")))
                      or det_idx.get((it.get("date"), it.get("sku", ""))))
                if not dr:
                    continue
                it["origPrice"] = dr.get("origPrice")
                it["discPrice"] = dr.get("discPrice")
                it["profit"] = dr.get("profit")
                it["gpr"] = dr.get("gpr")
                it["cost"] = dr.get("cost")
                # 商品名补全：毛利明细的 name 含 颜色/内存（如 HOP-AL10 16GB+512GB 活力橙）
                if dr.get("name"):
                    it["product"] = dr["name"]
                _enriched += 1
    if _enriched:
        print("  [渠道单品] 已补毛利/成本字段 %d 条" % _enriched)

    # 品类达成明细补 单号/会员/电话：按 (员工,日期,净额) 关联销售分析
    # ⚠️ 不要加 sku：details 的 sku 是编码、销售分析的是商品名称，加进去会 0 命中
    if sa_lookup:
        _hit = 0
        for _cat, rows in (d.get("details") or {}).items():
            for r in rows:
                info = sa_lookup.get((r.get("emp"), r.get("date"),
                                      _num(r.get("amount"))))
                if not info:
                    continue
                it0 = info[0]
                r["code"] = it0.get("code", "")
                r["member"] = it0.get("member", "")
                r["phone"] = it0.get("phone", "")
                _hit += 1
        if _hit:
            print("  [品类明细] 已补单号/会员/电话 %d 条" % _hit)
    d["qudao"] = qd
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)

    t = qd.get("total") or {}
    print("[渠道] 已并入 data.json：完成 %s / 任务 %s / 达成 %.1f%%（时间进度 %.1f%%）" % (
        t.get("done"), t.get("task"),
        (t.get("rate") or 0) * 100, (qd.get("timeRate") or 0) * 100))
    return 0


if __name__ == "__main__":
    sys.exit(main())
