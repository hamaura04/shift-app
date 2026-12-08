# -*- coding: utf-8 -*-
"""
shift2_core.py  ―  shift2 app のルール計算・自動作成エンジン

ルール一覧 v0.6 を OR-Tools (CP-SAT) で実装しています。
画面（shift2_app.py）とは分けてあるので、ルールを変えるときはこのファイルだけを直します。
"""
import calendar
import datetime as dt
import json
import os
from io import BytesIO

import jpholiday
from ortools.sat.python import cp_model

# ============================================================
# 基本定義
# ============================================================
DEPTS = ["オペ", "ICU", "カテ", "透析"]
DEPT_SHORT = {"オペ": "オ", "ICU": "I", "カテ": "カ", "透析": "透"}
WEEKDAY_SKILL = {k: f"平日{k}" for k in DEPTS}          # 平日オペ など
SKILLS = ["平日オペ", "平日ICU", "平日カテ", "平日透析", "休日ICU", "休日透析", "夜勤"]
SKILL_VALUES = ["◎", "○", ""]                            # ◎=メイン ○=サブ 空欄=不可

# 休み希望・予定の入力コード
REQ_OFF = "休"      # 休み希望（年休など）
REQ_TRIP = "出"     # 出張
REQ_ABSENT = "−"    # 不在（育休・産休など）
REQ_DUTY_NG = "当"  # 当番不可（日勤はするが当番には入らない）
REQ_CODES = ["", REQ_OFF, REQ_DUTY_NG, REQ_TRIP, REQ_ABSENT]

# ルールの数値（R2・R18・R13 など）
RULES = {
    "min_hard": {"オペ": 4, "カテ": 4, "ICU": 2, "透析": 2},   # 平日・絶対に守る人数
    "min_main": {"オペ": 2, "カテ": 2, "ICU": 1, "透析": 1},   # 平日・うち◎の人数
    "target": {"オペ": 4, "カテ": 4, "ICU": 4, "透析": 4},     # 平日・できれば
    "night_gap": 7,        # 入りから何日後に次の入りに入れるか
    "dakyu_window": 7,     # 代休を付けたい範囲（前後○日）
}

# 目的関数の重み（大きいほど優先）
W_HARD = 100000      # 絶対条件（守れないときだけ破って一覧表示する）
W_REQUEST = 3000     # 休み希望を通せない
W_TARGET = 30        # ICU・透析が4名に届かない（1名あたり）
W_CHANGE = 60        # 組み直し時、前回の表から夜勤・休日日勤・代休を動かす
W_CHANGE_DEPT = 2    # 組み直し時、平日の配置部門を動かす
W_FAR_DAKYU = 8      # 代休が前後7日の外
W_SUB = 6            # ○（サブ）で配置
W_SUPPORT = 4        # 所属外の部門へ応援
W_FAIR = 40          # 均等化（2回目以降の1回あたりの重み）
W_HIST = 15          # 年度累積の偏り


# ============================================================
# カレンダー（R1・R4）
# ============================================================
def is_holiday(d: dt.date) -> bool:
    if d.weekday() >= 5:
        return True
    if jpholiday.is_holiday(d):
        return True
    if (d.month == 12 and d.day >= 29) or (d.month == 1 and d.day <= 3):
        return True
    return False


def needs_dialysis(d: dt.date) -> bool:
    """休日透析が2名必要な日：土曜日と、日曜以外の休日。元日は除く。"""
    if not is_holiday(d):
        return False
    if d.month == 1 and d.day == 1:
        return False
    return d.weekday() != 6


def month_days(year: int, month: int):
    n = calendar.monthrange(year, month)[1]
    return [dt.date(year, month, i) for i in range(1, n + 1)]


def fiscal_year(year: int, month: int) -> int:
    return year if month >= 4 else year - 1


# ============================================================
# 初期スタッフ（12月の技士長シフト表から推測した初期値）
# ============================================================
INITIAL_STAFF = [
    # 名前, 所属, 夜勤, 休日ICU, 休日透析
    ("冨澤 学", "オペ", "○", "○", ""),
    ("熊谷崇嗣", "オペ", "○", "○", ""),
    ("煤賀 新", "オペ", "○", "○", ""),
    ("鈴木悠平", "オペ", "○", "○", ""),
    ("中村聖也", "オペ", "○", "○", ""),
    ("畠山拓也", "ICU", "○", "◎", ""),
    ("星野将希", "ICU", "○", "◎", ""),
    ("佐藤裕斗", "ICU", "○", "◎", ""),
    ("堀井隆世", "ICU", "○", "◎", ""),
    ("小野友紀", "ICU", "", "◎", ""),
    ("新堀佑樹", "カテ", "○", "○", ""),
    ("濱浦昂佑", "カテ", "○", "○", ""),
    ("島﨑 寿", "カテ", "○", "○", ""),
    ("佐藤晃太郎", "カテ", "○", "○", "○"),
    ("岡村瑛葵", "カテ", "○", "○", ""),
    ("伊藤紬", "カテ", "○", "○", "○"),
    ("吉田陽平", "透析", "○", "", "◎"),
    ("小山内康貴", "透析", "", "", ""),
    ("小林浩悦", "透析", "", "", "◎"),
    ("加藤美沙枝", "透析", "", "", "◎"),
    ("三浦亜矢子", "透析", "", "", "◎"),
    ("藤原未咲", "透析", "", "", ""),
]


JITAN = {"加藤美沙枝", "三浦亜矢子", "小野友紀"}   # 時短勤務（当番に入れない）


def is_jitan(s):
    """スタッフの時短勤務フラグ。古い保存データ（フラグなし）は初期名簿から補う。"""
    if "jitan" in s:
        return bool(s["jitan"])
    return s["name"] in JITAN


def initial_staff():
    staff = []
    for name, dept, night, h_icu, h_dia in INITIAL_STAFF:
        skills = {}
        for k in DEPTS:
            # 所属部門は◎、それ以外は仮に○（応援可）。実態に合わせて画面で直す。
            skills[WEEKDAY_SKILL[k]] = "◎" if k == dept else "○"
        skills["休日ICU"] = h_icu
        skills["休日透析"] = h_dia
        skills["夜勤"] = night
        staff.append({"name": name, "dept": dept, "skills": skills, "jitan": name in JITAN})
    return staff


# ============================================================
# 保存・読み込み（JSON）
# ============================================================
def data_dir(base):
    path = os.path.join(base, "shift2_data")
    os.makedirs(path, exist_ok=True)
    return path


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


# ============================================================
# 自動作成（OR-Tools）
# ============================================================
def solve(year, month, staff, requests, carry_nights=None, prev_grid=None,
          lock_until=0, history=None, time_limit=30, rules=None, extend=None):
    """
    staff      : [{"name","dept","skills":{...}}]
    requests   : {name: {day(int): "休"/"出"/"−"}}
    carry_nights: {前月末から何日前(1=前月末日): name}  前月の夜勤入り（R7b・R18）
    prev_grid  : 前回の結果 {name: [code,...]}（組み直し・固定用）
    lock_until : この日までは前回の結果のまま固定
    history    : {name: {"night": n, "holiday": n, "months": n}}  年度累積（R17）
    """
    R = rules or RULES
    carry_nights = carry_nights or {}
    history = history or {}
    days = month_days(year, month)
    D = len(days)
    hol = [is_holiday(d) for d in days]
    dia = [needs_dialysis(d) for d in days]
    names = [s["name"] for s in staff]
    P = len(staff)

    def req(p, i):
        if i < 0 or i >= D:
            return ""
        return requests.get(names[p], {}).get(str(i + 1), "") or \
            requests.get(names[p], {}).get(i + 1, "")

    def skill(p, key):
        return staff[p]["skills"].get(key, "")

    m = cp_model.CpModel()
    obj = []          # (係数, 変数)
    flags = []        # 絶対条件の破れ (説明, 変数)

    # ---------- 変数 ----------
    N = {}   # 夜勤入り
    for p in range(P):
        can_night = skill(p, "夜勤") in ("◎", "○")
        for i in range(D):
            ok = can_night and req(p, i) not in (REQ_ABSENT, REQ_TRIP) \
                and req(p, i + 1) not in (REQ_ABSENT, REQ_TRIP)
            N[p, i] = m.NewBoolVar(f"N{p}_{i}") if ok else m.NewConstant(0)

    # 明け：前日の入り。1日目は前月末日の入り（carry 1）
    carry_by_name = {}
    for k, nm in carry_nights.items():
        if nm:
            carry_by_name.setdefault(nm, []).append(int(k))

    def A(p, i):
        if i == 0:
            return 1 if 1 in carry_by_name.get(names[p], []) else 0
        return N[p, i - 1]

    H_icu, H_dia, K, O, W = {}, {}, {}, {}, {}
    for p in range(P):
        for i in range(D):
            r = req(p, i)
            free = r not in (REQ_ABSENT, REQ_TRIP)
            if hol[i]:
                H_icu[p, i] = m.NewBoolVar(f"HI{p}_{i}") if free and skill(p, "休日ICU") in ("◎", "○") else m.NewConstant(0)
                H_dia[p, i] = m.NewBoolVar(f"HD{p}_{i}") if free and dia[i] and skill(p, "休日透析") in ("◎", "○") else m.NewConstant(0)
            else:
                K[p, i] = m.NewBoolVar(f"K{p}_{i}") if free else m.NewConstant(0)
                O[p, i] = m.NewBoolVar(f"O{p}_{i}") if r == REQ_OFF else m.NewConstant(0)
                for k in DEPTS:
                    s = skill(p, WEEKDAY_SKILL[k])
                    if staff[p]["dept"] == k and not s:
                        s = "◎"
                    W[p, i, k] = m.NewBoolVar(f"W{p}_{i}_{k}") if free and s in ("◎", "○") else m.NewConstant(0)

    # ---------- 1人1日1つの状態 ----------
    for p in range(P):
        for i in range(D):
            r = req(p, i)
            fixed = 1 if r in (REQ_ABSENT, REQ_TRIP) else 0
            a = A(p, i)
            if hol[i]:
                # 休日：休日日勤・入り・明けのどれか1つまで（何もなければ休み）
                m.Add(H_icu[p, i] + H_dia[p, i] + N[p, i] + a + fixed <= 1)
                if r == REQ_OFF:   # 休日の休み希望：勤務が入ったら希望不成立
                    v = m.NewBoolVar("")
                    m.Add(H_icu[p, i] + H_dia[p, i] + N[p, i] + a >= 1).OnlyEnforceIf(v)
                    m.Add(H_icu[p, i] + H_dia[p, i] + N[p, i] + a == 0).OnlyEnforceIf(v.Not())
                    obj.append((W_REQUEST, v))
            else:
                # 平日：日勤（どこか1部門）・代休・入り・明け・希望休・出張・不在 のちょうど1つ（R15）
                m.Add(sum(W[p, i, k] for k in DEPTS) + K[p, i] + N[p, i] + a + O[p, i] + fixed == 1)
                if r == REQ_OFF:
                    v = m.NewBoolVar("")
                    m.Add(O[p, i] == 0).OnlyEnforceIf(v)
                    m.Add(O[p, i] == 1).OnlyEnforceIf(v.Not())
                    obj.append((W_REQUEST, v))

    # ---------- 夜勤（R6・R18） ----------
    gap = R["night_gap"]
    for i in range(D):
        s = m.NewIntVar(0, 1, f"sN{i}")
        m.Add(sum(N[p, i] for p in range(P)) + s == 1)
        obj.append((W_HARD, s))
        flags.append((f"{i+1}日：夜勤が1名入らない", s))
    for p in range(P):
        carried = carry_by_name.get(names[p], [])
        # 前月の入りから gap 日以内は入れない
        for k in carried:
            for i in range(0, max(0, gap - k)):
                m.Add(N[p, i] == 0)
        for i in range(D):
            m.Add(sum(N[p, j] for j in range(i, min(D, i + gap))) <= 1)

    # ---------- 休日日勤（R3・R4） ----------
    for i in range(D):
        if not hol[i]:
            continue
        s = m.NewIntVar(0, 1, "")
        m.Add(sum(H_icu[p, i] for p in range(P)) + s == 1)
        obj.append((W_HARD, s))
        flags.append((f"{i+1}日：休日ICUが1名入らない", s))
        if dia[i]:
            s2 = m.NewIntVar(0, 2, "")
            m.Add(sum(H_dia[p, i] for p in range(P)) + s2 == 2)
            obj.append((W_HARD, s2))
            flags.append((f"{i+1}日：休日透析が2名そろわない", s2))
            s3 = m.NewIntVar(0, 1, "")
            m.Add(sum(H_dia[p, i] for p in range(P) if skill(p, "休日透析") == "◎") + s3 >= 1)
            obj.append((W_HARD, s3))
            flags.append((f"{i+1}日：休日透析に◎がいない", s3))
            # 当番を兼ねられるメイン（休日透析◎・透析所属・時短でない）を1名以上（T6）
            s4 = m.NewIntVar(0, 1, "")
            m.Add(sum(H_dia[p, i] for p in range(P) if skill(p, "休日透析") == "◎"
                      and staff[p]["dept"] == "透析" and not is_jitan(staff[p])) + s4 >= 1)
            obj.append((W_HARD, s4))
            flags.append((f"{i+1}日：休日透析に当番できるメインがいない", s4))

    # ---------- 平日の部門配置（R2） ----------
    for i in range(D):
        if hol[i]:
            continue
        for k in DEPTS:
            tot = sum(W[p, i, k] for p in range(P))
            main = sum(W[p, i, k] for p in range(P)
                       if skill(p, WEEKDAY_SKILL[k]) == "◎" or (staff[p]["dept"] == k and not skill(p, WEEKDAY_SKILL[k])))
            s = m.NewIntVar(0, 10, "")
            m.Add(tot + s >= R["min_hard"][k])
            obj.append((W_HARD, s))
            flags.append((f"{i+1}日：{k}が{R['min_hard'][k]}名に届かない", s))
            s2 = m.NewIntVar(0, 10, "")
            m.Add(main + s2 >= R["min_main"][k])
            obj.append((W_HARD, s2))
            flags.append((f"{i+1}日：{k}の◎が{R['min_main'][k]}名に届かない", s2))
            if R["target"][k] > R["min_hard"][k]:
                s3 = m.NewIntVar(0, 10, "")
                m.Add(tot + s3 >= R["target"][k])
                obj.append((W_TARGET, s3))
        for p in range(P):
            for k in DEPTS:
                if staff[p]["dept"] != k:
                    obj.append((W_SUPPORT, W[p, i, k]))
                if skill(p, WEEKDAY_SKILL[k]) == "○":
                    obj.append((W_SUB, W[p, i, k]))

    # ---------- 代休（R10・R11・R13） ----------
    wdays = [i for i in range(D) if not hol[i]]
    gen_expr = {}
    for p in range(P):
        events = []          # 代休が発生する勤務（日ごと）
        ev_by_day = {}
        for i in range(D):
            if hol[i]:
                e = H_icu[p, i] + H_dia[p, i] + N[p, i] + A(p, i) + (1 if req(p, i) == REQ_TRIP else 0)
                events.append(e)
                ev_by_day[i] = e
        gen = sum(events) if events else 0
        gen_expr[p] = gen
        kd = sum(K[p, i] for i in wdays) if wdays else 0
        m.Add(kd <= gen)
        s = m.NewIntVar(0, 40, "")
        m.Add(kd + s == gen)
        obj.append((W_HARD, s))
        flags.append((f"{names[p]}：代休を月内に付けきれない", s))
        # 前後7日以内に発生源がない代休にペナルティ
        win = R["dakyu_window"]
        for i in wdays:
            near = [ev_by_day[j] for j in ev_by_day if abs(j - i) <= win]
            if not near:
                obj.append((W_FAR_DAKYU, K[p, i]))
                continue
            far = m.NewBoolVar("")
            m.Add(far >= K[p, i] - sum(near))
            obj.append((W_FAR_DAKYU, far))

    # ---------- 均等化と年度累積（R17） ----------
    def fairness(counts, key):
        rates = []
        for p in range(P):
            h = history.get(names[p], {})
            months = max(1, h.get("months", 0))
            rates.append(h.get(key, 0) / months if h.get("months", 0) else None)
        known = [r for r in rates if r is not None]
        mean = sum(known) / len(known) if known else 0
        for p, (cnt, elig) in counts.items():
            if not elig:
                continue
            avail = sum(1 for i in range(D) if req(p, i) != REQ_ABSENT) / D
            if avail <= 0:
                continue
            levels = [m.NewBoolVar("") for _ in range(8)]
            for a_, b_ in zip(levels, levels[1:]):
                m.Add(a_ >= b_)
            m.Add(sum(levels) == cnt)
            for kk, b in enumerate(levels):
                # kk+1 回目のコスト：回数が増えるほど重く、在籍日数が少ない人ほど重く
                c = int(W_FAIR * kk * kk / avail)
                if rates[p] is not None:
                    c += int(W_HIST * (rates[p] - mean) * 10)
                if c:
                    obj.append((c, b))

    night_cnt = {p: (sum(N[p, i] for i in range(D)), skill(p, "夜勤") in ("◎", "○")) for p in range(P)}
    hol_cnt = {p: (sum(H_icu[p, i] + H_dia[p, i] for i in range(D) if hol[i]),
                   skill(p, "休日ICU") in ("◎", "○") or skill(p, "休日透析") in ("◎", "○")) for p in range(P)}
    fairness(night_cnt, "night")
    fairness(hol_cnt, "holiday")

    # ---------- 組み直し・固定（R20） ----------
    if prev_grid:
        for p in range(P):
            g = prev_grid.get(names[p])
            if not g:
                continue
            for i in range(D):
                c = g[i] if i < len(g) else ""
                locked = (i + 1) <= lock_until
                pairs = [(N[p, i], c == "入")]
                if hol[i]:
                    pairs += [(H_icu[p, i], c == "日I"), (H_dia[p, i], c == "日透")]
                else:
                    pairs += [(K[p, i], c == "代")]
                if not hol[i]:
                    for k in DEPTS:
                        pairs.append((W[p, i, k], c.rstrip("*") == DEPT_SHORT[k]))
                if locked:
                    # 固定日：前の表のとおりにする（絶対条件）。
                    # 休み希望・出張・前月末の夜勤などと食い違って守れないときは、
                    # 表全体を「作れない」にせず、守れなかった日として一覧に出す。
                    mis = m.NewBoolVar("")
                    for var, was in pairs:
                        if was:
                            m.Add(mis >= 1 - var)
                        else:
                            m.Add(mis >= var)
                    obj.append((W_HARD, mis))
                    flags.append((f"{i+1}日：{names[p]}を固定した内容（{c or '空欄'}）のとおりにできない", mis))
                    continue
                for var, was in pairs:
                    if was:
                        w = W_CHANGE
                        if not hol[i] and var is not N[p, i] and var is not K[p, i]:
                            w = W_CHANGE_DEPT
                        obj.append((-w, var))   # 前と同じなら得点

    # ---------- 追加ルールの差し込み口（当番など。shift2_duty.py が使う） ----------
    decode = None
    if extend is not None:
        ctx = {"model": m, "obj": obj, "flags": flags, "staff": staff, "names": names,
               "days": days, "hol": hol, "dia": dia, "N": N, "A": A, "H_icu": H_icu,
               "H_dia": H_dia, "K": K, "O": O, "W": W, "req": req}
        decode = extend(ctx)

    m.Minimize(sum(c * v for c, v in obj))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    st = solver.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"ok": False, "status": solver.StatusName(st)}

    val = lambda x: x if isinstance(x, int) else solver.Value(x)

    grid = {}
    for p in range(P):
        row = []
        for i in range(D):
            r = req(p, i)
            if r == REQ_ABSENT:
                row.append("−"); continue
            if r == REQ_TRIP:
                row.append("出"); continue
            if val(N[p, i]):
                row.append("入"); continue
            if val(A(p, i)):
                row.append("明"); continue
            if hol[i]:
                if val(H_icu[p, i]):
                    row.append("日I")
                elif val(H_dia[p, i]):
                    row.append("日透")
                else:
                    row.append("×")
            else:
                if val(K[p, i]):
                    row.append("代")
                elif val(O[p, i]):
                    row.append("休")
                else:
                    code = ""
                    for k in DEPTS:
                        if val(W[p, i, k]):
                            code = DEPT_SHORT[k] + ("" if staff[p]["dept"] == k else "*")
                    row.append(code)
        grid[names[p]] = row

    violations = [msg for msg, v in flags if val(v) > 0]
    unmet = []
    for p in range(P):
        for i in range(D):
            if req(p, i) == REQ_OFF and grid[names[p]][i] not in ("休", "×", "代"):
                unmet.append(f"{days[i].month}/{days[i].day} {names[p]}（{grid[names[p]][i]}）")
    out = {"ok": True, "status": solver.StatusName(st), "grid": grid,
           "violations": violations, "unmet": unmet, "year": year, "month": month}
    if decode is not None:
        out.update(decode(val))
    return out


# ============================================================
# 結果のチェック（ソルバーとは別に、表だけを見てルールを確認する）
# ============================================================
def check_grid(year, month, staff, grid, requests, carry_nights=None, rules=None):
    R = rules or RULES
    carry_nights = carry_nights or {}
    days = month_days(year, month)
    D = len(days)
    errs = []
    skill = {s["name"]: s["skills"] for s in staff}
    dept_of = {s["name"]: s["dept"] for s in staff}
    rev = {v: k for k, v in DEPT_SHORT.items()}

    def is_main(nm, k):
        v = skill[nm].get(WEEKDAY_SKILL[k], "")
        return v == "◎" or (dept_of[nm] == k and not v)

    for i, d in enumerate(days):
        tag = f"{d.month}/{d.day}"
        nights = [nm for nm, g in grid.items() if g[i] == "入"]
        if len(nights) != 1:
            errs.append(f"{tag} 夜勤入りが{len(nights)}名")
        if is_holiday(d):
            icu = [nm for nm, g in grid.items() if g[i] == "日I"]
            dia = [nm for nm, g in grid.items() if g[i] == "日透"]
            if len(icu) != 1:
                errs.append(f"{tag} 休日ICUが{len(icu)}名")
            need = 2 if needs_dialysis(d) else 0
            if len(dia) != need:
                errs.append(f"{tag} 休日透析が{len(dia)}名（必要{need}）")
            if need and not any(skill[nm].get("休日透析") == "◎" for nm in dia):
                errs.append(f"{tag} 休日透析に◎がいない")
            sd = {x["name"]: x for x in staff}
            if need and not any(skill[nm].get("休日透析") == "◎" and dept_of[nm] == "透析"
                                and not is_jitan(sd[nm]) for nm in dia):
                errs.append(f"{tag} 休日透析に当番できるメインがいない")
            for nm in icu:
                if skill[nm].get("休日ICU") not in ("◎", "○"):
                    errs.append(f"{tag} {nm} 休日ICUのスキルなし")
            for nm in dia:
                if skill[nm].get("休日透析") not in ("◎", "○"):
                    errs.append(f"{tag} {nm} 休日透析のスキルなし")
        else:
            for k in DEPTS:
                ppl = [nm for nm, g in grid.items() if g[i].rstrip("*") == DEPT_SHORT[k]]
                mains = [nm for nm in ppl if is_main(nm, k)]
                if len(ppl) < R["min_hard"][k]:
                    errs.append(f"{tag} {k} {len(ppl)}名（最低{R['min_hard'][k]}）")
                if len(mains) < R["min_main"][k]:
                    errs.append(f"{tag} {k} ◎{len(mains)}名（最低{R['min_main'][k]}）")
                for nm in ppl:
                    if skill[nm].get(WEEKDAY_SKILL[k]) not in ("◎", "○") and dept_of[nm] != k:
                        errs.append(f"{tag} {nm} 平日{k}のスキルなし")
            for nm, g in grid.items():
                if g[i] == "":
                    errs.append(f"{tag} {nm} 平日なのに何も入っていない")

    carry_by_name = {}
    for k, nm in carry_nights.items():
        if nm:
            carry_by_name.setdefault(nm, []).append(int(k))
    for nm, g in grid.items():
        # 入り・明けのセット
        for i in range(D):
            prev_in = (g[i - 1] == "入") if i > 0 else (1 in carry_by_name.get(nm, []))
            if (g[i] == "明") != prev_in:
                errs.append(f"{nm} {i+1}日 入り・明けがセットになっていない")
        # 夜勤の間隔
        ins = [-k + 1 for k in carry_by_name.get(nm, [])] + [i + 1 for i in range(D) if g[i] == "入"]
        ins.sort()
        for a, b in zip(ins, ins[1:]):
            if b - a < R["night_gap"]:
                errs.append(f"{nm} 夜勤の間隔が{b-a}日")
        if any(c == "入" for c in g) and skill[nm].get("夜勤") not in ("◎", "○"):
            errs.append(f"{nm} 夜勤スキルなしで夜勤")
        # 代休の数
        gen = 0
        for i, d in enumerate(days):
            if is_holiday(d) and g[i] in ("日I", "日透", "入", "明", "出"):
                gen += 1
        got = sum(1 for i, d in enumerate(days) if not is_holiday(d) and g[i] == "代")
        if gen != got:
            errs.append(f"{nm} 代休 発生{gen}日・付与{got}日")
        # 不在・出張の尊重
        for i in range(D):
            r = requests.get(nm, {}).get(str(i + 1), "")
            if r == REQ_ABSENT and g[i] != "−":
                errs.append(f"{nm} {i+1}日 不在なのに{g[i]}")
            if r == REQ_TRIP and g[i] != "出":
                errs.append(f"{nm} {i+1}日 出張なのに{g[i]}")
    return errs


# ============================================================
# 集計
# ============================================================
def person_stats(year, month, grid):
    days = month_days(year, month)
    out = {}
    for nm, g in grid.items():
        night = sum(1 for c in g if c == "入")
        holi = sum(1 for c in g if c in ("日I", "日透"))
        gen = sum(1 for i, d in enumerate(days) if is_holiday(d) and g[i] in ("日I", "日透", "入", "明", "出"))
        dakyu = sum(1 for c in g if c == "代")
        sup = sum(1 for c in g if c.endswith("*"))
        out[nm] = {"夜勤": night, "休日日勤": holi, "代休発生": gen, "代休": dakyu, "応援": sup}
    return out


def daily_counts(year, month, grid):
    days = month_days(year, month)
    rows = {k: [] for k in DEPTS}
    for i, d in enumerate(days):
        for k in DEPTS:
            if is_holiday(d):
                code = "日I" if k == "ICU" else ("日透" if k == "透析" else None)
                rows[k].append(sum(1 for g in grid.values() if g[i] == code) if code else "")
            else:
                rows[k].append(sum(1 for g in grid.values() if g[i].rstrip("*") == DEPT_SHORT[k]))
    return rows


# ============================================================
# Excel 出力
# ============================================================
COLORS = {
    "オ": "DCE9F7", "I": "DDEFD9", "カ": "E9E0F3", "透": "FFF3C8",
    "日I": "F8C77E", "日透": "F8C77E", "入": "FCE9B8", "明": "FCE9B8",
    "代": "D0D0D0", "休": "8EE5EE", "出": "FFFFFF", "−": "DCE3EE", "×": "BFBFBF",
}


def cell_color(code):
    if code in COLORS:
        return COLORS[code]
    return COLORS.get(code.rstrip("*"), "FFFFFF")


def to_excel(year, month, staff, grid):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    days = month_days(year, month)
    wb = Workbook()
    ws = wb.active
    ws.title = f"{year}年{month}月"
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")
    wk = "月火水木金土日"

    ws.cell(1, 1, f"臨床工学センター　{year}年{month}月　シフト表（shift2 app）").font = Font(bold=True, size=13)
    ws.cell(3, 1, "名前"); ws.cell(3, 2, "所属")
    for i, d in enumerate(days):
        c1 = ws.cell(3, 3 + i, d.day); c2 = ws.cell(4, 3 + i, wk[d.weekday()])
        for c in (c1, c2):
            c.alignment = center; c.border = border
            if is_holiday(d):
                c.fill = PatternFill("solid", fgColor="F4CCCC")
    stat_cols = ["夜勤", "休日日勤", "代休"]
    base = 3 + len(days)
    for j, h in enumerate(stat_cols):
        ws.cell(3, base + j, h).alignment = center

    stats = person_stats(year, month, grid)
    r = 5
    for k in DEPTS:
        for s in [s for s in staff if s["dept"] == k]:
            nm = s["name"]
            ws.cell(r, 1, nm).border = border
            ws.cell(r, 2, k).border = border
            for i, code in enumerate(grid[nm]):
                c = ws.cell(r, 3 + i, code)
                c.alignment = center; c.border = border
                c.fill = PatternFill("solid", fgColor=cell_color(code))
                if code.endswith("*"):
                    c.font = Font(italic=True, color="C00000")
            for j, h in enumerate(stat_cols):
                ws.cell(r, base + j, stats[nm][h]).alignment = center
            r += 1

    r += 1
    ws.cell(r, 1, "人数").font = Font(bold=True)
    cnt = daily_counts(year, month, grid)
    for k in DEPTS:
        r += 1
        ws.cell(r, 1, k)
        for i, v in enumerate(cnt[k]):
            c = ws.cell(r, 3 + i, v); c.alignment = center; c.border = border

    r += 2
    legend = ["オ/I/カ/透＝平日日勤の配置部門（赤斜体＊＝所属外への応援）",
              "日I＝休日ICU　日透＝休日透析　入＝夜勤入り　明＝夜勤明け",
              "代＝代休　休＝休み希望　出＝出張　−＝不在　×＝休日"]
    for t in legend:
        ws.cell(r, 1, t); r += 1

    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 6
    from openpyxl.utils import get_column_letter
    for i in range(len(days) + len(stat_cols)):
        ws.column_dimensions[get_column_letter(3 + i)].width = 4.6
    ws.freeze_panes = "C5"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


# ============================================================
# 技士長の表（PDF）を読み込んで、平日の部署配置だけを決める
# ============================================================
WORK_MARKS = {"○", "●", "早1", "早2", "遅1", "遅2", "遅3", "長日", "長残1", "長残2", "長残3"}
OFF_MARKS = {"×", "代", "年", "特", "病"}
COLORS.update({"年": "8EE5EE", "特": "8EE5EE", "病": "8EE5EE"})


def _norm(name):
    return "".join(str(name or "").split())


def _parse_boss_table(file_like, n, extra=0):
    """PDFの表から、1日〜n日（＋翌月の1日〜extra日）の記号を取り出す。"""
    import pdfplumber
    if hasattr(file_like, "seek"):
        file_like.seek(0)
    rows, rows_next, warnings = {}, {}, []
    with pdfplumber.open(file_like) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                head_idx = None
                for ri, r in enumerate(table):
                    cells = [str(c or "").strip() for c in r]
                    if "1" in cells and "2" in cells:
                        head_idx, head = ri, cells
                        break
                if head_idx is None:
                    continue
                start = head.index("1")
                cols = []
                for day in range(1, n + 1):
                    j = start + day - 1
                    if j < len(head) and head[j] == str(day):
                        cols.append(j)
                if len(cols) != n:
                    warnings.append(f"日付の列が{len(cols)}日分しか見つかりません（{n}日必要）。年月の選択を確認してください。")
                ncols = []
                if extra and cols:
                    for day in range(1, extra + 1):           # 月末の後ろに続く翌月の 1, 2, 3…
                        j = cols[-1] + day
                        if j < len(head) and head[j] == str(day):
                            ncols.append(j)
                for r in table[head_idx + 1:]:
                    name = str(r[0] or "").strip()
                    if not name or name in ("月火水木金土日",):
                        continue
                    syms = [str(r[j] or "").strip() if j < len(r) else "" for j in cols]
                    if sum(1 for s in syms if s) < n // 2:
                        continue
                    rows[name] = syms
                    if ncols:
                        rows_next[name] = [str(r[j] or "").strip() if j < len(r) else "" for j in ncols]
    return rows, rows_next, warnings


def parse_boss_pdf(file_like, year, month):
    """技士長のシフト表PDFから {名前: [記号,...]}（その月の日数分）を取り出す。"""
    rows, _, warnings = _parse_boss_table(file_like, len(month_days(year, month)))
    return rows, warnings


def parse_boss_pdf_next(file_like, year, month, extra=3):
    """12月の表に載っている翌月1日〜extra日の記号を取り出す（無ければ空の辞書）。"""
    _, rows_next, _ = _parse_boss_table(file_like, len(month_days(year, month)), extra)
    return rows_next


def assign_departments(year, month, staff, boss_rows, time_limit=20, rules=None, days=None):
    """勤務日はそのまま固定し、平日の配置部門と休日日勤（ICU/透析）だけを決める。
    days を渡すと、その日付だけを対象にする（12月の表の翌年1/1〜1/3など）。"""
    R = rules or RULES
    days = days or month_days(year, month)
    D = len(days)
    hol = [is_holiday(d) for d in days]
    dia = [needs_dialysis(d) for d in days]
    by_norm = {_norm(k): v for k, v in boss_rows.items()}
    names = [s["name"] for s in staff]
    missing = [nm for nm in names if _norm(nm) not in by_norm]
    extra = [k for k in boss_rows if _norm(k) not in {_norm(x) for x in names}]
    raw = {nm: by_norm.get(_norm(nm), [""] * D) for nm in names}

    def skill(p, key):
        return staff[p]["skills"].get(key, "")

    def can_weekday(p, k):
        s = skill(p, WEEKDAY_SKILL[k])
        return s in ("◎", "○") or staff[p]["dept"] == k

    def is_main(p, k):
        s = skill(p, WEEKDAY_SKILL[k])
        return s == "◎" or (staff[p]["dept"] == k and not s)

    m = cp_model.CpModel()
    obj, flags = [], []
    W, HI, HD = {}, {}, {}
    for p, nm in enumerate(names):
        for i in range(D):
            sym = raw[nm][i]
            if sym not in WORK_MARKS:
                continue
            if hol[i]:
                ok_i = skill(p, "休日ICU") in ("◎", "○")
                ok_d = dia[i] and skill(p, "休日透析") in ("◎", "○")
                if not ok_i and not ok_d:          # スキル表に無いが技士長の表では休日日勤
                    ok_i, ok_d = True, dia[i]
                    flags.append((f"{i+1}日：{nm}は休日ICU・休日透析のスキルなしで休日日勤", None))
                HI[p, i] = m.NewBoolVar("") if ok_i else m.NewConstant(0)
                HD[p, i] = m.NewBoolVar("") if ok_d else m.NewConstant(0)
                m.Add(HI[p, i] + HD[p, i] == 1)
            else:
                for k in DEPTS:
                    W[p, i, k] = m.NewBoolVar("") if can_weekday(p, k) else m.NewConstant(0)
                m.Add(sum(W[p, i, k] for k in DEPTS) == 1)
                for k in DEPTS:
                    if staff[p]["dept"] != k:
                        obj.append((W_SUPPORT, W[p, i, k]))
                    if skill(p, WEEKDAY_SKILL[k]) == "○":
                        obj.append((W_SUB, W[p, i, k]))

    def soft_ge(expr, need, w, msg):
        s = m.NewIntVar(0, 20, "")
        m.Add(expr + s >= need)
        obj.append((w, s))
        if msg:
            flags.append((msg, s))

    for i in range(D):
        if hol[i]:
            icu = sum(HI[p, i] for p in range(len(names)) if (p, i) in HI)
            d_ = sum(HD[p, i] for p in range(len(names)) if (p, i) in HD)
            soft_ge(icu, 1, W_HARD, f"{i+1}日：休日ICUがいない")
            ex = m.NewIntVar(0, 20, "")
            m.Add(icu - 1 <= ex)
            obj.append((W_HARD, ex))
            why = "休日透析に入れる人が足りないため" if dia[i] else "その日は休日透析がないため"
            flags.append((f"{i+1}日：休日ICUが2名以上になった（{why}。スキル表の休日透析か、技士長の表を確認）", ex))
            if dia[i]:
                soft_ge(d_, 2, W_HARD, f"{i+1}日：休日透析が2名そろわない")
                soft_ge(sum(HD[p, i] for p in range(len(names))
                            if (p, i) in HD and skill(p, "休日透析") == "◎"), 1, W_HARD, f"{i+1}日：休日透析に◎がいない")
            continue
        for k in DEPTS:
            tot = sum(W[p, i, k] for p in range(len(names)) if (p, i, k) in W)
            main = sum(W[p, i, k] for p in range(len(names)) if (p, i, k) in W and is_main(p, k))
            soft_ge(tot, R["min_hard"][k], W_HARD, f"{i+1}日：{k}が{R['min_hard'][k]}名に届かない")
            soft_ge(main, R["min_main"][k], W_HARD, f"{i+1}日：{k}の◎が{R['min_main'][k]}名に届かない")
            if R["target"][k] > R["min_hard"][k]:
                soft_ge(tot, R["target"][k], W_TARGET, None)

    m.Minimize(sum(c * v for c, v in obj))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    st = solver.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"ok": False, "status": solver.StatusName(st)}
    val = lambda x: x if isinstance(x, int) else solver.Value(x)

    grid = {}
    for p, nm in enumerate(names):
        row = []
        for i in range(D):
            sym = raw[nm][i]
            if (p, i) in HI:
                row.append("日I" if val(HI[p, i]) else "日透")
            elif sym in WORK_MARKS and not hol[i]:
                code = ""
                for k in DEPTS:
                    if val(W[p, i, k]):
                        code = DEPT_SHORT[k] + ("" if staff[p]["dept"] == k else "*")
                row.append(code)
            else:
                row.append(sym)
        grid[nm] = row

    shortages = [msg for msg, v in flags if v is None or val(v) > 0]
    worker_cnt = []
    for i in range(D):
        if not hol[i]:
            c = sum(1 for nm in names if raw[nm][i] in WORK_MARKS)
            worker_cnt.append((f"{days[i].month}/{days[i].day}", c))
    need_total = sum(R["min_hard"].values())
    short_days = [f"{d}（{c}名）" for d, c in worker_cnt if c < need_total]
    return {"ok": True, "status": solver.StatusName(st), "grid": grid, "shortages": shortages,
            "short_days": short_days, "need_total": need_total,
            "missing": missing, "extra": extra, "year": year, "month": month}
