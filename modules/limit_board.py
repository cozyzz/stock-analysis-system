# -*- coding: utf-8 -*-
"""涨跌停模块 · 连板天梯（东财涨停板池，含封板时间）

数据源：akshare stock_zt_pool_em（涨停板池）/ stock_zt_pool_dtgc_em（跌停股池）。
东财直接给：首次封板时间/最后封板时间/炸板次数/连板数/所属行业。

口径：
  - 只记录主板票（代码 600/601/603/605/000/001/002/003，排除创业板/科创板/北交所）+ 非 ST。
  - 炸板不计：炸板次数 > 0 的剔除（只保留一路封板未打开的）。
  - 连板数取东财"连板数"字段（首板=1）。
  - 东财涨停池只保留约最近 20 个交易日，更早返回空（该日跳过）。
"""
import os
import time
import pickle
import akshare as ak
import config as C

KEY = "limit_board"
NAME = "涨跌停"
DESC = "涨停/跌停 · 连板天梯（封板时间，炸板不计，仅主板）"
order = 5

LOOKBACK_DAYS = 12        # 最近 N 交易日（东财涨停池保留约 20 天，取 12 留余量）
RATE_LIMIT = 5.0          # 东财接口间隔（秒，连续请求易限流）
MAX_RETRY = 2


def build(ctx):
    import datetime as _dt
    name_map = ctx.name_map or {}
    days = []
    d = _dt.date.today()
    seen = 0
    back = 0
    while seen < LOOKBACK_DAYS and back < LOOKBACK_DAYS * 4:
        dstr = d.strftime("%Y%m%d")
        if d.weekday() < 5:   # 跳周末
            zt = _fetch(ak.stock_zt_pool_em, dstr)
            dt = _fetch(ak.stock_zt_pool_dtgc_em, dstr)
            if (zt is not None and len(zt)) or (dt is not None and len(dt)):
                seen += 1
                zt_list = _parse(zt, name_map)
                dt_list = _parse(dt, name_map)
                zt_list.sort(key=lambda x: (-x["streak"], x["sym"]))
                dt_list.sort(key=lambda x: (-x["streak"], x["sym"]))
                days.append({
                    "date": dstr[:4] + "-" + dstr[4:6] + "-" + dstr[6:8],
                    "zt_count": len(zt_list), "dt_count": len(dt_list),
                    "max_streak": (zt_list[0]["streak"] if zt_list else 0),
                    "zt": zt_list, "dt": dt_list,
                })
        d -= _dt.timedelta(days=1)
        back += 1
    # days 从今日往前拉，新在前（days[0]=最新日）；不 reverse，latest/asof/前端默认都取 days[0]
    ladder = _ladder(days[0]["zt"]) if days else []
    industry_heat = _industry_heat(days)
    return {
        "asof": days[0]["date"] if days else None,
        "days": days,
        "ladder": ladder,
        "latest": days[0] if days else None,
        "industry_heat": industry_heat,
        "lookback": LOOKBACK_DAYS,
        "source": "东财涨停板池(含封板时间, 不依赖本地ohlcv)",
    }


def _fetch(fn, dstr):
    cache_dir = os.path.join(C.DATA_DIR, "zt_pool")
    cache = os.path.join(cache_dir, f"{dstr}_{fn.__name__}.pkl")
    if os.path.exists(cache):
        try:
            with open(cache, "rb") as f:
                return pickle.load(f)
        except Exception:
            pass
    for i in range(MAX_RETRY + 1):
        try:
            df = fn(date=dstr)
            if df is not None and len(df):
                os.makedirs(cache_dir, exist_ok=True)
                with open(cache, "wb") as f:
                    pickle.dump(df, f)
                return df
            return None
        except Exception:
            if i < MAX_RETRY:
                time.sleep(RATE_LIMIT)
            else:
                return None
        time.sleep(RATE_LIMIT)
    return None


def _parse(df, name_map):
    if df is None or not len(df):
        return []
    out = []
    for _, r in df.iterrows():
        code = str(r.get("代码", "")).zfill(6)
        if not _is_main(code):
            continue
        name = str(r.get("名称", ""))
        if "ST" in name.upper():
            continue
        broken = int(r.get("炸板次数", 0) or 0)
        if broken > 0:
            continue   # 炸板不计
        sym = _sym_of(code)
        streak = int(r.get("连板数", 1) or 1)
        out.append({
            "sym": sym, "name": name_map.get(sym, name), "streak": streak,
            "close": _f(r.get("最新价")),
            "first_seal": _fmt_time(str(r.get("首次封板时间", ""))),
            "last_seal": _fmt_time(str(r.get("最后封板时间", ""))),
            "board": _board_tag(code),
            "industry": str(r.get("所属行业", "")),
        })
    return out


def _ladder(zt_list):
    grp = {}
    for x in zt_list:
        grp.setdefault(x["streak"], []).append(
            {"sym": x["sym"], "name": x["name"], "first_seal": x["first_seal"]})
    # 组内按首次封板时间升序（最早封板的在前，直观对比谁先封板）
    return [{"streak": s, "count": len(grp[s]),
             "items": sorted(grp[s], key=lambda i: i["first_seal"])}
            for s in sorted(grp, reverse=True)]


def _industry_heat(days):
    """行业涨停分布 + 近 N 日行业热度矩阵。days 最新在前；矩阵按旧→新展示（左旧右新）。"""
    if not days:
        return {}
    latest = {}
    for x in days[0]["zt"]:
        ind = x.get("industry") or "未分类"
        latest[ind] = latest.get(ind, 0) + 1
    latest_list = [{"industry": k, "count": v}
                   for k, v in sorted(latest.items(), key=lambda x: -x[1])]
    chrono = list(reversed(days))          # 旧→新
    dates = [d["date"][5:] for d in chrono]   # MM-DD，左旧右新
    heat = {}
    for di, d in enumerate(chrono):
        for x in d["zt"]:
            ind = x.get("industry") or "未分类"
            heat.setdefault(ind, [0] * len(chrono))
            heat[ind][di] += 1
    matrix = [{"industry": ind, "counts": counts, "total": sum(counts)}
              for ind, counts in heat.items()]
    matrix.sort(key=lambda x: -x["total"])
    return {"dates": dates, "latest": latest_list, "matrix": matrix}


def _is_main(code):
    return code[:3] in ("600", "601", "603", "605", "000", "001", "002", "003")


def _sym_of(code):
    return ("sh" + code) if code.startswith(("60", "68", "9")) else ("sz" + code)


def _board_tag(code):
    if code.startswith(("600", "601", "603", "605")):
        return "主板"
    if code.startswith(("000", "001", "002", "003")):
        return "中小板"
    return ""


def _fmt_time(t):
    if len(t) == 6 and t.isdigit():
        return t[:2] + ":" + t[2:4] + ":" + t[4:6]
    return t


def _f(v):
    try:
        return round(float(v), 2)
    except Exception:
        return None


def _to_yyyymmdd(d):
    return str(d)[:10].replace("-", "")
