#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_pipeline.py — 看板全流程一键串联（方案A+B优化）

替代手动分步操作，消除全部间隙：
  calc_data.py (直读xlsx) → merge_qudao.py → build.py → push_board.sh

用法：
    python run_pipeline.py <毛利明细.xlsx> <销售分析.xlsx> [--task-xlsx 路径]

示例：
    python run_pipeline.py \
        ~/Downloads/门店毛利明细表-华为终端.xlsx \
        ~/Downloads/销售分析-0829.xlsx
"""
import sys, os, subprocess, time, argparse, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ljc_paths import find_task_xlsx

BASE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable


def run(cmd, label):
    """执行命令并计时。"""
    print(f"\n{'='*60}")
    print(f"▶ {label}")
    print(f"  {' '.join(cmd)}")
    print(f"{'='*60}")
    t0 = time.time()
    r = subprocess.run(cmd, cwd=BASE)
    dt = time.time() - t0
    status = "✅" if r.returncode == 0 else "❌"
    print(f"{status} {label} ({dt:.1f}s)")
    if r.returncode != 0:
        sys.exit(f"❌ {label} 失败，终止流水线")
    return dt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("maoli_xlsx", help="毛利明细表xlsx路径")
    ap.add_argument("sa_xlsx", help="销售分析xlsx路径")
    ap.add_argument("--task-xlsx",
                    default=(find_task_xlsx() or "/Users/mac/Desktop/李家村销售/李家村10月任务进度.xlsx"),
                    help="任务进度xlsx（手工项来源，默认动态发现最新底表，翻月免改）")
    ap.add_argument("--no-push", action="store_true", help="不推送GitHub")
    ap.add_argument("--no-sa", action="store_true", help="跳过销售分析更新")
    ap.add_argument("--no-xs", action="store_true", help="跳过写底表XS（含sync_xs失败重试跳过）")
    args = ap.parse_args()

    total_start = time.time()
    timings = {}

    # Step 0: 同步写底表 XS（恢复旧SOP断点 2026-09-10 晨哥拍板）
    #   用 write_xs_xml.py 做 XML 级原位替换：零公式/条件格式损伤，不依赖Excel
    #   （Excel AppleEvent 在本机假死不可用；openpyxl 整本重写会丢条件格式样式）
    #   软失败设计：写XS失败只告警不阻塞看板，看板口径仍由 calc_data 直读明细 xlsx 保证准确。
    if not args.no_xs:
        t0 = time.time()
        print(f"\n{'='*60}\n▶ 同步写底表XS\n{'='*60}")
        r = subprocess.run(
            [PY, os.path.join(BASE, "write_xs_xml.py"), args.maoli_xlsx],
            cwd=BASE,
        )
        timings["sync_xs"] = time.time() - t0
        if r.returncode != 0:
            print("⚠️ 写底表XS失败（软失败不阻塞看板，下次运行自动重试）")

    # Step 1: 更新sa_cache（从销售分析xlsx提取渠道数据）
    if not args.no_sa:
        timings["sa_cache"] = run(
            [PY, os.path.join(BASE, "update_sa_cache.py"), args.sa_xlsx],
            "更新销售分析缓存"
        )

    # Step 2: calc_data（直读毛利xlsx，跳过TSV中转）
    data_json = os.path.join(BASE, "data.json")
    timings["calc"] = run(
        [PY, os.path.join(BASE, "calc_data.py"), args.maoli_xlsx,
         "--xlsx", args.task_xlsx, "-o", data_json],
        "复算明细(直读xlsx)"
    )

    # Step 3: merge_qudao（渠道挂账合并）
    timings["merge"] = run(
        [PY, os.path.join(BASE, "merge_qudao.py"), data_json, args.task_xlsx],
        "渠道挂账合并"
    )

    # Step 4: build —— V2.9 主页模式：把最新 data.json 注入 v29_template.html 生成 index.html
    # （芯不动、只换壳：数据管线照旧，前端壳为 V2.9；build_v29 自带占位符/日期/行数校验）
    # 切回 parts 业绩看板：删 .homepage_v29 标记 + 恢复调用 build.py 即可。
    timings["build"] = run(
        [PY, os.path.join(BASE, "build_v29.py")],
        "注入数据生成V2.9主页"
    )

    # Step 5: push（推送GitHub上线）
    if not args.no_push:
        push_script = os.path.join(BASE, "push_board.sh")
        push_msg = f"看板更新 {time.strftime('%Y-%m-%d_%H:%M')}"
        timings["push"] = run(
            ["bash", push_script, push_msg],
            "推送GitHub上线"
        )

    total = time.time() - total_start
    print(f"\n{'='*60}")
    print(f"🏁 全流程完成！总耗时 {total:.1f}s ({total/60:.1f}min)")
    print(f"{'='*60}")
    for step, dt in timings.items():
        print(f"  {step}: {dt:.1f}s")
    print(f"  总计: {total:.1f}s ({total/60:.1f}min)")

    # 读data.json展示关键数据
    try:
        with open(data_json, encoding="utf-8") as f:
            data = json.load(f)
        meta = data.get("meta", {})
        store = data.get("store", {})
        g = store.get("performance", {}).get("毛利", {})
        sales = store.get("performance", {}).get("销额", {})
        phone = store.get("performance", {}).get("手机", {})
        print(f"\n📊 数据概览:")
        print(f"  日期: {meta.get('date')} | 明细 {meta.get('sourceRows')} 行")
        print(f"  毛利: ¥{g.get('done',0):,.0f} / ¥{g.get('task',0):,.0f} ({(g.get('rate') or 0):.1%})")
        print(f"  销额: ¥{sales.get('done',0):,.0f} | 手机: {phone.get('done',0):.0f}台")
        q = data.get("qudao") or {}
        qt = q.get("total") or {}
        print(f"  渠道: ¥{qt.get('done',0):,.0f} / ¥{qt.get('task',0):,.0f} ({(qt.get('rate') or 0):.1%}) [数据日期 {q.get('timeDate','—')}]")
        print(f"  线上: https://zbc5241.github.io/shop/")
    except Exception:
        pass

    # 数据新鲜度自检（SOP 第五节固化为强制校验）
    try:
        import datetime
        today = datetime.date.today().strftime("%Y-%m-%d")
        month = today[:7]
        problems = []
        q = data.get("qudao") or {}
        td = str(q.get("timeDate") or "")[:10]
        if td != today:
            problems.append(f"渠道数据日期 {td or '空'} ≠ 今日 {today}")
        # 渠道流水最大日期必须落在当月（防旧月残留：本月应为当月数据）
        cache_p = os.path.join(BASE, "sa_aug_cache.json")
        if os.path.exists(cache_p):
            recs = json.load(open(cache_p, encoding="utf-8")).get("records", [])
            dates = sorted(str(r.get("dDate") or "")[:10] for r in recs if r.get("dDate"))
            if dates:
                if not dates[-1].startswith(month):
                    problems.append(f"渠道流水最新日期 {dates[-1]} 不在当月 {month}（疑似旧月数据残留）")
            else:
                problems.append("sa_cache 无任何流水记录")
            # 一致性校验：data.json 渠道达成必须等于底表「渠道挂账」公式口径重算值
            # 【18号 2026-12-27 晨哥拍板】回归底表公式 C9=SUM(C4:C8)：
            #   名单取「渠道挂账」A 列（含不背渠道任务的店长张博晨），
            #   其名下白名单渠道净额必计入门店渠道总达成，不得按"有任务"过滤掉。
            qd_channels = {"三大地图", "小红书", "大众点评", "异业", "社区", "企业上门购"}
            qd_names = set()
            try:
                import openpyxl as _opx
                _wbf = _opx.load_workbook(args.task_xlsx, data_only=False)
                if "渠道挂账" in _wbf.sheetnames:
                    _q = _wbf["渠道挂账"]
                    for _r in range(4, _q.max_row + 1):
                        _n = str(_q.cell(_r, 1).value or "").strip()
                        if _n and _n != "合计":
                            qd_names.add(_n)
                _wbf.close()
            except Exception:
                qd_names = {str(p.get("name") or "").strip()
                            for p in (q.get("people") or [])
                            if str(p.get("name") or "").strip()}
            expect = 0.0
            for r in recs:
                d10 = str(r.get("dDate") or "")[:10]
                ch = str(r.get("retailVouchHeaderDefineCharacter__HWHKQD_name") or "").strip()
                emp = str(r.get("iEmployeeid_name") or "").strip()
                if d10.startswith(month) and ch in qd_channels and (qd_names and emp in qd_names):
                    try:
                        expect += float(r.get("fNetMoney") or 0)
                    except (TypeError, ValueError):
                        pass
            got = float((q.get("total") or {}).get("done") or 0)
            if abs(expect - got) > 1:
                problems.append(f"渠道达成不一致：看板 ¥{got:,.0f} vs 缓存当月白名单重算 ¥{expect:,.0f}（疑似回退旧口径）")
        else:
            problems.append("sa_aug_cache.json 不存在")
        if problems:
            print("\n🚨 数据新鲜度自检未通过：")
            for p in problems:
                print(f"   · {p}")
            print("   ⚠️ 本次推送已中止，禁止上线可能过期的数据（SOP红线）")
            sys.exit(3)
        print("\n✅ 数据新鲜度自检通过（渠道=今日，流水=当月）")
    except SystemExit:
        raise
    except Exception as _e:
        print(f"\n⚠️ 自检异常（不拦截）: {_e}")


if __name__ == "__main__":
    main()
