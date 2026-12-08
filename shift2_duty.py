# -*- coding: utf-8 -*-
"""
shift2_duty.py  ―  当番（オンコール）のルール

当番ルール T v0.3 を実装しています。shift2_core.py のロジックには手を入れず、
solve() の「追加ルールの差し込み口（extend）」から同じ計算に組み込みます。

  T1  当番は時間外・夜間・休日のオンコール。代休は発生しない
  T2  毎日：オペ2名、ICU・カテ・透析 各1名
  T3  平日：その日その部門に配置された所属の人（応援＊は対象外）
      ※当番○（サブ枠）で所属外の人は、その日どこで日勤していても可（K2）
  T4  休日のオペ・カテ：その部門の所属で、その日休み（×）の人が自宅待機
      ※当番○（サブ枠）の人も、その日休みなら自宅待機で入れる
  T5  休日のICU：休日ICUの日勤者とは別の、その日休みの人
  T6  休日透析がある日（土曜・祝日）：休日透析の日勤者のうち1名
  T7  日曜（と元日）の透析：その日休みの透析所属の人
  T8  原則◎。◎の回数が平均を超えそうなときだけ○
  T9  夜勤入り・明けの日は当番にしない
  T10 連日の当番は禁止（前月末日の当番も見る）
  T11 中1日・中2日は減点。月を3つに分けて回数をそろえる
  T12 時短勤務の人は当番にしない
  T13 平日・休日・合計の当番回数を、それぞれ全部門を通して均等化。年度累積を使う
  T14 オペ当番の2名のうち、最低1名は当番オペ◎（サブ同士の組み合わせは不可）
  T15 「当番不可」の日は当番にしない（日勤・夜勤には入れる）
"""
from io import BytesIO

from ortools.sat.python import cp_model

import shift2_core as core

DUTY_NEED = {"オペ": 2, "ICU": 1, "カテ": 1, "透析": 1}
DUTY_SKILL = {k: f"当番{k}" for k in core.DEPTS}           # 当番オペ など
DUTY_SKILLS = [DUTY_SKILL[k] for k in core.DEPTS]
DUTY_SHORT = {"オペ": "オ", "ICU": "I", "カテ": "カ", "透析": "透"}

# 当番の記号（シフト表のセルの後ろに付ける）
MARK_OPE_MAIN = "★"     # オペ当番（メイン）
MARK_OPE_SUB = "☆"      # オペ当番（サブ）
MARKS = {"ICU": "◯", "カテ": "□", "透析": "◇"}
MARK_CHARS = "★☆◯□◇◆"
MARK_LEGEND = "★＝オペ当番（メイン）　☆＝オペ当番（サブ）　◯＝ICU当番　□＝カテ当番　◇＝透析当番"


def duty_mark(staff_map, name, dept):
    """当番の記号を返す。staff_map は {名前: スタッフ}。"""
    if not dept:
        return ""
    if dept == "オペ":
        s = staff_map.get(name)
        lv = s["skills"].get(DUTY_SKILL["オペ"], "") if s else ""
        return MARK_OPE_SUB if lv == "○" else MARK_OPE_MAIN
    return MARKS.get(dept, "◆")


def strip_marks(code):
    return "".join(ch for ch in str(code) if ch not in MARK_CHARS)

# 初期値：所属部門は◎（時短は空欄）、オペ当番のサブ枠
ROOKIE_DEFAULT = {"濱浦昂佑": {"当番オペ": "○"}, "新堀佑樹": {"当番オペ": "○"}}

# 重み
W_HARD = core.W_HARD
W_ROOKIE = 8       # ○（サブ）を当番に入れる（1回あたり。均等化を優先させるため小さめ）
W_FAIR = 12        # 均等化（回数が増えるほど重く）
W_HIST = 10        # 年度累積の偏り
W_GAP1 = 30        # 中1日
W_GAP2 = 8         # 中2日
W_THIRDS = 20      # 月の前・中・後で回数がばらつく
W_CHANGE = 30      # 組み直しで当番を動かす


def ensure_duty_skills(staff):
    """古い保存データに当番の列・時短の列がなければ初期値で補う。変えたら True。"""
    changed = False
    for s in staff:
        if "jitan" not in s:
            s["jitan"] = core.is_jitan(s)
            changed = True
        for k in core.DEPTS:
            key = DUTY_SKILL[k]
            if key not in s["skills"]:
                v = "◎" if (s["dept"] == k and not s["jitan"]) else ""
                v = ROOKIE_DEFAULT.get(s["name"], {}).get(key, v)
                s["skills"][key] = v
                changed = True
    return changed


# ============================================================
# 当番のルールをモデルに組み込む（同時に解く版・勤務固定版で共通）
# ============================================================
def _build(ctx, history=None, carry_duty=None, prev_duty=None, lock_until=0, hint_duty=None):
    m = ctx["model"]
    obj, flags = ctx["obj"], ctx["flags"]
    staff, names, days = ctx["staff"], ctx["names"], ctx["days"]
    hol, dia = ctx["hol"], ctx["dia"]
    N, A, H_icu, H_dia, W, req = ctx["N"], ctx["A"], ctx["H_icu"], ctx["H_dia"], ctx["W"], ctx["req"]
    history = history or {}
    carry_duty = set(carry_duty or [])
    P, D = len(staff), len(days)

    Dv = {}   # (p, i, k) -> 当番
    for p, s in enumerate(staff):
        if core.is_jitan(s):                      # T12
            continue
        for k in core.DEPTS:
            lv = s["skills"].get(DUTY_SKILL[k], "")
            if lv not in ("◎", "○"):
                continue
            for i in range(D):
                r = req(p, i)
                if r in (core.REQ_OFF, core.REQ_TRIP, core.REQ_ABSENT, core.REQ_DUTY_NG):
                    continue
                if not hol[i]:
                    if s["dept"] == k:
                        avail = W[p, i, k]                                   # T3
                    else:
                        avail = sum(W[p, i, kk] for kk in core.DEPTS)        # サブ枠（K2）
                elif k == "透析" and dia[i]:
                    avail = H_dia[p, i]                                      # T6
                else:
                    if s["dept"] != k and lv != "○":                         # T4・T5・T7
                        continue                                             # サブ枠は休日も可
                    avail = 1 - (H_icu[p, i] + H_dia[p, i] + N[p, i] + A(p, i))   # 休み（T9も含む）
                if isinstance(avail, int) and avail <= 0:
                    continue
                v = m.NewBoolVar(f"T{p}_{i}_{k}")
                m.Add(v <= avail)
                Dv[p, i, k] = v
                if lv == "○":
                    obj.append((W_ROOKIE, v))

    # T2：人数
    for i in range(D):
        for k in core.DEPTS:
            s_ = m.NewIntVar(0, DUTY_NEED[k], "")
            m.Add(sum(Dv[p, i, k] for p in range(P) if (p, i, k) in Dv) + s_ == DUTY_NEED[k])
            obj.append((W_HARD, s_))
            flags.append((f"{i+1}日：{k}当番が{DUTY_NEED[k]}名そろわない", s_))
        # T14：オペ当番は◎が最低1名
        mains = [Dv[p, i, "オペ"] for p in range(P) if (p, i, "オペ") in Dv
                 and staff[p]["skills"].get(DUTY_SKILL["オペ"]) == "◎"]
        s_m = m.NewIntVar(0, 1, "")
        m.Add(sum(mains) + s_m >= 1)
        obj.append((W_HARD, s_m))
        flags.append((f"{i+1}日：オペ当番に◎（メイン）がいない", s_m))

    any_ = {}
    for p in range(P):
        for i in range(D):
            terms = [Dv[p, i, k] for k in core.DEPTS if (p, i, k) in Dv]
            any_[p, i] = sum(terms) if terms else 0
            if terms:
                m.Add(sum(terms) <= 1)                       # 1日1つまで
        # T10：連日禁止
        if names[p] in carry_duty and not isinstance(any_[p, 0], int):
            m.Add(any_[p, 0] == 0)
        for i in range(D - 1):
            if not (isinstance(any_[p, i], int) or isinstance(any_[p, i + 1], int)):
                m.Add(any_[p, i] + any_[p, i + 1] <= 1)
        # T11：中1日・中2日は減点
        for gap, w in ((2, W_GAP1), (3, W_GAP2)):
            for i in range(D - gap):
                a, b = any_[p, i], any_[p, i + gap]
                if isinstance(a, int) or isinstance(b, int):
                    continue
                z = m.NewBoolVar("")
                m.Add(z >= a + b - 1)
                obj.append((w, z))
        # T11：月を3つに分けて回数をそろえる
        parts = [range(0, min(10, D)), range(min(10, D), min(20, D)), range(min(20, D), D)]
        cnts = [sum(any_[p, i] for i in r if not isinstance(any_[p, i], int)) for r in parts]
        if any(not isinstance(c, int) for c in cnts):
            mx, mn = m.NewIntVar(0, 15, ""), m.NewIntVar(0, 15, "")
            for c in cnts:
                m.Add(mx >= c)
                m.Add(mn <= c)
            z = m.NewIntVar(0, 15, "")
            m.Add(z >= mx - mn - 1)
            obj.append((W_THIRDS, z))

    # T13：平日・休日を別々に均等化（＋年度累積）
    def fair(key, day_filter):
        rates = {}
        for p in range(P):
            h = history.get(names[p], {})
            if h.get("months", 0):
                if key == "duty_total":
                    rates[p] = (h.get("duty_wd", 0) + h.get("duty_hol", 0)) / h["months"]
                else:
                    rates[p] = h.get(key, 0) / h["months"]
        mean = sum(rates.values()) / len(rates) if rates else 0
        for p in range(P):
            terms = [any_[p, i] for i in range(D) if day_filter(i) and not isinstance(any_[p, i], int)]
            if not terms:
                continue
            levels = [m.NewBoolVar("") for _ in range(min(16, len(terms)))]
            for a, b in zip(levels, levels[1:]):
                m.Add(a >= b)
            m.Add(sum(levels) == sum(terms))
            for kk, b in enumerate(levels):
                c = W_FAIR * kk * kk
                if p in rates:
                    c += int(W_HIST * (rates[p] - mean) * 10)
                if c:
                    obj.append((c, b))

    fair("duty_wd", lambda i: not hol[i])
    fair("duty_hol", lambda i: hol[i])
    fair("duty_total", lambda i: True)

    # 組み直し：前回の当番をなるべく残す・固定日は動かさない
    if prev_duty:
        for p in range(P):
            g = prev_duty.get(names[p])
            if not g:
                continue
            for i in range(D):
                was = g[i] if i < len(g) else ""
                if (i + 1) <= lock_until:
                    # 固定日の当番（絶対条件）。前月末日の当番・当番不可などと食い違うときは、
                    # 表全体を「作れない」にせず、守れなかった当番として一覧に出す。
                    mis = m.NewBoolVar("")
                    if was in core.DEPTS and (p, i, was) not in Dv:
                        m.Add(mis == 1)
                    for k in core.DEPTS:
                        if (p, i, k) in Dv:
                            if was == k:
                                m.Add(mis >= 1 - Dv[p, i, k])
                            else:
                                m.Add(mis >= Dv[p, i, k])
                    obj.append((W_HARD, mis))
                    flags.append((f"{i+1}日：{names[p]}の当番を固定した内容（{was or 'なし'}）のとおりにできない", mis))
                    continue
                for k in core.DEPTS:
                    if (p, i, k) in Dv and was == k:
                        obj.append((-W_CHANGE, Dv[p, i, k]))

    if hint_duty:
        for (p, i, k), v in Dv.items():
            row = hint_duty.get(names[p])
            m.AddHint(v, int(bool(row) and i < len(row) and row[i] == k))

    def decode(val):
        duty = {nm: [""] * D for nm in names}
        for (p, i, k), v in Dv.items():
            if val(v):
                duty[names[p]][i] = k
        return {"duty": duty}

    return decode


def make_extend(history=None, carry_duty=None, prev_duty=None, lock_until=0):
    """core.solve(..., extend=make_extend(...)) で、シフトと当番を同時に解く。"""
    def extend(ctx):
        return _build(ctx, history, carry_duty, prev_duty, lock_until)
    return extend


# ============================================================
# 勤務が決まっている表（④ 技士長の表など）に当番だけを乗せる
# ============================================================
def assign_duty_fixed(year, month, staff, grid, history=None, carry_duty=None, time_limit=20, requests=None,
                      days=None):
    """勤務が決まっている表に当番だけを乗せる。requests にスタッフの入力（当番不可など）を渡すと守る。
    days を渡すと、その日付だけを対象にする（12月の表の翌年1/1〜1/3など）。"""
    requests = requests or {}
    days = days or core.month_days(year, month)
    D = len(days)
    names = [s["name"] for s in staff]
    hol = [core.is_holiday(d) for d in days]
    dia = [core.needs_dialysis(d) for d in days]
    rev = {v: k for k, v in core.DEPT_SHORT.items()}
    g = {nm: grid.get(nm, [""] * D) for nm in names}
    OFFS = {"休", "年", "特", "病"}

    def code(p, i):
        return g[names[p]][i] if i < D else ""

    N = {(p, i): int(code(p, i) == "入") for p in range(len(names)) for i in range(D)}
    H_icu = {(p, i): int(code(p, i) == "日I") for p in range(len(names)) for i in range(D)}
    H_dia = {(p, i): int(code(p, i) == "日透") for p in range(len(names)) for i in range(D)}
    W = {(p, i, k): int(rev.get(code(p, i).rstrip("*")) == k)
         for p in range(len(names)) for i in range(D) for k in core.DEPTS}

    def A(p, i):
        return int(code(p, i) == "明")

    def req(p, i):
        c = code(p, i)
        if requests.get(names[p], {}).get(str(i + 1)) == core.REQ_DUTY_NG:
            return core.REQ_DUTY_NG  # スタッフが入力した「当番不可」（T15）
        if c in OFFS:
            return core.REQ_OFF
        if c == "出":
            return core.REQ_TRIP
        if c == "−":
            return core.REQ_ABSENT
        if hol[i] and c not in ("×", "日I", "日透", "入", "明"):
            return core.REQ_OFF      # 休日に読めない記号の人は当番にしない
        return ""

    m = cp_model.CpModel()
    obj, flags = [], []
    ctx = {"model": m, "obj": obj, "flags": flags, "staff": staff, "names": names, "days": days,
           "hol": hol, "dia": dia, "N": N, "A": A, "H_icu": H_icu, "H_dia": H_dia,
           "K": {}, "O": {}, "W": W, "req": req}
    decode = _build(ctx, history, carry_duty)
    m.Minimize(sum(c * v for c, v in obj))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    st = solver.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"ok": False, "status": solver.StatusName(st)}
    val = lambda x: x if isinstance(x, int) else solver.Value(x)
    out = decode(val)
    out.update({"ok": True, "status": solver.StatusName(st),
                "duty_violations": [msg for msg, v in flags if val(v) > 0]})
    return out


# ============================================================
# チェック（計算とは別に、表だけを見て確かめる）
# ============================================================
def check_duty(year, month, staff, grid, duty, carry_duty=None, requests=None):
    days = core.month_days(year, month)
    D = len(days)
    errs = []
    sd = {s["name"]: s for s in staff}
    rev = {v: k for k, v in core.DEPT_SHORT.items()}
    carry_duty = set(carry_duty or [])
    for i, d in enumerate(days):
        tag = f"{d.month}/{d.day}"
        ope = [nm for nm, row in duty.items() if row[i] == "オペ"]
        if ope and not any(sd[nm]["skills"].get(DUTY_SKILL["オペ"]) == "◎" for nm in ope):
            errs.append(f"{tag} オペ当番に◎がいない（{'・'.join(ope)}）")
        for k in core.DEPTS:
            ppl = [nm for nm, row in duty.items() if row[i] == k]
            if len(ppl) != DUTY_NEED[k]:
                errs.append(f"{tag} {k}当番 {len(ppl)}名（必要{DUTY_NEED[k]}）")
            for nm in ppl:
                s = sd[nm]
                c = grid[nm][i]
                lv = s["skills"].get(DUTY_SKILL[k], "")
                if lv not in ("◎", "○"):
                    errs.append(f"{tag} {nm} {k}当番のスキルなし")
                if core.is_jitan(s):
                    errs.append(f"{tag} {nm} 時短なのに当番")
                if c in ("入", "明"):
                    errs.append(f"{tag} {nm} 夜勤の日に当番")
                if not core.is_holiday(d):
                    if s["dept"] == k and c != core.DEPT_SHORT[k]:
                        errs.append(f"{tag} {nm} {k}当番なのに{k}に配置されていない（{c}）")
                    if s["dept"] != k and rev.get(c.rstrip("*")) is None:
                        errs.append(f"{tag} {nm} サブ枠の当番なのに日勤していない（{c}）")
                elif k == "透析" and core.needs_dialysis(d):
                    if c != "日透":
                        errs.append(f"{tag} {nm} 透析当番なのに休日透析の日勤ではない（{c}）")
                else:
                    if c != "×":
                        errs.append(f"{tag} {nm} 休日の自宅待機なのに休みではない（{c}）")
                    if s["dept"] != k and lv != "○":
                        errs.append(f"{tag} {nm} 所属外の休日当番（サブ枠でもない）")
    for nm, row in duty.items():
        for i in range(D):
            if row[i] and (requests or {}).get(nm, {}).get(str(i + 1)) == core.REQ_DUTY_NG:
                errs.append(f"{nm} {i+1}日 当番不可の日に当番")
        if nm in carry_duty and row and row[0]:
            errs.append(f"{nm} 前月末日と1日が連続で当番")
        for i in range(D - 1):
            if row[i] and row[i + 1]:
                errs.append(f"{nm} {i+1}日・{i+2}日が連続で当番")
    return errs


def duty_table(year, month, duty):
    """当番表：行＝オペ①・オペ②・ICU・カテ・透析、列＝日付、中身＝名前"""
    D = len(core.month_days(year, month))
    rows = {"オペ①": [""] * D, "オペ②": [""] * D, "ICU": [""] * D, "カテ": [""] * D, "透析": [""] * D}
    for i in range(D):
        ope = sorted(nm for nm, r in duty.items() if r[i] == "オペ")
        for j, nm in enumerate(ope[:2]):
            rows["オペ①" if j == 0 else "オペ②"][i] = nm
        for k in ("ICU", "カテ", "透析"):
            rows[k][i] = "、".join(nm for nm, r in duty.items() if r[i] == k)
    return rows


def duty_stats(year, month, duty):
    days = core.month_days(year, month)
    out = {}
    for nm, row in duty.items():
        wd = sum(1 for i, d in enumerate(days) if row[i] and not core.is_holiday(d))
        hd = sum(1 for i, d in enumerate(days) if row[i] and core.is_holiday(d))
        dates = [i + 1 for i in range(len(row)) if row[i]]
        gaps = [b - a for a, b in zip(dates, dates[1:])]
        out[nm] = {"平日当番": wd, "休日当番": hd, "最短間隔": min(gaps) if gaps else ""}
    return out


def carry_from_prev(prev_result):
    """前月の保存済み結果から、前月末日に当番だった人の名前を返す。"""
    if not prev_result or "duty" not in prev_result:
        return []
    return [nm for nm, row in prev_result["duty"].items() if row and row[-1]]


# ============================================================
# Excel：シフト表に◆（当番）を付け、当番表のシートを足す
# ============================================================
def to_excel_with_duty(year, month, staff, grid, duty):
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = load_workbook(BytesIO(core.to_excel(year, month, staff, grid)))
    ws = wb.active
    days = core.month_days(year, month)
    # シフト表のセルに当番の記号を付ける（名前は1列目、5行目から）
    smap = {s["name"]: s for s in staff}
    for r in range(5, ws.max_row + 1):
        nm = ws.cell(r, 1).value
        if nm in duty:
            for i, k in enumerate(duty[nm]):
                if k:
                    c = ws.cell(r, 3 + i)
                    c.value = f"{c.value}{duty_mark(smap, nm, k)}"
                    support = strip_marks(c.value).endswith("*")
                    c.font = Font(bold=True, italic=support, color="C00000" if support else "000000")
                    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.cell(ws.max_row + 1, 1, MARK_LEGEND)

    ws2 = wb.create_sheet("当番表")
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wk = "月火水木金土日"
    ws2.cell(1, 1, f"{year}年{month}月　当番表").font = Font(bold=True, size=13)
    for i, d in enumerate(days):
        for rr, v in ((3, d.day), (4, wk[d.weekday()])):
            c = ws2.cell(rr, 2 + i, v)
            c.alignment = center
            c.border = border
            if core.is_holiday(d):
                c.fill = PatternFill("solid", fgColor="F4CCCC")
    table = duty_table(year, month, duty)
    for r, (lab, row) in enumerate(table.items(), start=5):
        ws2.cell(r, 1, lab).border = border
        for i, nm in enumerate(row):
            short = "、".join(x.replace(" ", "")[:3] for x in nm.split("、")) if nm else ""
            if nm and lab.startswith("オペ"):
                short = duty_mark(smap, nm, "オペ") + short
            c = ws2.cell(r, 2 + i, short)
            c.alignment = center
            c.border = border
            if not nm:
                c.fill = PatternFill("solid", fgColor="FFC7CE")
        ws2.row_dimensions[r].height = 30
    ws2.column_dimensions["A"].width = 8
    from openpyxl.utils import get_column_letter
    for i in range(len(days)):
        ws2.column_dimensions[get_column_letter(2 + i)].width = 5.5
    r = 5 + len(table) + 1
    ws2.cell(r, 1, "回数").font = Font(bold=True)
    for nm, v in duty_stats(year, month, duty).items():
        if v["平日当番"] or v["休日当番"]:
            r += 1
            ws2.cell(r, 1, nm)
            ws2.cell(r, 2, f"平日{v['平日当番']}・休日{v['休日当番']}")
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


# ============================================================
# 速く解くための手順（core はそのまま使う）
#   1. シフトだけを作る（速い）
#   2. その表に当番を乗せる（速い）
#   3. 1・2 の結果を「出発点（ヒント）」にして、シフトと当番を同時に解く
# ============================================================
def _add_shift_hints(ctx, grid):
    m, names, hol = ctx["model"], ctx["names"], ctx["hol"]
    rev = {v: k for k, v in core.DEPT_SHORT.items()}

    done = set()

    def hint(var, value):
        # 定数（勤務できない日など）と、同じ変数への二重のヒントは避ける
        if isinstance(var, int):
            return
        if not var.Name():          # 定数（名前なし）
            return
        if var.Index() in done:
            return
        done.add(var.Index())
        m.AddHint(var, int(value))

    for p, nm in enumerate(names):
        g = grid.get(nm)
        if not g:
            continue
        for i, c in enumerate(g):
            hint(ctx["N"][p, i], c == "入")
            if hol[i]:
                hint(ctx["H_icu"][p, i], c == "日I")
                hint(ctx["H_dia"][p, i], c == "日透")
            else:
                hint(ctx["K"][p, i], c == "代")
                hint(ctx["O"][p, i], c == "休")
                for k in core.DEPTS:
                    hint(ctx["W"][p, i, k], rev.get(c.rstrip("*")) == k)


def solve_with_duty(year, month, staff, requests, carry_nights=None, prev_grid=None,
                    lock_until=0, history=None, time_limit=60, carry_duty=None, prev_duty=None):
    """
    1. シフトだけを作る（出発点用・速い）
    2. 絶対条件（人数・夜勤・代休・当番の人数など）だけを満たす表を、シフトと当番同時に探す
    3. 2で守れた絶対条件は守ったまま、均等化・散らばりなどの質を上げる
    """
    t1 = max(5, time_limit // 6)
    first = core.solve(year, month, staff, requests, carry_nights, prev_grid=prev_grid,
                       lock_until=lock_until, history=history, time_limit=t1)
    if not first.get("ok"):
        return first

    def ext_a(ctx):
        decode = _build(ctx, history, carry_duty, prev_duty, lock_until)
        _add_shift_hints(ctx, first["grid"])
        hard = [(c, v) for c, v in ctx["obj"] if c >= W_HARD]
        ctx["obj"][:] = hard                       # 絶対条件の破れだけを数える
        return decode

    stage_a = core.solve(year, month, staff, requests, carry_nights, prev_grid=prev_grid,
                         lock_until=lock_until, history=history,
                         time_limit=max(10, time_limit // 3), extend=ext_a)
    if not stage_a.get("ok"):
        return stage_a
    broken = set(stage_a["violations"])

    def ext_b(ctx):
        decode = _build(ctx, history, carry_duty, prev_duty, lock_until, hint_duty=stage_a["duty"])
        _add_shift_hints(ctx, stage_a["grid"])
        for msg, v in ctx["flags"]:
            if msg not in broken and not isinstance(v, int):
                ctx["model"].Add(v == 0)           # 2で守れた条件は必ず守る
        return decode

    stage_b = core.solve(year, month, staff, requests, carry_nights, prev_grid=prev_grid,
                         lock_until=lock_until, history=history,
                         time_limit=max(10, time_limit - t1 - max(10, time_limit // 3)), extend=ext_b)
    if stage_b.get("ok"):
        return stage_b
    stage_a["unmet"] = stage_a.get("unmet", [])
    return stage_a


# ============================================================
# 当番が決まらなかった日の理由（候補者ごとに、なぜ入れなかったか）
# ============================================================
def explain_unfilled(year, month, staff, grid, duty, requests=None, carry_duty=None):
    """当番の人数が足りない日・部門について、候補者が入れなかった理由を返す。
    戻り値：[(見出し, [(名前, 理由), ...]), ...]"""
    requests = requests or {}
    carry_duty = set(carry_duty or [])
    days = core.month_days(year, month)
    D = len(days)
    rev = {v: k for k, v in core.DEPT_SHORT.items()}
    req_name = {core.REQ_OFF: "休み希望", core.REQ_DUTY_NG: "当番不可", core.REQ_TRIP: "出張", core.REQ_ABSENT: "不在"}
    out = []
    for i, d in enumerate(days):
        hol = core.is_holiday(d)
        for k in core.DEPTS:
            have = [nm for nm, row in duty.items() if row[i] == k]
            if len(have) >= DUTY_NEED[k]:
                continue
            reasons = []
            for s in staff:
                nm = s["name"]
                lv = s["skills"].get(DUTY_SKILL[k], "")
                if lv not in ("◎", "○") or nm in have:
                    continue
                if not hol and s["dept"] != k and lv != "○":
                    continue
                if hol and s["dept"] != k and lv != "○" and not (k == "透析" and core.needs_dialysis(d)):
                    continue
                c = grid.get(nm, [""] * D)[i]
                r = requests.get(nm, {}).get(str(i + 1), "")
                why = None
                if core.is_jitan(s):
                    why = "時短勤務"
                elif r in req_name:
                    why = req_name[r]
                elif c == "入":
                    why = "夜勤入りの日"
                elif c == "明":
                    why = "夜勤明けの日"
                elif hol and k == "透析" and core.needs_dialysis(d):
                    if c != "日透":
                        why = "休日透析の日勤ではない（休日透析の日は日勤者が当番）"
                elif hol and c in ("日I", "日透"):
                    why = "その日は休日日勤"
                elif hol and c != "×":
                    why = f"その日は「{c}」"
                elif not hol and s["dept"] == k and c != core.DEPT_SHORT[k]:
                    why = f"その日は{k}に配置されていない（{c or '空欄'}）"
                elif not hol and s["dept"] != k and rev.get(c.rstrip("*")) is None:
                    why = f"その日は日勤していない（{c or '空欄'}）"
                if why is None:
                    other = duty.get(nm, [""] * D)[i]
                    prev = duty.get(nm, [""] * D)[i - 1] if i > 0 else ("前月" if nm in carry_duty else "")
                    nxt = duty.get(nm, [""] * D)[i + 1] if i + 1 < D else ""
                    if other:
                        why = f"同じ日に{other}当番"
                    elif prev:
                        why = f"前日も当番（{prev}）" if prev != "前月" else "前月末日も当番"
                    elif nxt:
                        why = f"翌日も当番（{nxt}）"
                    else:
                        why = "入れるはず（ほかの条件との兼ね合いで外れた可能性）"
                reasons.append((nm, why))
            title = f"{d.month}/{d.day}（{'月火水木金土日'[d.weekday()]}）{k}当番：{len(have)}/{DUTY_NEED[k]}名"
            out.append((title, reasons))
    return out
