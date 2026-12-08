# -*- coding: utf-8 -*-
"""
shift2_app.py  ―  臨床工学センター シフト自動作成アプリ（v0.4：ログインとスタッフ入力）

起動方法:
    Mac   … 「shift2を起動.command」をダブルクリック
    Cloud … Streamlit Cloud に置いた URL を開く

ログイン:
    スタッフ      … 名前と個人の暗証番号。自分の休み希望・当番不可・出張だけ入力できる（前月20日まで）
    主任・技士長  … 管理者パスワード（＝スキル表に登録されている人数。増減すると自動で変わる）。①〜⑤のすべての画面を使える

画面（主任・技士長）:
    ① スキル入力（暗証番号の設定も）② 休み希望・不在 ③ 自動作成 ④ 作成済のシフト表から作成 ⑤ 当番表の出力

データの保存先は shift2_store.py が自動で選びます
（Streamlit Cloud では GitHub のデータ用リポジトリ、パソコンでは shift2_data フォルダ）。
"""
import datetime as dt
import os
import tempfile

import pandas as pd
import streamlit as st

import shift2_core as core
import shift2_duty as duty_mod
import shift2_roster as roster_mod
import shift2_store as store
import shift2_export as export_mod

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = core.data_dir(BASE)
STAFF_KEY = "staff.json"
HIST_KEY = "history.json"
TEMPLATE_KEY = "当番表ひな形.xlsx"
ROSTER_KEY = "roster_config.json"
WK = "月火水木金土日"
LEGEND = ("オ/I/カ/透＝平日の配置部門（赤斜体＊＝応援）　日I＝休日ICU　日透＝休日透析　"
          "入・明＝夜勤　代＝代休　休＝休み希望　出＝出張　−＝不在　×＝休日\n" + duty_mod.MARK_LEGEND)

st.set_page_config(page_title="shift2 app", layout="wide")


def _secrets():
    """Streamlit の secrets（Cloud の設定）。パソコンで動かすときは None。"""
    try:
        return st.secrets if len(st.secrets.keys()) else None
    except Exception:
        return None


SECRETS = _secrets()
store.init(DATA, SECRETS)


# ------------------------------------------------------------
# 共通
# ------------------------------------------------------------
def load_staff():
    staff = store.load(STAFF_KEY, None)
    if staff is None:
        staff = core.initial_staff()
        duty_mod.ensure_duty_skills(staff)
        store.save(STAFF_KEY, staff)
    elif duty_mod.ensure_duty_skills(staff):     # 当番の列・時短の列を補う
        store.save(STAFF_KEY, staff)
    return staff


def result_key(y, m):
    return f"result_{y}_{m:02d}.json"


def day_labels(y, m):
    return [f"{d.day}{WK[d.weekday()]}" for d in core.month_days(y, m)]


def prev_month(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def month_result_source(y, m):
    """その月の保存済みの表のうち、新しいほうを返す（③の保存／④の結果）。
    戻り値：(結果, 見出し)。どちらもなければ (None, "")。
    前月末の夜勤・当番の引き継ぎと、12月の表の1/1〜1/3は、必ず同じ表から読む。"""
    cands = []
    a = store.load(result_key(y, m), None)
    if a and a.get("grid"):
        cands.append((a.get("at", ""), "③ 自動作成で保存した表", a))
    e = store.load(f"result_existing_{y}_{m:02d}.json", None)
    if e and e.get("grid"):
        cands.append((e.get("at", ""), "④ 作成済のシフト表から作成した表", e))
    if not cands:
        return None, ""
    cands.sort(key=lambda c: c[0], reverse=True)
    at, label, res = cands[0]
    return res, f"{label}（{at or '保存日時の記録なし'}）"


def carry_from_prev_result(y, m):
    """前月の表が保存されていれば、月末6日間の夜勤入りを引き継ぐ。"""
    py, pm = prev_month(y, m)
    res, _ = month_result_source(py, pm)
    carry = {}
    if not res:
        return carry
    n = len(core.month_days(py, pm))
    for nm, g in res["grid"].items():
        for k in range(1, 7):
            if n - k >= 0 and n - k < len(g) and g[n - k] == "入":
                carry[str(k)] = nm
    return carry


def carry_duty_from_prev(y, m):
    py, pm = prev_month(y, m)
    res, _ = month_result_source(py, pm)
    return duty_mod.carry_from_prev(res)


def style_grid(df):
    def color(v):
        if not isinstance(v, str) or v == "":
            return ""
        base = duty_mod.strip_marks(v)
        css = f"background-color: #{core.cell_color(base)}; text-align: center;"
        if base.endswith("*"):
            css += " color: #C00000; font-style: italic;"
        if base != v:
            css += " font-weight: bold;"
        return css
    return df.style.map(color)


def center_config(columns):
    """表の文字を中央揃えにする（古いStreamlitで未対応なら何もしない）。"""
    try:
        return {c: st.column_config.TextColumn(str(c), alignment="center") for c in columns}
    except TypeError:
        return None


def show_grid(year, month, staff, grid, duty=None):
    labels = day_labels(year, month)
    order = [s["name"] for k in core.DEPTS for s in staff if s["dept"] == k and s["name"] in grid]
    smap = {s["name"]: s for s in staff}
    rows = []
    for nm in order:
        row = list(grid[nm])
        if duty and nm in duty:
            row = [c + duty_mod.duty_mark(smap, nm, duty[nm][i]) for i, c in enumerate(row)]
        rows.append(row)
    df = pd.DataFrame(rows, index=order, columns=labels)
    dept_col = {s["name"]: s["dept"] for s in staff}
    df.insert(0, "所属", [dept_col[nm] for nm in order])
    st.dataframe(style_grid(df), width="stretch", height=820, column_config=center_config(df.columns))
    st.caption(LEGEND)

    cnt = core.daily_counts(year, month, grid)
    st.subheader("日ごとの人数")
    cdf = pd.DataFrame({k: [str(v) for v in vs] for k, vs in cnt.items()}, index=labels).T
    st.dataframe(cdf, width="stretch", column_config=center_config(cdf.columns))


def show_duty(year, month, duty, staff):
    labels = day_labels(year, month)
    st.subheader("当番表")
    smap = {s["name"]: s for s in staff}
    table = duty_mod.duty_table(year, month, duty)
    for lab in ("オペ①", "オペ②"):
        table[lab] = [duty_mod.duty_mark(smap, nm, "オペ") + nm if nm else "" for nm in table[lab]]
    df = pd.DataFrame(table, index=labels).T

    def color(v):
        return "background-color: #FFC7CE;" if v == "" else ""
    st.dataframe(df.style.map(color), width="stretch", column_config=center_config(df.columns))
    st.caption("赤＝当番が決まっていない日")



def show_counts(year, month, staff, grid, duty, history):
    """スタッフごとの回数（今月）と、年度の集計（別タブ）を表示する。③と④で共通。"""
    st.subheader("スタッフごとの回数")
    days = core.month_days(year, month)
    hol = [core.is_holiday(d) for d in days]
    ds = duty_mod.duty_stats(year, month, duty) if duty else {}
    rows = {}
    for nm in [s["name"] for s in staff if s["name"] in grid]:
        g = grid[nm]
        r = {
            "夜勤": sum(1 for c in g if c == "入"),
            "休日日勤": sum(1 for c in g if c in ("日I", "日透")),
            "代休": sum(1 for i, c in enumerate(g) if not hol[i] and c in ("代", "×")),
            "公休(土日祝)": sum(1 for i, c in enumerate(g) if hol[i] and c == "×"),
            "希望休": sum(1 for c in g if c in (core.REQ_OFF, "年", "特", "病")),
        }
        r["総休日数"] = r["公休(土日祝)"] + r["希望休"] + r["代休"]
        if duty:
            r["平日当番"] = ds.get(nm, {}).get("平日当番", 0)
            r["休日当番"] = ds.get(nm, {}).get("休日当番", 0)
            r["総当番"] = r["平日当番"] + r["休日当番"]
        rows[nm] = r
    sdf = pd.DataFrame(rows).T.astype(str)
    tab_m, tab_y = st.tabs(["今月の回数", "年度の集計（確定分）"])
    with tab_m:
        st.dataframe(sdf, width="stretch", column_config=center_config(sdf.columns))
    with tab_y:
        if not history:
            st.info("この年度に確定した月はまだありません。③の「確定して年度累積に加える」を押すと集計されます。")
        else:
            ydf = pd.DataFrame({nm: {
                "夜勤": h.get("night", 0), "休日日勤": h.get("holiday", 0),
                "平日当番": h.get("duty_wd", 0), "休日当番": h.get("duty_hol", 0),
                "総当番": h.get("duty_wd", 0) + h.get("duty_hol", 0), "確定した月数": h.get("months", 0),
            } for nm, h in history.items() if nm in grid}).T
            order = [s["name"] for s in staff if s["name"] in ydf.index]
            ydf = ydf.loc[order].astype(str)
            st.caption(f"{core.fiscal_year(year, month)}年度（4月〜）に確定した月の合計です。")
            st.dataframe(ydf, width="stretch", column_config=center_config(ydf.columns))



def show_unfilled_reasons(year, month, staff, grid, duty, requests, carry_duty):
    """当番が決まらなかった日について、候補者が入れなかった理由を出す"""
    items = duty_mod.explain_unfilled(year, month, staff, grid, duty, requests, carry_duty)
    if not items:
        return
    with st.expander(f"当番が決まらなかった理由（{len(items)}件）", expanded=True):
        for title, reasons in items:
            st.write(f"**{title}**")
            if not reasons:
                st.write("　この部門の当番に入れる人がスキル表にいません。")
            for nm, why in reasons:
                st.write(f"　・{nm}：{why}")


def show_rules(mode="auto"):
    """シフト・当番を決めるときに守っている条件の一覧（折りたたみ）。
    数字は shift2_core.RULES と shift2_duty.DUTY_NEED から読むので、ルールを変えると表示も変わる。"""
    R = core.RULES
    mh, mm, tg = R["min_hard"], R["min_main"], R["target"]
    gap, win = R["night_gap"], R["dakyu_window"]
    dn = duty_mod.DUTY_NEED

    with st.expander("このアプリが守っている条件（ルール一覧）"):
        st.caption("「絶対」＝必ず守る条件です。どうしても守れないときだけ破り、結果の下に一覧で表示します。"
                   "「できるだけ」＝絶対条件を守ったうえで、なるべく守る条件です。"
                   "スキル表の ◎＝メイン、○＝サブ（応援・補助）、空欄＝入れない、です。")
        tabs = ["シフト", "当番", "休み希望・組み直し"]
        if mode == "existing":
            tabs = ["④で決めること", "当番", "休み希望"]
        t1, t2, t3 = st.tabs(tabs)

        with t1:
            if mode == "existing":
                st.markdown(
                    "**④では、作成済のシフト表の勤務日・夜勤・休日日勤・休暇は動かしません。** 決めるのは次の3つだけです。\n"
                    "- 平日に○（日勤）の人を、どの部門に入れるか\n"
                    "- 休日日勤の人を、休日ICUと休日透析のどちらにするか\n"
                    "- 当番を誰にするか（「当番も乗せる」を選んだとき。条件は「当番」タブ）\n\n"
                    "**平日の部門配置**\n"
                    f"- 【絶対】オペ {mh['オペ']}名以上（うち◎ {mm['オペ']}名以上）、カテ {mh['カテ']}名以上（うち◎ {mm['カテ']}名以上）\n"
                    f"- 【絶対】ICU {mh['ICU']}名以上（うち◎ {mm['ICU']}名以上）、透析 {mh['透析']}名以上（うち◎ {mm['透析']}名以上）\n"
                    f"- 【できるだけ】ICU・透析も {tg['ICU']}名にそろえる\n"
                    "- 【できるだけ】所属部門で働く。足りないときだけ、その部門のスキルを持つ他部門の人が応援（表では＊）\n"
                    "- 【できるだけ】◎の人を優先し、○の人は必要なときだけ\n\n"
                    "**休日日勤**\n"
                    "- 【絶対】休日ICU 1名（休日ICUのスキルを持つ人）\n"
                    "- 【絶対】休日透析がある日は2名、うち休日透析◎が1名以上\n"
                    "- 休日ICUが2名以上になったときは警告を出します（スキル表の休日透析か、元の表を確認してください）\n\n"
                    "※ 作成済の表で人数が足りない日は、④では人を増やせないので、警告として表示します。"
                )
            else:
                st.markdown(
                    "**カレンダー**\n"
                    "- 土日・祝日（jpholiday）と、12/29〜1/3 を休日として扱う\n"
                    "- 休日透析がある日：土曜日と、日曜以外の祝日・年末年始（元日を除く）\n\n"
                    "**平日の部門配置**\n"
                    f"- 【絶対】オペ {mh['オペ']}名以上（うち◎ {mm['オペ']}名以上）、カテ {mh['カテ']}名以上（うち◎ {mm['カテ']}名以上）\n"
                    f"- 【絶対】ICU {mh['ICU']}名以上（うち◎ {mm['ICU']}名以上）、透析 {mh['透析']}名以上（うち◎ {mm['透析']}名以上）\n"
                    f"- 【できるだけ】ICU・透析も {tg['ICU']}名にそろえる\n"
                    "- 時短勤務の人も1名として数える。夜勤の入り・明けの人は、その日の人数に数えない\n"
                    "- 【できるだけ】所属部門で働く。足りないときだけ、その部門のスキルを持つ他部門の人が応援（表では＊）\n"
                    "- 【できるだけ】◎の人を優先し、○の人は必要なときだけ\n\n"
                    "**休日日勤**\n"
                    "- 【絶対】休日ICU 1名（休日ICUの◎か○の人）\n"
                    "- 【絶対】休日透析がある日は2名、うち休日透析◎が1名以上\n"
                    "- 【絶対】休日透析の2名のうち1名以上は、透析所属・休日透析◎・時短でない人（その日の透析当番を兼ねるため）\n\n"
                    "**夜勤**\n"
                    "- 【絶対】毎日1名（夜勤の◎か○の人。部門は問わない）\n"
                    "- 入りの翌日は必ず明け。入り・明けは休日日勤の前後に付いてもよい\n"
                    f"- 【絶対】入りから{gap}日以上あける（1日に入ったら、次は{gap + 1}日から）。前月末の入りも数える\n\n"
                    "**代休**\n"
                    "- 休日日勤・休日の入り・休日の明け・休日の出張は、それぞれ代休1日\n"
                    "- 【絶対】代休はその月の平日に、全部付ける（年末年始の勤務も対象）\n"
                    f"- 【できるだけ】代休は、もとの勤務の前後{win}日以内に付ける\n"
                    "- 代休を付けても、上の平日の最低人数は割らない\n\n"
                    "**公平さ（均等化）**\n"
                    "- 【できるだけ】夜勤と休日日勤の回数を、それぞれ別々にそろえる\n"
                    "- 回数が増えるほど重く数えるので、1人に偏りにくい。育休などで在籍日数が少ない人は、その分少なめ\n"
                    "- 年度（4月〜）の確定分の回数を見て、これまで多い人は少なめ、少ない人は多めにする"
                )

        with t2:
            st.markdown(
                "**人数**\n"
                f"- 【絶対】毎日（平日・休日とも）：オペ {dn['オペ']}名、ICU {dn['ICU']}名、カテ {dn['カテ']}名、透析 {dn['透析']}名\n"
                "- 【絶対】オペ当番の2名のうち、1名以上は当番オペ◎（サブ同士の組み合わせにしない）\n"
                "- 当番は時間外・夜間・休日のオンコール。当番では代休は発生しない\n\n"
                "**誰が入れるか**\n"
                "- 平日：その日、その部門に配置された所属の人（応援＊で入っている人は対象外）\n"
                "- 平日：当番○（サブ枠）の人は、その日どこで日勤していても入れる\n"
                "- 休日のオペ・カテ：その部門の所属で、その日休みの人が自宅待機。サブ枠の人も、休みなら入れる\n"
                "- 休日のICU：休日ICUの日勤者とは別の、その日休みの人\n"
                "- 休日透析がある日：休日透析の日勤者のうち1名\n"
                "- 日曜・元日の透析：その日休みの透析所属の人\n"
                "- スキル表の「当番○○」が◎か○の人だけ。所属部門で当番を持たない人は入らない\n\n"
                "**入れない日**\n"
                "- 【絶対】時短勤務の人は当番にしない\n"
                "- 【絶対】夜勤の入り・明けの日は当番にしない\n"
                "- 【絶対】休み希望・出張・不在・「当番不可」の日は当番にしない（「当番不可」の日も日勤・夜勤には入れる）\n"
                "- 【絶対】連日の当番にしない（前月末日の当番も見る）。1日に当番は1つまで\n\n"
                "**公平さ**\n"
                "- 【できるだけ】原則◎の人。◎の回数が平均を超えそうなときだけ○（サブ）を使う\n"
                "- 【できるだけ】中1日・中2日の当番は避ける（中1日を特に避ける）\n"
                "- 【できるだけ】月を前・中・後（1〜10日・11〜20日・21日〜）に分けて、回数をそろえる\n"
                "- 【できるだけ】平日の当番・休日の当番を、それぞれ全部門を通してそろえる。年度の確定分も見る\n\n"
                "当番が決まらない日があったときは、結果の下に「当番が決まらなかった理由」として、候補の人が入れなかった理由を表示します。"
            )

        with t3:
            if mode == "existing":
                st.markdown(
                    "- ②で入力した休み希望・出張・不在は、作成済の表の勤務を優先します（④では勤務日を動かさないため）\n"
                    "- 【絶対】②の「当番不可」の日は当番にしない。入ってしまったときは警告を出します\n"
                    "- 12月は、表に載っている翌年1/1〜1/3の部署配置と当番も決めます"
                )
            else:
                st.markdown(
                    "**休み希望・不在**\n"
                    "- 【できるだけ・最優先】休み希望（休）は通す。どうしても通せないときだけ勤務を入れ、結果に表示します（人の判断で調整）\n"
                    "- 【絶対】出張・不在（−）の日は勤務も当番も入れない。夜勤は、入りの日と明けの日の両方が空いているときだけ\n"
                    "- 「当番不可」の日は当番だけ外す（日勤・夜勤には入れる）\n\n"
                    "**組み直し（保存済みの表を元にする）**\n"
                    "- 【できるだけ】前の表からの変更を最小にする（夜勤・休日日勤・代休を特に動かさない）\n"
                    "- 「固定する日」までは、前の表のまま一切動かさない\n"
                    "- 1月は、12月の表で決めた1/1〜1/3をそのまま使う\n\n"
                    "**優先の順番（重い順）**\n"
                    "1. 絶対条件（人数・夜勤・代休・当番の人数など）\n"
                    "2. 休み希望を通す\n"
                    "3. 組み直しで前の表を動かさない\n"
                    "4. 夜勤・休日日勤・当番の回数をそろえる、連続を避ける\n"
                    "5. ICU・透析を4名に近づける、代休を近くに付ける、◎を優先する、応援を減らす"
                )


HEAD_DAYS = 3   # 12月の表に載せる翌年1月の日数


def head_days_of(year):
    return [dt.date(year + 1, 1, k + 1) for k in range(HEAD_DAYS)]


def head_from_result(r):
    """保存してある1月の表から、1/1〜1/3の分だけ取り出す"""
    h = {"grid": {nm: row[:HEAD_DAYS] for nm, row in r["grid"].items()}, "violations": []}
    if r.get("duty"):
        h["duty"] = {nm: row[:HEAD_DAYS] for nm, row in r["duty"].items()}
    return h


def make_next_head_auto(year, staff, grid, duty, history, tlim, with_duty):
    """③：12月の表のあとに、翌年1/1〜1/3のシフトと当番を決める。
    1月の表がもう保存してあればその1/1〜1/3を使い、なければ1月を仮に作ってその最初の3日を使う。"""
    saved_jan = store.load(result_key(year + 1, 1), None)
    if saved_jan and saved_jan.get("grid") and (saved_jan.get("duty") or not with_duty):
        h = head_from_result(saved_jan)
        h["from"] = "保存済みの1月の表"
        return h
    n = len(core.month_days(year, 12))
    carry = {}
    for nm, g in grid.items():
        for k in range(1, 7):
            if g[n - k] == "入":
                carry[str(k)] = nm
    cduty = [nm for nm, row in (duty or {}).items() if row and row[-1]]
    jreqs = store.load_requests(year + 1, 1)["requests"]
    t = max(20, tlim // 2)
    if with_duty:
        r = duty_mod.solve_with_duty(year + 1, 1, staff, jreqs, carry, history=history,
                                     time_limit=t, carry_duty=cduty)
    else:
        r = core.solve(year + 1, 1, staff, jreqs, carry, history=history, time_limit=t)
    if not r.get("ok"):
        return None
    h = head_from_result(r)
    h["violations"] = [v for v in r.get("violations", []) if v.split("日")[0] in [str(k + 1) for k in range(HEAD_DAYS)]]
    h["from"] = "1月を仮に作って決めた内容"
    return h


def make_next_head_fixed(year, staff, up, duty, hist, with_duty):
    """④：12月の作成済のシフト表に載っている翌年1/1〜1/3の勤務から、配置と当番を決める"""
    nxt = core.parse_boss_pdf_next(up, year, 12, HEAD_DAYS)
    if not nxt:
        return None
    hd = head_days_of(year)
    a2 = core.assign_departments(year + 1, 1, staff, nxt, days=hd)
    if not a2.get("ok"):
        return None
    h = {"grid": a2["grid"], "violations": list(a2.get("shortages", [])), "from": "作成済のシフト表の1/1〜1/3"}
    if with_duty:
        cduty = [nm for nm, row in (duty or {}).items() if row and row[-1]]
        d2 = duty_mod.assign_duty_fixed(year + 1, 1, staff, a2["grid"], hist, cduty,
                                        requests=store.load_requests(year + 1, 1)["requests"], days=hd)
        if d2.get("ok"):
            h["duty"] = d2["duty"]
            h["violations"] += d2["duty_violations"]
    return h


def show_next_head(year, staff, head):
    """12月の画面に、翌年1/1〜1/3のシフトと当番を出す"""
    if not head:
        return
    st.subheader(f"翌年1/1〜1/{HEAD_DAYS}（12月の表・当番表に載せます）")
    st.caption(f"元にしたもの：{head.get('from', '')}。1月の表を作るとき、この3日間はこの内容で固定されます。")
    hd = head_days_of(year)
    smap = {s["name"]: s for s in staff}
    rows = []
    order = [s["name"] for k in core.DEPTS for s in staff if s["dept"] == k and s["name"] in head["grid"]]
    for nm in order:
        row = []
        for i in range(HEAD_DAYS):
            c = head["grid"][nm][i] if i < len(head["grid"][nm]) else ""
            dk = (head.get("duty") or {}).get(nm, [""] * HEAD_DAYS)
            row.append(c + (duty_mod.duty_mark(smap, nm, dk[i]) if i < len(dk) and dk[i] else ""))
        rows.append(row)
    df = pd.DataFrame(rows, index=order, columns=[f"1/{d.day}{WK[d.weekday()]}" for d in hd])
    st.dataframe(style_grid(df), width="stretch", column_config=center_config(df.columns))
    for v in head.get("violations", []):
        st.write("・（1月）" + v)


def save_result(year, month, res):
    obj = {"year": year, "month": month, "grid": res["grid"],
           "violations": res.get("violations", []), "unmet": res.get("unmet", [])}
    if res.get("duty"):
        obj["duty"] = res["duty"]
    if res.get("next_head"):
        obj["next_head"] = res["next_head"]
    obj["at"] = store.now_jst().strftime("%Y/%m/%d %H:%M")
    store.save(result_key(year, month), obj)


def excel_bytes(year, month, staff, grid, duty=None):
    if duty:
        return duty_mod.to_excel_with_duty(year, month, staff, grid, duty)
    return core.to_excel(year, month, staff, grid)



# ------------------------------------------------------------
# ログイン
# ------------------------------------------------------------
def month_options():
    """スタッフが入力できる月：翌月と翌々月"""
    t = store.now_jst().date()
    y1, m1 = (t.year + (t.month // 12), t.month % 12 + 1)
    y2, m2 = (y1 + (m1 // 12), m1 % 12 + 1)
    return [(y1, m1), (y2, m2)]


def multi_pick(label, options, default, key, disabled=False):
    if hasattr(st, "pills"):
        v = st.pills(label, options, selection_mode="multi", default=default, key=key, disabled=disabled)
        return list(v or [])
    return st.multiselect(label, options, default=default, key=key, disabled=disabled)


def my_calendar(y, m, mine):
    """自分の入力をカレンダーの形で表示する"""
    days = core.month_days(y, m)
    first_wd = days[0].weekday()
    weeks, row = [], [""] * first_wd
    for d in days:
        code = mine.get(str(d.day), "")
        row.append(f"{d.day}" + (f" {code}" if code else ""))
        if len(row) == 7:
            weeks.append(row)
            row = []
    if row:
        weeks.append(row + [""] * (7 - len(row)))
    df = pd.DataFrame(weeks, columns=list(WK))
    colors = {"休": "#8EE5EE", "当": "#FFE699", "出": "#D9D9D9", "−": "#DCE3EE"}

    def color(v):
        if not isinstance(v, str) or " " not in v:
            return ""
        return f"background-color: {colors.get(v.split(' ')[1], '')}; font-weight: bold;"
    st.dataframe(df.style.map(color), hide_index=True, width="stretch",
                 column_config=center_config(df.columns))
    st.caption("休＝休み希望　当＝当番不可　出＝出張　−＝不在（主任・技士長が入力）")


def staff_page(name):
    st.title("休み希望の入力")
    c1, c2 = st.columns([3, 1])
    c1.write(f"**{name}** さん")
    if c2.button("ログアウト"):
        st.session_state.role = None
        st.session_state.user = None
        st.rerun()

    opts_m = month_options()
    label = st.radio("対象の月", [f"{y}年{m}月" for y, m in opts_m], horizontal=True)
    y, m = opts_m[[f"{y}年{m}月" for y, m in opts_m].index(label)]
    dl = store.deadline_for(y, m)
    open_ = store.is_open(y, m)
    if open_:
        st.info(f"締め切り：{dl.month}月{dl.day}日 23:59（受付中）。締め切りまでは何度でも直せます。")
    else:
        st.warning(f"締め切り（{dl.month}月{dl.day}日）を過ぎました。変更したいときは主任・技士長に伝えてください。")

    request_editor(name, y, m, open_, "s")


def request_editor(name, y, m, editable, key, admin=False):
    """休み希望・当番不可・出張を日付のタップで入力する（スタッフ本人／管理者の代行で共通）"""
    mine = store.load_requests(y, m)["requests"].get(name, {})
    days = core.month_days(y, m)
    opts = [f"{d.day}({WK[d.weekday()]})" for d in days]

    def pre(code):
        return [opts[int(k) - 1] for k, v in mine.items() if v == code and 1 <= int(k) <= len(days)]

    st.write("日付をタップして選び、最後に「保存」を押してください。")
    sel_off = multi_pick("休み希望の日", opts, pre(core.REQ_OFF), f"{key}_off_{name}_{y}_{m}", disabled=not editable)
    sel_ng = multi_pick("当番に入れない日（日勤はできる日）", opts, pre(core.REQ_DUTY_NG),
                        f"{key}_ng_{name}_{y}_{m}", disabled=not editable)
    sel_trip = multi_pick("出張の日", opts, pre(core.REQ_TRIP), f"{key}_trip_{name}_{y}_{m}", disabled=not editable)

    dup = sorted(set(sel_off) & set(sel_ng) | set(sel_off) & set(sel_trip) | set(sel_ng) & set(sel_trip),
                 key=opts.index)
    if dup:
        st.error("同じ日が2つ以上の欄で選ばれています：" + "、".join(dup))
    if editable and st.button("保存", type="primary", disabled=bool(dup), key=f"{key}_save_{name}_{y}_{m}"):
        new = {k: v for k, v in mine.items() if v == core.REQ_ABSENT}      # 不在（管理者入力）は残す
        for lab in sel_off:
            new[str(opts.index(lab) + 1)] = core.REQ_OFF
        for lab in sel_ng:
            new[str(opts.index(lab) + 1)] = core.REQ_DUTY_NG
        for lab in sel_trip:
            new[str(opts.index(lab) + 1)] = core.REQ_TRIP
        if admin or store.is_open(y, m):
            store.save_request_person(y, m, name, new)
            st.success("保存しました。" + ("（管理者による代行入力）" if admin else ""))
            mine = new
            st.session_state.pop("req_df", None)          # ②の表も新しい内容で出し直す
        else:
            st.error("保存する前に締め切りを過ぎました。主任・技士長に伝えてください。")

    st.subheader(f"{y}年{m}月の入力内容")
    my_calendar(y, m, mine)


if "role" not in st.session_state:
    st.session_state.role = None
    st.session_state.user = None

if st.session_state.role is None:
    st.title("臨床工学センター　シフト")
    tab_s, tab_a = st.tabs(["スタッフ（休み希望の入力）", "主任・技士長"])
    with tab_s:
        login_names = [s["name"] for s in load_staff()]
        who = st.selectbox("名前", login_names, index=None, placeholder="名前を選んでください")
        pin = st.text_input("暗証番号", type="password", key="pin_in")
        if st.button("ログイン", type="primary", key="login_staff"):
            if who and not store.has_pin(who):
                st.error("暗証番号がまだ設定されていません。主任・技士長に設定してもらってください。")
            elif who and store.check_pin(who, pin):
                st.session_state.role = "staff"
                st.session_state.user = who
                st.rerun()
            else:
                st.error("名前か暗証番号が違います。")
    with tab_a:
        if False and not store.admin_is_set(SECRETS):     # 人数パスワードを使うので初回設定は不要
            if store.is_cloud():
                st.error("管理者パスワードが設定されていません。Streamlit Cloud の Secrets に admin_password を設定してください。")
            else:
                st.info("はじめに、主任・技士長用の管理者パスワードを決めてください。")
                p1 = st.text_input("新しい管理者パスワード", type="password")
                p2 = st.text_input("もう一度", type="password")
                if st.button("設定する"):
                    if len(p1) < 6:
                        st.error("6文字以上にしてください。")
                    elif p1 != p2:
                        st.error("2回の入力が違います。")
                    else:
                        store.set_admin(p1)
                        st.success("設定しました。ログインしてください。")
                        st.rerun()
        else:
            apw = st.text_input("管理者パスワード", type="password", key="admin_in")
            if st.button("ログイン", type="primary", key="login_admin"):
                # 管理者パスワード＝スキル表の人数（人が増減すると自動で変わる）。全角数字も受け付ける
                typed = apw.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
                if typed == str(len(load_staff())) or store.check_admin(apw, SECRETS):
                    st.session_state.role = "admin"
                    st.session_state.user = "管理者"
                    st.rerun()
                else:
                    st.error("パスワードが違います。")
    st.caption(f"データの保存先：{store.backend_name()}")
    st.stop()

if st.session_state.role == "staff":
    staff_page(st.session_state.user)
    st.stop()

# ------------------------------------------------------------
# サイドバー
# ------------------------------------------------------------
st.sidebar.title("shift2 app")
if st.sidebar.button("ログアウト"):
    st.session_state.role = None
    st.session_state.user = None
    st.rerun()
st.sidebar.caption(f"主任・技士長としてログイン中／保存先：{store.backend_name()}")
if store.is_cloud():
    with st.sidebar.expander("パソコンのデータを移す"):
        st.write("Mac の shift2 フォルダの中の shift2_data フォルダを開き、中のファイル"
                 "（staff.json、result_….json、history.json、当番表ひな形.xlsx など）を、"
                 "下の枠にまとめてドラッグしてください。最初に1回だけ使います。")
        ups = st.file_uploader("shift2_data のファイル", type=["json", "xlsx"],
                               accept_multiple_files=True, key="migrate_up")
        if ups and st.button("クラウドへ移す"):
            moved = store.migrate_items([(u.name, u.getvalue()) for u in ups])
            st.success(f"{len(moved)}件を移しました：" + "、".join(moved))
page = st.sidebar.radio("画面", ["① スキル入力", "② 休み希望・不在", "③ 自動作成", "④ 作成済のシフト表から作成",
                                "⑤ 当番表の出力"])
today = dt.date.today()
default_y, default_m = (today.year + (today.month // 12), today.month % 12 + 1)
year = st.sidebar.number_input("年", 2025, 2035, default_y)
month = st.sidebar.selectbox("月", list(range(1, 13)), index=default_m - 1)
st.sidebar.caption(f"対象：{year}年{month}月（年度 {core.fiscal_year(year, month)}）")

staff = load_staff()
names = [s["name"] for s in staff]


# ------------------------------------------------------------
# ① スキル入力
# ------------------------------------------------------------
if page == "① スキル入力":
    st.header("① スキル入力")
    st.write("◎＝メイン　○＝サブ（応援できる）　空欄＝入れない。セルをクリックして選びます。")
    st.info("初期値は12月の表からの推測です。平日の所属外の部門は仮にすべて○にしてあるので、実態に合わせて直してください。\n\n"
            "「当番〇〇」の列は当番（オンコール）に入れるかどうかです。日勤の応援（平日〇〇）とは別に設定します。"
            "時短にチェックした人は当番に入りません。")

    rows = []
    for s in staff:
        row = {"名前": s["name"], "表示名": roster_mod.short_name(s), "所属": s["dept"], "時短": core.is_jitan(s)}
        for k in core.SKILLS + duty_mod.DUTY_SKILLS:
            row[k] = s["skills"].get(k, "")
        rows.append(row)
    df = pd.DataFrame(rows)

    cfg = {"名前": st.column_config.TextColumn("名前", required=True),
           "所属": st.column_config.SelectboxColumn("所属", options=core.DEPTS, required=True),
           "表示名": st.column_config.TextColumn("表示名", help="当番表に出す名前（苗字。同じ苗字は 佐藤晃 のように）", width="small"),
           "時短": st.column_config.CheckboxColumn("時短", width="small")}
    for k in core.SKILLS + duty_mod.DUTY_SKILLS:
        cfg[k] = st.column_config.SelectboxColumn(k, options=core.SKILL_VALUES, width="small")
    edited = st.data_editor(df, column_config=cfg, num_rows="dynamic",
                            width="stretch", hide_index=True, height=820)

    if st.button("スキル表を保存", type="primary"):
        new = []
        for _, r in edited.iterrows():
            if not isinstance(r["名前"], str) or not r["名前"].strip():
                continue
            new.append({"name": r["名前"].strip(), "dept": r["所属"], "jitan": bool(r["時短"]),
                        "short": (r["表示名"].strip() if isinstance(r["表示名"], str) and r["表示名"].strip() else ""),
                        "skills": {k: (r[k] if isinstance(r[k], str) else "")
                                   for k in core.SKILLS + duty_mod.DUTY_SKILLS}})
        store.save(STAFF_KEY, new)
        st.success(f"{len(new)}名分を保存しました。")

    with st.expander("部門ごとの人数の確認"):
        for k in core.DEPTS:
            mains = [s["name"] for s in staff if s["skills"].get(core.WEEKDAY_SKILL[k]) == "◎"]
            subs = [s["name"] for s in staff if s["skills"].get(core.WEEKDAY_SKILL[k]) == "○"]
            dm = [s["name"] for s in staff if s["skills"].get(duty_mod.DUTY_SKILL[k]) == "◎" and not core.is_jitan(s)]
            ds = [s["name"] for s in staff if s["skills"].get(duty_mod.DUTY_SKILL[k]) == "○" and not core.is_jitan(s)]
            st.write(f"**{k}**　平日：◎{len(mains)}名（{'、'.join(mains)}）・○{len(subs)}名　／　"
                     f"当番：◎{len(dm)}名（{'、'.join(dm)}）・○{len(ds)}名（{'、'.join(ds)}）")



    st.subheader("スタッフの暗証番号")
    st.write("スタッフが休み希望を入力するときの暗証番号です。設定した番号は本人に直接伝えてください"
             "（保存するときは元に戻せない形に変えるので、あとから見ることはできません）。")
    pc1, pc2, pc3, pc4 = st.columns([2, 2, 1, 1])
    pin_who = pc1.selectbox("スタッフ", names, key="pin_who")
    new_pin = pc2.text_input("新しい暗証番号（4桁以上）", type="password", key="pin_new")
    if pc3.button("設定", key="pin_set"):
        if len(new_pin) < 4:
            st.error("4桁以上にしてください。")
        else:
            store.set_pin(pin_who, new_pin)
            st.success(f"{pin_who} さんの暗証番号を設定しました。")
    if pc4.button("解除", key="pin_clear"):
        store.clear_pin(pin_who)
        st.success(f"{pin_who} さんの暗証番号を解除しました。")
    st.caption("設定済み：" + ("、".join(nm for nm in names if store.has_pin(nm)) or "なし")
               + "　／　未設定：" + ("、".join(nm for nm in names if not store.has_pin(nm)) or "なし"))

# ------------------------------------------------------------
# ② 休み希望・不在
# ------------------------------------------------------------
elif page == "② 休み希望・不在":
    st.header(f"② 休み希望・不在（{year}年{month}月）")
    st.write("休＝休み希望　当＝当番不可（日勤はする）　出＝出張　−＝不在（育休・産休など）。セルをクリックして選びます。"
             "スタッフが自分で入力した分も、ここに表示されます。")

    days = core.month_days(year, month)
    labels = day_labels(year, month)
    saved = store.load_requests(year, month)
    reqs = saved.get("requests", {})

    if st.button("スタッフの最新の入力を読み込む"):
        st.session_state.pop("req_df", None)
    if "req_df" not in st.session_state or st.session_state.get("req_key") != (year, month):
        data = {lab: [reqs.get(nm, {}).get(str(i + 1), "") for nm in names] for i, lab in enumerate(labels)}
        st.session_state.req_df = pd.DataFrame(data, index=names)
        st.session_state.req_key = (year, month)
        st.session_state.req_before = {nm: dict(v) for nm, v in reqs.items()}
    entered = [nm for nm in names if reqs.get(nm)]
    dl = store.deadline_for(year, month)
    st.caption(f"スタッフの締め切り：{dl.month}月{dl.day}日（{'受付中' if store.is_open(year, month) else '締め切り済み'}）"
               f"　入力あり：{len(entered)}名／{len(names)}名")

    with st.expander("締め切りの変更（ロックを外す）・スタッフの代行入力"):
        st.write("**締め切りの変更**　締め切りを過ぎた月でも、日付を延ばすとスタッフが自分で入力し直せるようになります。")
        dc1, dc2, dc3 = st.columns([2, 1, 1])
        new_dl = dc1.date_input("新しい締め切り（この日の23:59まで）", value=dl.date(), key=f"dl_{year}_{month}")
        if dc2.button("この締め切りにする"):
            store.set_deadline(year, month, new_dl)
            st.success(f"締め切りを{new_dl.month}月{new_dl.day}日にしました。")
            st.rerun()
        d0 = store.deadline_default(year, month)
        if dc3.button(f"元に戻す（{d0.month}/{d0.day}）"):
            store.set_deadline(year, month, None)
            st.rerun()
        st.divider()
        st.write("**代行入力**　スタッフの画面と同じ形で、選んだ人の休み希望・当番不可・出張を入力します（締め切りに関係なく保存できます）。")
        proxy = st.selectbox("スタッフ", names, index=None, placeholder="名前を選んでください", key=f"proxy_{year}_{month}")
        if proxy:
            request_editor(proxy, year, month, True, "adm", admin=True)

    with st.expander("期間でまとめて入力（育休・産休・連休など）"):
        c1, c2, c3, c4 = st.columns(4)
        who = c1.selectbox("スタッフ", names)
        kind = c2.selectbox("種類", [core.REQ_ABSENT, core.REQ_OFF, core.REQ_DUTY_NG, core.REQ_TRIP, "（消去）"])
        d_from = c3.number_input("開始日", 1, len(days), 1)
        d_to = c4.number_input("終了日", 1, len(days), len(days))
        if st.button("この期間に入力"):
            for i in range(int(d_from) - 1, int(d_to)):
                st.session_state.req_df.loc[who, labels[i]] = "" if kind == "（消去）" else kind
            st.rerun()

    cfg = {lab: st.column_config.SelectboxColumn(lab, options=core.REQ_CODES, width=38) for lab in labels}
    edited = st.data_editor(st.session_state.req_df, column_config=cfg, width="stretch", height=820)

    st.subheader("前月末の夜勤入り（月をまたぐ夜勤と、7日間隔の確認に使います）")
    carry = saved.get("carry")
    auto = carry_from_prev_result(year, month)
    py, pm = prev_month(year, month)
    src_prev, src_label = month_result_source(py, pm)
    if src_prev is not None:
        if carry is not None and carry != auto:
            st.warning(f"保存されていた前月末の夜勤入りが、前月の表（{src_label}）と違っていたので、"
                       "前月の表のほうを表示しています。よければ「休み希望・不在を保存」を押してください。")
        carry = auto
        st.caption(f"前月の表（{src_label}）から読み込みました。")
    elif carry is None:
        carry = {}
    pdays = core.month_days(py, pm)
    cols = st.columns(6)
    new_carry = {}
    for j, k in enumerate(range(6, 0, -1)):
        d = pdays[-k]
        opts = [""] + names
        cur = carry.get(str(k), "")
        sel = cols[j].selectbox(f"{d.month}/{d.day}({WK[d.weekday()]})", opts,
                                index=opts.index(cur) if cur in opts else 0, key=f"carry{k}")
        if sel:
            new_carry[str(k)] = sel

    if st.button("休み希望・不在を保存", type="primary"):
        out = {}
        for nm in edited.index:
            for i, lab in enumerate(labels):
                v = edited.loc[nm, lab]
                if isinstance(v, str) and v:
                    out.setdefault(nm, {})[str(i + 1)] = v
        store.save_requests_all(year, month, out, new_carry, names, before=st.session_state.get("req_before"))
        st.session_state.req_df = edited
        st.session_state.req_before = {nm: dict(v) for nm, v in out.items()}
        st.success("保存しました。")


# ------------------------------------------------------------
# ③ 自動作成
# ------------------------------------------------------------
elif page == "③ 自動作成":
    st.header(f"③ 自動作成（{year}年{month}月）")
    show_rules("auto")
    saved = store.load_requests(year, month)
    reqs = saved.get("requests", {})
    carry = saved.get("carry")
    ppy, ppm = prev_month(year, month)
    prev_src, prev_label = month_result_source(ppy, ppm)
    if prev_src is not None or carry is None:
        carry = carry_from_prev_result(year, month)     # 前月の表があれば、それを正とする
    carry_duty = carry_duty_from_prev(year, month)
    prev = store.load(result_key(year, month), None)

    hist_all = store.load(HIST_KEY, {})
    fy = str(core.fiscal_year(year, month))
    fy_hist = hist_all.get(fy, {"confirmed": [], "staff": {}})
    this_key = f"{year}-{month:02d}"
    history = fy_hist["staff"]
    if this_key in fy_hist["confirmed"]:
        st.caption("この月はすでに年度累積に加えてあります（再作成時は、この月の分を除いて均等化します）。")
        old = store.load(result_key(year, month), None)
        if old:
            so = core.person_stats(year, month, old["grid"])
            sd = duty_mod.duty_stats(year, month, old["duty"]) if old.get("duty") else {}
            history = {nm: {"night": v.get("night", 0) - so.get(nm, {}).get("夜勤", 0),
                            "holiday": v.get("holiday", 0) - so.get(nm, {}).get("休日日勤", 0),
                            "duty_wd": v.get("duty_wd", 0) - sd.get(nm, {}).get("平日当番", 0),
                            "duty_hol": v.get("duty_hol", 0) - sd.get(nm, {}).get("休日当番", 0),
                            "months": v.get("months", 0) - 1} for nm, v in history.items()}

    c1, c2, c3, c4 = st.columns(4)
    with_duty = c1.checkbox("当番も一緒に作る", value=True)
    tlim = c2.slider("計算時間の上限（秒）", 10, 180, 60 if with_duty else 30)
    mode = c3.radio("作り方", ["新しく作る", "保存済みの表を元に組み直す（変更を最小に）"],
                    disabled=prev is None)
    lock = c4.number_input("この日までは固定（0＝固定しない）", 0, 31, 0,
                           disabled=prev is None or mode == "新しく作る")
    if prev_src is not None:
        st.caption(f"前月末の夜勤・当番は、前月の表（{prev_label}）から引き継ぎます。")
    if carry_duty:
        st.caption("前月末日の当番：" + "、".join(carry_duty) + "（1日は当番にしません）")
    with_head = False
    if month == 12:
        with_head = st.checkbox(f"翌年1/1〜1/{HEAD_DAYS}のシフトと当番も作る（12月の表・当番表に載せます）", value=True)
    dec_head = None
    if month == 1:
        # 前月末の引き継ぎと同じ12月の表から、1/1〜1/3を読む（別々の表から読むと食い違うため）
        dec_head = (prev_src or {}).get("next_head")
        if not dec_head:
            st.warning(f"12月の表（{prev_label or 'なし'}）に1/1〜1/{HEAD_DAYS}が入っていません。"
                       f"1/1〜1/{HEAD_DAYS}は固定せずに作ります。12月の表と合わせたいときは、"
                       "12月をもう一度作成（④なら読み込み直し）してください。")
        if dec_head and mode == "新しく作る":
            st.info(f"1/1〜1/{HEAD_DAYS}は、12月の表で決めた内容に固定して作ります。")

    if st.button("シフトを作成", type="primary"):
        use_prev = prev["grid"] if (prev and mode != "新しく作る") else None
        prev_duty = prev.get("duty") if (prev and mode != "新しく作る") else None
        if dec_head and use_prev is None:                 # 1月：1/1〜1/3を12月の表のとおりに固定
            use_prev = dec_head["grid"]
            prev_duty = dec_head.get("duty")
            lock = HEAD_DAYS
        with st.spinner("計算中…（当番ありは1分ほどかかります）"):
            if with_duty:
                res = duty_mod.solve_with_duty(year, month, staff, reqs, carry, prev_grid=use_prev,
                                               lock_until=int(lock) if use_prev else 0,
                                               history=history, time_limit=tlim,
                                               carry_duty=carry_duty, prev_duty=prev_duty)
            else:
                res = core.solve(year, month, staff, reqs, carry, prev_grid=use_prev,
                                 lock_until=int(lock) if use_prev else 0,
                                 history=history, time_limit=tlim)
        if not res["ok"]:
            st.error(f"表を作れませんでした（{res['status']}）。スキル表・休み希望の入力を見直してください。")
        else:
            if with_head:
                with st.spinner(f"翌年1/1〜1/{HEAD_DAYS}を作っています…"):
                    res["next_head"] = make_next_head_auto(year, staff, res["grid"], res.get("duty"),
                                                           history, tlim, with_duty)
            st.session_state.result = res

    res = st.session_state.get("result")
    if res and (res["year"], res["month"]) != (year, month):
        res = None
    if res is None and prev:
        res = prev
        st.caption("保存済みの表を表示しています。")

    if res:
        grid = res["grid"]
        duty = res.get("duty")

        errs = core.check_grid(year, month, staff, grid, reqs, carry)
        if duty:
            errs += duty_mod.check_duty(year, month, staff, grid, duty, carry_duty, reqs)
        if res.get("violations") or errs:
            st.error("守れなかった絶対条件があります。")
            for v in res.get("violations", []):
                st.write("・" + v)
            for v in errs:
                st.write("・（チェック）" + v)
        else:
            st.success("絶対条件はすべて守れています。" + ("（当番を含む）" if duty else ""))
        if res.get("unmet"):
            st.warning("通せなかった休み希望（人が調整してください）：" + "、".join(res["unmet"]))
        if duty:
            show_unfilled_reasons(year, month, staff, grid, duty, reqs, carry_duty)

        show_grid(year, month, staff, grid, duty)
        if duty:
            show_duty(year, month, duty, staff)
        if month == 12:
            show_next_head(year, staff, res.get("next_head"))

        stats = core.person_stats(year, month, grid)
        show_counts(year, month, staff, grid, duty, history)

        b1, b2, b3 = st.columns(3)
        if b1.button("この表を保存"):
            save_result(year, month, res)
            st.success("保存しました。組み直しのときはこの表が基準になります。")
        b2.download_button("Excelで出力（アプリの形式）", excel_bytes(year, month, staff, grid, duty),
                           file_name=f"shift_{year}_{month:02d}.xlsx")
        if b3.button("確定して年度累積に加える"):
            save_result(year, month, res)
            ds = duty_mod.duty_stats(year, month, duty) if duty else {}
            new_staff = {}
            for nm in set(list(history.keys()) + list(stats.keys())):
                b = history.get(nm, {"night": 0, "holiday": 0, "duty_wd": 0, "duty_hol": 0, "months": 0})
                s = stats.get(nm)
                if s is None:
                    new_staff[nm] = b
                    continue
                absent_all = all(c == "−" for c in grid[nm])
                new_staff[nm] = {"night": b.get("night", 0) + s["夜勤"],
                                 "holiday": b.get("holiday", 0) + s["休日日勤"],
                                 "duty_wd": b.get("duty_wd", 0) + ds.get(nm, {}).get("平日当番", 0),
                                 "duty_hol": b.get("duty_hol", 0) + ds.get(nm, {}).get("休日当番", 0),
                                 "months": b.get("months", 0) + (0 if absent_all else 1)}
            confirmed = set(fy_hist["confirmed"]) | {this_key}
            hist_all[fy] = {"confirmed": sorted(confirmed), "staff": new_staff}
            store.save(HIST_KEY, hist_all)
            st.success(f"{fy}年度の累積に加えました。")


        st.subheader("従来の形式のシフト表（配布用）")
        st.caption("○＝日勤、×＝休み・代休、休み希望は「年」で書きます。入・明は黄色、×はグレー、不在（−）は薄い青です。"
                   "「配布版として記録」をしておくと、その後に組み直したとき、変わった所が水色になります。")
        notes_key = f"notes_{year}_{month:02d}.json"
        rel_key = f"released_{year}_{month:02d}.json"
        notes = store.load(notes_key, None) or export_mod.default_notes(staff)
        ndf = pd.DataFrame({"備考": [notes.get(s["name"], "") for s in staff]}, index=[s["name"] for s in staff])
        with st.expander("備考欄（育休・時短勤務など）"):
            ned = st.data_editor(ndf, width="stretch", key=f"notes_ed_{year}_{month}")
            if st.button("備考を保存"):
                store.save(notes_key, {nm: (v if isinstance(v, str) else "") for nm, v in ned["備考"].items()})
                st.success("保存しました。")
            notes = {nm: (v if isinstance(v, str) else "") for nm, v in ned["備考"].items()}
        released = store.load(rel_key, None)
        mark = st.checkbox("前回配布した表から変わった所を水色にする", value=bool(released), disabled=not released)
        if released:
            st.caption(f"前回の配布版：{released.get('at', '')}")
        e1, e2 = st.columns(2)
        e1.download_button("従来の形式のExcelをダウンロード",
                           export_mod.to_boss_excel(year, month, staff, grid, notes,
                                                    released["symbols"] if (released and mark) else None,
                                                    next_head=res.get("next_head") if month == 12 else None),
                           file_name=f"シフト表_{year}_{month:02d}.xlsx", type="primary")
        if e2.button("この表を配布版として記録"):
            store.save(rel_key, {"symbols": export_mod.symbols_grid(grid),
                                 "at": store.now_jst().strftime("%Y/%m/%d %H:%M")})
            st.success("記録しました。これから組み直すと、この表から変わった所が水色になります。")


# ------------------------------------------------------------
# ④ 作成済のシフト表から作成
# ------------------------------------------------------------
elif page == "④ 作成済のシフト表から作成":
    st.header(f"④ 作成済のシフト表から作成（{year}年{month}月）")
    st.write("作成済のシフト表（PDF）を読み込み、勤務日・夜勤・休日日勤・休暇はそのまま、"
             "平日の○の人をどの部門に入れるか、休日日勤をICU・透析のどちらにするか、当番を誰にするかを決めます。")
    st.caption("サイドバーの年月を、PDFの月に合わせてください。翌月の列（1/1〜1/3など）は読み飛ばします。")
    show_rules("existing")

    up = st.file_uploader("作成済のシフト表（PDF）", type=["pdf"])
    if up is not None:
        rows, warns = core.parse_boss_pdf(up, year, month)
        for w in warns:
            st.warning(w)
        if not rows:
            st.error("表を読み取れませんでした。")
        else:
            labels = day_labels(year, month)
            with st.expander(f"読み取った内容（{len(rows)}名）"):
                st.dataframe(pd.DataFrame(rows, index=labels).T, width="stretch")

            with_duty = st.checkbox("当番も乗せる", value=True, key="boss_duty")
            if st.button("部署配置を作る", type="primary"):
                with st.spinner("計算中…"):
                    res = core.assign_departments(year, month, staff, rows)
                    if res.get("ok") and with_duty:
                        hist = store.load(HIST_KEY, {}).get(str(core.fiscal_year(year, month)), {}).get("staff", {})
                        boss_reqs = store.load_requests(year, month)["requests"]
                        d = duty_mod.assign_duty_fixed(year, month, staff, res["grid"], hist,
                                                       carry_duty_from_prev(year, month), requests=boss_reqs)
                        if d.get("ok"):
                            res["duty"] = d["duty"]
                            res["duty_violations"] = d["duty_violations"]
                            # 計算とは別に、表だけを見て当番のルールを確かめる（当番不可など）
                            res["duty_check"] = [e for e in duty_mod.check_duty(
                                year, month, staff, res["grid"], d["duty"],
                                carry_duty_from_prev(year, month), boss_reqs) if "必要" not in e]
                    if res.get("ok") and month == 12:
                        hist12 = store.load(HIST_KEY, {}).get(str(core.fiscal_year(year, month)), {}).get("staff", {})
                        res["next_head"] = make_next_head_fixed(year, staff, up, res.get("duty"), hist12, with_duty)
                    st.session_state.boss = res
                    if res.get("ok"):
                        store.save(f"result_existing_{year}_{month:02d}.json",
                                   {"year": year, "month": month, "grid": res["grid"],
                                    "duty": res.get("duty"), "next_head": res.get("next_head"),
                                    "at": store.now_jst().strftime("%Y/%m/%d %H:%M")})
                        st.session_state.boss_saved = True

            res = st.session_state.get("boss")
            if res and res.get("ok") and (res["year"], res["month"]) == (year, month):
                if res["missing"]:
                    st.warning("PDFに見つからないスタッフ：" + "、".join(res["missing"]))
                if res["extra"]:
                    st.warning("スキル表に登録のないスタッフ（配置の対象外）：" + "、".join(res["extra"]))
                if res["short_days"]:
                    st.error(f"平日の勤務者が{res['need_total']}名に届かない日があります（配置では解決できません）："
                             + "、".join(res["short_days"]))
                if res["shortages"]:
                    st.error("この表のままでは守れない条件があります（勤務日を動かす必要があります）。")
                    for v in res["shortages"]:
                        st.write("・" + v)
                else:
                    st.success("この表のまま、すべての部門の最低人数と◎の人数を満たせました。")
                if res.get("duty_violations"):
                    st.error("この表のままでは当番を組めない日があります。")
                    for v in res["duty_violations"]:
                        st.write("・" + v)
                if res.get("duty_check"):
                    st.error("当番のルールに合わない所があります。")
                    for v in res["duty_check"]:
                        st.write("・（チェック）" + v)
                if res.get("duty"):
                    show_unfilled_reasons(year, month, staff, res["grid"], res["duty"],
                                          store.load_requests(year, month)["requests"],
                                          carry_duty_from_prev(year, month))
                if res.get("duty") and not res.get("duty_violations") and not res.get("duty_check"):
                    st.success("当番もすべて組めました。")
                if res.get("duty"):
                    st.caption("この結果は保存しました。⑤で「④ 作成済のシフト表から作成した表」を選ぶと、この当番で当番表を出せます。")

                show_grid(year, month, staff, res["grid"], res.get("duty"))
                if res.get("duty"):
                    show_duty(year, month, res["duty"], staff)
                if month == 12:
                    show_next_head(year, staff, res.get("next_head"))
                fy_staff = store.load(HIST_KEY, {}).get(str(core.fiscal_year(year, month)), {}).get("staff", {})
                show_counts(year, month, staff, res["grid"], res.get("duty"), fy_staff)
                st.download_button("Excelで出力",
                                   excel_bytes(year, month, staff, res["grid"], res.get("duty")),
                                   file_name=f"shift_{year}_{month:02d}_作成済から作成.xlsx")


# ------------------------------------------------------------
# ⑤ 当番表の出力（医師・看護師への配布用）
# ------------------------------------------------------------
else:
    st.header(f"⑤ 当番表の出力（{year}年{month}月）")
    st.write("③で保存した表の当番から、心カテ・ICU・心外オペ・透析の当番表を、"
             "いつもの当番表と同じ見た目で作ります（1ファイルに4シート、印刷範囲は設定済み）。")

    cfg = store.load(ROSTER_KEY, {})
    has_tmpl = store.exists(TEMPLATE_KEY)
    with st.expander("ひな形の設定" + ("（登録済み）" if has_tmpl else "（未登録）"), expanded=not has_tmpl):
        st.write("いつもの当番表のExcelファイルを選び、ひな形にする月のシートを選んで登録します。"
                 "フォント・色・罫線・連絡先・注意書きは、ひな形のシートのまま使われます。"
                 "連絡先を直したいときは、元のファイルを直してから登録し直してください。")
        up = st.file_uploader("当番表のExcelファイル", type=["xlsx"], key="tmpl_up")
        if up is not None:
            from openpyxl import load_workbook
            with tempfile.TemporaryDirectory() as td:
                src = os.path.join(td, "src.xlsx")
                with open(src, "wb") as f:
                    f.write(up.getvalue())
                sheets = load_workbook(src, read_only=True).sheetnames
                sheet = st.selectbox("ひな形にするシート（いつもの3つの当番表が並んでいる月）", sheets)
                if st.button("このシートをひな形に登録"):
                    out = os.path.join(td, "tmpl.xlsx")
                    roster_mod.make_template(src, sheet, out)
                    with open(out, "rb") as f:
                        store.save_bytes(TEMPLATE_KEY, f.read())
                    store.save(ROSTER_KEY, {"base_sheet": sheet})
                    st.success(f"「{sheet}」をひな形に登録しました。")
                    st.rerun()
        if has_tmpl:
            st.caption(f"登録中のひな形：{cfg.get('base_sheet', '')}")

    src_auto = store.load(result_key(year, month), None)
    src_exist = store.load(f"result_existing_{year}_{month:02d}.json", None)
    a_at = (src_auto or {}).get("at", "") if (src_auto or {}).get("duty") else ""
    e_at = (src_exist or {}).get("at", "") if (src_exist or {}).get("duty") else ""
    choices = [f"③ 自動作成で保存した表（{a_at or ('保存日時の記録なし' if (src_auto or {}).get('duty') else 'なし')}）",
               f"④ 作成済のシフト表から作成した表（{e_at or 'なし'}）"]
    # 新しく作ったほうを最初から選んでおく
    default = 1 if (e_at and (not (src_auto or {}).get("duty") or e_at > a_at)) else 0
    source = st.radio("当番表の元にする表（かっこ内は作成・保存した日時）", choices, horizontal=True, index=default)
    use_exist = source == choices[1]
    saved = src_exist if use_exist else src_auto
    # 今の入力（当番不可など）と合っているか確かめる
    if saved and saved.get("duty"):
        now_reqs = store.load_requests(year, month)["requests"]
        bad = [e for e in duty_mod.check_duty(year, month, staff, saved["grid"], saved["duty"], [], now_reqs)
               if "当番不可" in e or "時短" in e or "スキルなし" in e]
        if bad:
            st.error("この表は、今の入力やスキル表と合っていません（入力より前に作った表の可能性があります）。"
                     + ("④" if use_exist else "③") + "で作り直してから当番表を出してください。")
            for e in bad:
                st.write("・" + e)
    if not has_tmpl:
        st.info("まず上でひな形を登録してください。")
    elif not saved or not saved.get("duty"):
        if not use_exist:
            st.warning("この月の当番が保存されていません。③で「当番も一緒に作る」で作成し、「この表を保存」を押してください。")
        else:
            st.warning("この月の④の結果がありません。④で「当番も乗せる」にチェックを入れて「部署配置を作る」を押してください。")
    else:
        st.caption("6週にまたがる月は、はみ出した月末の日を最初の週の空いているマスに入れます。")
        if st.button("当番表を作成", type="primary"):
            try:
                with tempfile.TemporaryDirectory() as td:
                    tp = os.path.join(td, "tmpl.xlsx")
                    with open(tp, "wb") as f:
                        f.write(store.load_bytes(TEMPLATE_KEY))
                    data = roster_mod.make_rosters(tp, cfg.get("base_sheet", ""), year, month,
                                                   staff, saved["grid"], saved["duty"],
                                                   next_head=saved.get("next_head") if month == 12 else None)
                st.session_state.roster = (year, month, use_exist, data)
            except Exception as e:
                st.error(f"作成できませんでした：{e}")
        rs = st.session_state.get("roster")
        if rs and rs[:3] == (year, month, use_exist):
            st.success("作成しました。")
            st.download_button("当番表（Excel）をダウンロード", rs[3],
                               file_name=f"当番表_{year}_{month:02d}.xlsx")
