# -*- coding: utf-8 -*-
"""
shift2_app_kai.py  ―  shift-app2改（新しい画面。計算とデータは shift2_app.py と共通）

元の shift2_app.py はそのまま残してあり、どちらからでも同じデータを使えます。
画面：ホーム → ① スタッフ・ルール → ② 休み希望 → ③ シフトを作る → ④ 確認・調整 → ⑤ 出力・配布
スタッフ：未来の好きな月の休み希望を入力（各月の締め切りは前月20日。主任・技士長が変更できる）。
          暗証番号は本人が決める（主任・技士長は仮の番号を発行してリセットできる）。
"""
import datetime as dt
import os
import tempfile
from io import BytesIO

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

st.set_page_config(page_title="シフト作成 | shift-app2改", layout="wide", initial_sidebar_state="collapsed")


def _secrets():
    """Streamlit の secrets（Cloud の設定）。パソコンで動かすときは None。"""
    try:
        return st.secrets if len(st.secrets.keys()) else None
    except Exception:
        return None


SECRETS = _secrets()
store.init(DATA, SECRETS)
RULES_KEY = "rules.json"
core.apply_rules(store.load(RULES_KEY, None))     # ①で保存した部門ごとの人数を使う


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



def show_unfilled_reasons(year, month, staff, grid, duty, requests, carry_duty, skip=0):
    """当番が決まらなかった日について、候補者が入れなかった理由を出す（skip：1日〜skip日の固定した日は出さない）"""
    items = duty_mod.explain_unfilled(year, month, staff, grid, duty, requests, carry_duty)
    if skip:
        items = [it for it in items if not any(it[0].startswith(f"{month}/{d}（") for d in range(1, skip + 1))]
    if not items:
        return
    with st.expander(f"当番が決まらなかった理由（{len(items)}件）", expanded=True):
        for title, reasons in items:
            st.write(f"**{title}**")
            if not reasons:
                st.write("　この部門の当番に入れる人がスキル表にいません。")
            for nm, why in reasons:
                st.write(f"　・{nm}：{why}")


def show_rules(mode="auto", ui=None):
    """シフト・当番を決めるときに守っている条件の一覧（折りたたみ）。
    数字は shift2_core.RULES と shift2_duty.DUTY_NEED から読むので、ルールを変えると表示も変わる。"""
    R = core.RULES
    mh, mm, tg = R["min_hard"], R["min_main"], R["target"]
    gap, win = R["night_gap"], R["dakyu_window"]
    dn = duty_mod.DUTY_NEED
    ui = ui or st          # ui に記録用のものを渡すと、画面ではなくExcel用に内容を集める

    with ui.expander("このアプリが守っている条件（ルール一覧）"):
        ui.caption("「絶対」＝必ず守る条件です。どうしても守れないときだけ破り、結果の下に一覧で表示します。"
                   "「できるだけ」＝絶対条件を守ったうえで、なるべく守る条件です。"
                   "スキル表の ◎＝メイン、○＝サブ（応援・補助）、空欄＝入れない、です。")
        tabs = ["シフト", "当番", "休み希望・組み直し"]
        if mode == "existing":
            tabs = ["④で決めること", "当番", "休み希望"]
        t1, t2, t3 = ui.tabs(tabs)

        with t1:
            if mode == "existing":
                ui.markdown(
                    "**④では、作成済のシフト表の勤務日・夜勤・休日日勤・休暇は動かしません。** 決めるのは次の3つだけです。\n"
                    "- 平日に○（日勤）の人を、どの部門に入れるか\n"
                    "- 休日日勤の人を、休日ICUと休日透析のどちらにするか\n"
                    "- 当番を誰にするか（「当番も乗せる」を選んだとき。条件は「当番」タブ）\n\n"
                    "**平日の部門配置**\n"
                    + "".join(f"- 【絶対】{k} {mh[k]}名以上（うち◎ {mm[k]}名以上）"
                            + (f"、【できるだけ】{tg[k]}名" if tg[k] > mh[k] else "") + "\n" for k in core.DEPTS) +
                    ""
                    "- 【できるだけ】所属部門で働く。足りないときだけ、その部門のスキルを持つ他部門の人が応援（表では＊）\n"
                    "- 【できるだけ】◎の人を優先し、○の人は必要なときだけ\n\n"
                    "**休日日勤**\n"
                    "- 【絶対】休日ICU 1名（休日ICUのスキルを持つ人）\n"
                    "- 【絶対】休日透析がある日は2名、うち休日透析◎が1名以上\n"
                    "- 休日ICUが2名以上になったときは警告を出します（スキル表の休日透析か、元の表を確認してください）\n\n"
                    "※ 作成済の表で人数が足りない日は、④では人を増やせないので、警告として表示します。"
                )
            else:
                ui.markdown(
                    "**カレンダー**\n"
                    "- 土日・祝日（jpholiday）と、12/29〜1/3 を休日として扱う\n"
                    "- 休日透析がある日：土曜日と、日曜以外の祝日・年末年始（元日も含む）\n\n"
                    "**平日の部門配置**\n"
                    + "".join(f"- 【絶対】{k} {mh[k]}名以上（うち◎ {mm[k]}名以上）"
                            + (f"、【できるだけ】{tg[k]}名" if tg[k] > mh[k] else "") + "\n" for k in core.DEPTS) +
                    ""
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
            ui.markdown(
                "**人数**\n"
                f"- 【絶対】毎日（平日・休日とも）：オペ {dn['オペ']}名、ICU {dn['ICU']}名、カテ {dn['カテ']}名、透析 {dn['透析']}名\n"
                "- 【絶対】オペ当番の2名のうち、1名以上は当番オペ◎（サブ同士の組み合わせにしない）\n"
                "- 当番は時間外・夜間・休日のオンコール。当番では代休は発生しない\n\n"
                "**誰が入れるか**\n"
                "- 平日：その日、その部門に配置された所属の人を優先。当番の回数をそろえるためなら、"
                "他部門で日勤（応援＊）している所属の人も入れる\n"
                "- 平日：当番○（サブ枠）の人は、その日どこで日勤していても入れる\n"
                "- 休日のオペ・カテ：その部門の所属で、その日休みの人が自宅待機。サブ枠の人も、休みなら入れる\n"
                "- 休日のICU：休日ICUの日勤者とは別の、その日休みの人\n"
                "- 休日透析がある日：休日透析の日勤者のうち1名\n"
                "- 日曜の透析：その日休みの透析所属の人\n"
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
                ui.markdown(
                    "- ②で入力した休み希望・出張・不在は、作成済の表の勤務を優先します（④では勤務日を動かさないため）\n"
                    "- 【絶対】②の「当番不可」の日は当番にしない。入ってしまったときは警告を出します\n"
                    "- 12月は、表に載っている翌年1/1〜1/3の部署配置と当番も決めます"
                )
            else:
                ui.markdown(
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


class _RuleRecorder:
    """show_rules の内容を、画面に出さずに集める（Excelの「作成ルール一覧」用）"""
    def __init__(self):
        self.items, self.tab = [], ""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def expander(self, *a, **k):
        return self

    def caption(self, t):
        self.items.append(("", t))

    def markdown(self, t):
        self.items.append((self.tab, t))

    def tabs(self, names):
        rec = self

        class _T:
            def __init__(self, n):
                self.n = n

            def __enter__(self):
                rec.tab = self.n
                return self

            def __exit__(self, *a):
                return False
        return [_T(n) for n in names]


def write_rules_sheet_part(ws, mode="auto"):
    """シートの右側に「作成ルール一覧」を書く"""
    import re
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    rec = _RuleRecorder()
    show_rules(mode, ui=rec)
    col = ws.max_column + 2
    ws.column_dimensions[get_column_letter(col)].width = 95
    wrap = Alignment(wrap_text=True, vertical="top")
    r = 1
    ws.cell(r, col, "作成ルール一覧（このアプリが守っている条件）").font = Font(bold=True, size=13)
    r += 1
    ws.cell(r, col, f"部門ごとの人数などは、出力した時点の設定です（{store.now_jst().strftime('%Y/%m/%d %H:%M')}）").font = Font(color="666666")
    last_tab = None
    for tab, text in rec.items:
        if tab != last_tab and tab:
            r += 2
            c = ws.cell(r, col, f"■ {tab}")
            c.font = Font(bold=True, size=12, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="404040")
            last_tab = tab
        for line in str(text).split("\n"):
            line = line.rstrip()
            if not line:
                continue
            bold = line.startswith("**")
            line = line.replace("**", "")
            if line.startswith("- "):
                line = "・" + line[2:]
            r += 1
            c = ws.cell(r, col, line)
            c.alignment = wrap
            if bold:
                c.font = Font(bold=True)
                c.fill = PatternFill("solid", fgColor="E7E6E6")
    return ws


# ============================================================
# Teams のエクセル（当番が厳しい日）から当番不可を取り込む
# ============================================================
_KANJI_VARIANTS = str.maketrans({"﨑": "崎", "髙": "高", "濵": "浜", "濱": "浜", "邊": "辺", "邉": "辺",
                                 "齋": "斎", "齊": "斉", "嶋": "島", "　": "", " ": ""})


def _norm_name(s):
    return str(s or "").strip().translate(_KANJI_VARIANTS)


def _cell_days(v):
    """セルの中身から日付を取り出す。戻り値は [(月 or None, 日), ...]。
    28.29／1.2.3／1、3／23-26／5(土)、11(金)／1/1.1/2（月/日）などに対応。"""
    import re
    if v is None or isinstance(v, (dt.date, dt.datetime, bool)):
        return []
    if isinstance(v, float):
        txt = repr(v).rstrip("0").rstrip(".") if "." in repr(v) else repr(v)
    else:
        txt = str(v)
    txt = txt.translate(str.maketrans("０１２３４５６７８９．，、・〜～－ー／（）", "0123456789.,,.----/()"))
    txt = re.sub(r"\([^)]*[^\d)][^)]*\)", " ", txt)         # (土) (金) などの曜日・メモは消す（(31) は残す）
    out = []
    for mo, d in re.findall(r"(\d{1,2})\s*/\s*(\d{1,2})", txt):     # 1/1 のような「月/日」
        out.append((int(mo), int(d)))
    txt = re.sub(r"\d{1,2}\s*/\s*\d{1,2}", " ", txt)
    for a_, b_ in re.findall(r"(\d+)\s*-\s*(\d+)", txt):            # 23-26 のような範囲
        a_, b_ = int(a_), int(b_)
        if a_ <= b_ <= a_ + 31:
            out += [(None, d) for d in range(a_, b_ + 1)]
    txt = re.sub(r"(\d+)\s*-\s*(\d+)", " ", txt)
    out += [(None, int(x)) for x in re.findall(r"\d+", txt)]
    return out


_X_HEADS = {"X", "x", "×", "✕", "Ｘ", "ｘ", "╳"}


def _sheet_month(ws, rows, year):
    """タブ名（2027.01／2027年1月／202701 など）か、シートの中の日付から (年, 月) を返す"""
    import re
    t = ws.title.translate(str.maketrans("０１２３４５６７８９．／－＿", "0123456789./-_"))
    mt = re.search(r"(20\d\d)\s*[年/.\-_]?\s*(\d{1,2})(?!\d)", t)
    if mt and 1 <= int(mt.group(2)) <= 12:
        return (int(mt.group(1)), int(mt.group(2)))
    mt = re.search(r"(?<!\d)(\d{1,2})\s*月", t)
    if mt and 1 <= int(mt.group(1)) <= 12:
        return (year, int(mt.group(1)))
    for r in rows:
        for v in r:
            if isinstance(v, (dt.datetime, dt.date)) and v.year > 2000:
                return (v.year, v.month)
    return None


NG_NAME_COL, NG_DAY_COL = 19, 20     # S列＝名前、T列＝ダメな日（1始まりの列番号）


def _name_keys(staff):
    """名前の見分け方：フルネーム・略称（当番表と同じ：佐藤晃など）・苗字・下の名前（裕斗 など）"""
    keys = {}
    for s in staff:
        nm = s["name"]
        sp = nm.replace("　", " ").split(" ")
        cands = {_norm_name(nm), _norm_name(roster_mod.short_name(s)),
                 _norm_name(roster_mod.short_name(s))[:2]}
        if len(sp) > 1:
            cands |= {_norm_name(sp[0]), _norm_name(sp[-1])}
        elif len(nm) >= 4:
            cands.add(_norm_name(nm[2:]))
        for k in cands:
            if k and len(k) >= 2:
                keys.setdefault(k, [])
                if s not in keys[k]:
                    keys[k].append(s)
    return keys


def _pick(keys, raw, dept=None):
    """呼び名からスタッフ名を1人に決める（同じ呼び名が2人以上なら、その部門の人）"""
    import re
    raw = re.sub(r"[（(][^）)]*[）)]", "", str(raw or "")).strip()
    cand = keys.get(_norm_name(raw))
    if not cand:
        return None
    if len(cand) > 1 and dept:
        same = [x for x in cand if x["dept"] == dept]
        if len(same) == 1:
            return same[0]["name"]
    return cand[0]["name"] if len(cand) == 1 else None


def parse_decided_head(file_like, year, staff):
    """year年1月用：エクセルの前年12月のタブの当番表（心カテ・ICU・オペ）から、
    すでに決まっている 12/31 と 1/1〜1/3 の当番を読む。
    戻り値：{"carry": {名前: 部門}（12/31の当番）, "duty": {名前: [部門 or "",×3]}, "found": [部門], "unknown": [呼び名]}"""
    import re
    from openpyxl import load_workbook
    file_like.seek(0)
    wb = load_workbook(file_like, data_only=True)
    keys = _name_keys(staff)
    want = {dt.date(year - 1, 12, 31): -1}
    want.update({dt.date(year, 1, k + 1): k for k in range(HEAD_DAYS)})
    carry, duty, found, unknown = {}, {}, [], []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if _sheet_month(ws, rows, year) != (year - 1, 12):
            continue
        # 「〇〇当番表」の見出しで表を分ける
        titles = []
        for i, r in enumerate(rows):
            for v in r[:16]:
                if isinstance(v, str) and "当番表" in v:
                    dept = ("カテ" if "カテ" in v else "ICU" if "ICU" in v else
                            "オペ" if ("オペ" in v or "心外" in v) else "透析" if "透析" in v else None)
                    if dept:
                        titles.append((i, dept))
                    break
        for n, (top, dept) in enumerate(titles):
            bottom = titles[n + 1][0] if n + 1 < len(titles) else len(rows)
            got_any = False
            seen_days = set()
            for i in range(top, bottom - 1):
                r = rows[i]
                for c, v in enumerate(r[:16]):
                    if not isinstance(v, (dt.datetime, dt.date)):
                        continue
                    d = v.date() if isinstance(v, dt.datetime) else v
                    if d not in want or d in seen_days:
                        continue
                    seen_days.add(d)                 # 同じ表で最初に出てきた日付だけを使う（下の集計表などは見ない）
                    nr = rows[i + 1]
                    cells = [nr[c] if c < len(nr) else None]
                    if dept == "オペ":
                        cells.append(nr[c + 1] if c + 1 < len(nr) else None)
                    names = []
                    for cv in cells:
                        if cv in (None, "", 0) or not isinstance(cv, str) or len(cv.strip()) < 2:
                            continue
                        txt = str(cv)
                        if dept == "ICU" and "日勤" in txt:
                            m = re.search(r"（日勤）\s*([^/／\n]+)", txt.replace("(", "（").replace(")", "）"))
                            txt = m.group(1) if m else ""
                        nm = _pick(keys, txt, dept)
                        if nm:
                            names.append(nm)
                        elif txt.strip():
                            unknown.append(f"{d.month}/{d.day} {dept}：{txt.strip()}")
                    for nm in names:
                        got_any = True
                        k = want[d]
                        if k < 0:
                            carry[nm] = dept
                        else:
                            duty.setdefault(nm, [""] * HEAD_DAYS)[k] = dept
            if got_any:
                found.append(dept)
    return {"carry": carry, "duty": duty, "found": sorted(set(found)), "unknown": unknown}


def parse_duty_ng_excel(file_like, year, month, staff, prev_only=False):
    """Teams のエクセル（当番表統合版）を読む。選んでいる月のタブの、S列（名前）とT列（ダメな日）だけを見る。
    T列に「X」（×）と書かれた見出しの下の行が対象。見出しがなければ、S列に名前がある行を全部読む。
    戻り値：({名前: [日,...]}, 判断できない名前, 使ったシート, 読み取った行 [(元の名前, T列そのまま, 名前, [日])])"""
    from openpyxl import load_workbook
    file_like.seek(0)
    wb = load_workbook(file_like, data_only=True)
    n_days = len(core.month_days(year, month))

    keys = _name_keys(staff)

    result, ambiguous, used, lines = {}, [], [], []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        ym = _sheet_month(ws, rows, year)
        if ym == (year, month) and not prev_only:
            this_month = True
        elif month == 1 and ym == (year - 1, 12):
            this_month = False      # 1月のときだけ、12月のタブに「1/1」のように書かれた分も読む
        else:
            continue
        pairs = []          # (行番号, S列, T列)
        for i, r in enumerate(rows):
            sv = r[NG_NAME_COL - 1] if len(r) >= NG_NAME_COL else None
            tv = r[NG_DAY_COL - 1] if len(r) >= NG_DAY_COL else None
            pairs.append((i, sv, tv))
        heads = [i for i, sv, tv in pairs if isinstance(tv, str) and tv.strip() in _X_HEADS]
        blocks = []
        if heads:
            for h in heads:             # 見出しの下、名前が続くところまでを1つの表とする
                blk, seen = [], False
                for i, sv, tv in pairs[h + 1:h + 40]:
                    if isinstance(tv, str) and tv.strip() in _X_HEADS:
                        break
                    if not isinstance(sv, str) or not sv.strip():
                        if seen:
                            break
                        continue
                    seen = True
                    blk.append((sv, tv))
                blocks.append(blk)
        else:
            blocks.append([(sv, tv) for i, sv, tv in pairs if isinstance(sv, str) and sv.strip()])

        found_any = False
        for blk in blocks:
            found = []
            for sv, tv in blk:
                cand = keys.get(_norm_name(sv))
                if not cand:
                    continue
                days = sorted({d for mo, d in _cell_days(tv)
                               if (mo == month or (mo is None and this_month)) and 1 <= d <= n_days})
                found.append((cand, days, sv.strip(), tv))
            if not found:
                continue
            found_any = True
            # 同じ呼び名が2人以上いるとき（佐藤など）は、その表に多い部門の人とみなす
            depts = [c[0]["dept"] for c, _, _, _ in found if len(c) == 1]
            main_dept = max(set(depts), key=depts.count) if depts else None
            for cand, days, raw, tv in found:
                if not days:
                    continue
                if len(cand) > 1:
                    same = [x for x in cand if x["dept"] == main_dept]
                    if len(same) == 1:
                        cand = same
                    else:
                        ambiguous.append((raw, [x["name"] for x in cand], days))
                        continue
                lines.append((raw if this_month else f"{raw}（{ws.title}）", tv, cand[0]["name"], days))
                result.setdefault(cand[0]["name"], set()).update(days)
        if found_any:
            used.append(ws.title + ("" if this_month else "（「1/〇」と書かれた分だけ）"))
    return {nm: sorted(v) for nm, v in result.items()}, ambiguous, used, lines


def decided_head_importer(up, year):
    """②（1月）：12月のタブの当番表に書かれた 12/31・1/1〜1/3 の当番を、1月の作成に使うものとして保存する"""
    try:
        dh = parse_decided_head(up, year, staff)
    except Exception as e:
        st.warning(f"12月のタブの当番表を読み取れませんでした（{e}）")
        return
    if not dh["duty"] and not dh["carry"]:
        return
    st.write(f"**12月の当番表で決まっている当番**（{year - 1}年12月のタブから。1月はこれを固定して1/{HEAD_DAYS + 1}から作ります）")
    labels = [f"12/31"] + [f"1/{k + 1}" for k in range(HEAD_DAYS)]
    tbl = []
    for dept in duty_mod.DUTY_NEED:
        if dept not in dh["found"]:
            continue
        row = {"当番": dept}
        row["12/31"] = "・".join(nm for nm, d in dh["carry"].items() if d == dept)
        for k in range(HEAD_DAYS):
            row[labels[k + 1]] = "・".join(nm for nm, r in dh["duty"].items() if r[k] == dept)
        tbl.append(row)
    st.dataframe(pd.DataFrame(tbl), width="stretch", hide_index=True)
    miss = [d for d in duty_mod.DUTY_NEED if d not in dh["found"]]
    if miss:
        st.caption("エクセルに当番表がない部門（" + "・".join(miss) + "）は、アプリが12月と一緒に作った当番を使います。")
    if dh["unknown"]:
        st.warning("名前を見分けられなかったところ：" + "、".join(dh["unknown"]))
    saved = store.load(f"decided_head_{year}.json", None) or {}
    same = all(saved.get(k) == dh.get(k) for k in ("carry", "duty", "found"))
    if not same:
        dh["at"] = store.now_jst().strftime("%Y/%m/%d %H:%M")
        store.save(f"decided_head_{year}.json", dh)
        st.success("この当番を保存しました。③・④で1月を作るとき、12/31と1/1〜1/3はこの当番を使います。")
    else:
        st.caption(f"保存済みの内容と同じです（{saved.get('at', '')}）。1月の作成では、この当番を使います。")


def duty_ng_importer(year, month, names, place="②"):
    """②・④：Teams のエクセル（当番表統合版）から当番不可（当）を取り込む欄。
    1月のときは、12月のタブの当番表で決まっている 12/31・1/1〜1/3 の当番も読む。"""
    title = ("Teamsのエクセルから当番不可を取り込む" if place == "②" else
             "Teamsの当番表のエクセルを読み込む（当番不可" + ("・12月に決まっている1/1〜1/3の当番" if month == 1 else "") + "）")
    with st.expander(title, expanded=(place == "④")):
        st.write("Teamsに置いている「当番が厳しい日」のエクセルをダウンロードして、ここに入れてください。"
                 "選んでいる月のタブの **S列（名前）** と **T列（ダメな日：28.29／1.2.3／23-26 など）** だけを読み、"
                 "その月の **当（当番不可）** として入れます。")
        st.caption("タブ名（2027.01／2027年1月 など）で月を見分け、サイドバーで選んでいる月のタブだけを読みます"
                   "（1月のときだけ、12月のタブに「1/1」のように書かれた分も足します）。"
                   "すでに休・出・−が入っている日はそのままにします。"
                   "日付は「.」「、」「,」で区切ってください（例：5.10 のように0で終わる日は、エクセルが5.1と読むことがあるので「5、10」が確実です）。")
        up = st.file_uploader("エクセル（.xlsx）", type=["xlsx"], key=f"ngx_{place}_{year}_{month}")
        if up is None:
            return
        try:
            got, amb, used, lines = parse_duty_ng_excel(up, year, month, staff)
        except Exception as e:
            st.error(f"エクセルを読み取れませんでした（{e}）")
            return
        if not used:
            if month == 1:
                decided_head_importer(up, year)
            st.warning(f"{year}年{month}月のシートが見つかりませんでした。タブ名かシートの中の日付を確認してください。")
            return
        if month == 1:
            decided_head_importer(up, year)
        st.caption("読み込んだシート：" + "、".join(used) + "（S列＝名前、T列＝ダメな日）")
        with st.expander(f"エクセルの書き方と、読み取った日（{len(lines)}行）", expanded=True):
            st.dataframe(pd.DataFrame([{"S列（名前）": r, "T列（そのまま）": "" if t is None else str(t),
                                        "スタッフ": nm, "読み取った日": "・".join(map(str, ds))}
                                       for r, t, nm, ds in lines]), width="stretch", hide_index=True)
        pick = {}
        for raw, cands, days in amb:
            sel = st.selectbox(f"「{raw}」（{'・'.join(map(str, days))}日）はどなたですか？", ["（取り込まない）"] + cands,
                               key=f"amb_{place}_{raw}_{year}_{month}")
            if sel != "（取り込まない）" and days:
                pick.setdefault(sel, set()).update(days)
        for nm, ds in pick.items():
            got[nm] = sorted(set(got.get(nm, [])) | ds)
        # 12月のときは、12月のタブに「1/1」のように書かれた分を、翌年1月の当番不可としても入れる
        #（12月の表と一緒に作る1/1〜1/3の当番で守るため）
        nxt_plan = {}
        if month == 12:
            ngot, _, _, nlines = parse_duty_ng_excel(up, year + 1, 1, staff, prev_only=True)
            if ngot:
                jcur = store.load_requests(year + 1, 1)["requests"]
                nrows = []
                for nm in names:
                    if nm not in ngot:
                        continue
                    add = [d for d in ngot[nm] if jcur.get(nm, {}).get(str(d), "") in ("", core.REQ_DUTY_NG)]
                    nxt_plan[nm] = add
                    nrows.append({"名前": nm, "翌年1月の当番不可": "・".join(f"1/{d}" for d in add)})
                st.write(f"**翌年1月の分**（12月のタブに「1/〇」と書かれた分。1/1〜1/{HEAD_DAYS}の当番に使います）")
                st.dataframe(pd.DataFrame(nrows), width="stretch", hide_index=True)
        if not got and not nxt_plan:
            st.info("当番不可の日は書かれていませんでした。")
            return

        cur = store.load_requests(year, month)["requests"]
        rows, plan = [], {}
        for nm in names:
            if nm not in got:
                continue
            add, skip = [], []
            for d in got[nm]:
                v = cur.get(nm, {}).get(str(d), "")
                if v in ("", core.REQ_DUTY_NG):
                    add.append(d)
                else:
                    skip.append(f"{d}日（{v}）")
            plan[nm] = add
            rows.append({"名前": nm, "当番不可にする日": "・".join(map(str, add)),
                         "そのままにする日": "、".join(skip)})
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        if st.button("この内容で当番不可を入れて保存", type="primary", key=f"ngsave_{place}_{year}_{month}"):
            latest = store.load_requests(year, month)["requests"]     # スタッフの最新の入力を消さない
            n = 0
            for nm, add in plan.items():
                mine = dict(latest.get(nm, {}))
                changed = False
                for d in add:
                    if mine.get(str(d), "") == "":
                        mine[str(d)] = core.REQ_DUTY_NG
                        changed = True
                if changed:
                    store.save_request_person(year, month, nm, mine)
                    n += 1
            if nxt_plan:
                jl = store.load_requests(year + 1, 1)["requests"]
                for nm, add in nxt_plan.items():
                    mine = dict(jl.get(nm, {}))
                    ch = False
                    for d in add:
                        if mine.get(str(d), "") == "":
                            mine[str(d)] = core.REQ_DUTY_NG
                            ch = True
                    if ch:
                        store.save_request_person(year + 1, 1, nm, mine)
            st.session_state.pop("req_df", None)
            st.success(f"{n}名分の当番不可を保存しました。下の表に反映されています。")
            st.rerun()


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


def dec_head_for_jan(year):
    """1月用：12月の表（③の保存／④の結果の新しいほう）で決めた1/1〜1/3を返す（なければ None）"""
    src, label = month_result_source(year - 1, 12)
    head = (src or {}).get("next_head")
    if head and head.get("grid"):
        return head, label
    return None, label


def apply_dec_head(grid, head):
    """1月の表の1/1〜1/3を、12月の表で決めた部署配置にそろえる"""
    g = {nm: list(row) for nm, row in grid.items()}
    for nm, hrow in head["grid"].items():
        if nm in g:
            for i in range(min(HEAD_DAYS, len(hrow), len(g[nm]))):
                if hrow[i]:
                    g[nm][i] = hrow[i]
    return g


def jan_head_plan(year):
    """1月用：固定する 1/1〜1/3 の当番と、12/31 の当番を決める。
    ②でエクセル（12月のタブの当番表）から保存した当番を優先し、ない部門はアプリが12月と一緒に作った当番を使う。
    戻り値：{"duty": {名前: [部門×3]}, "carry": [12/31の当番の名前], "grid": 12月で決めた1/1〜1/3の配置 or None,
             "decided": エクセルの当番を使ったか, "label": 説明}"""
    app_head, label = dec_head_for_jan(year)
    dec_res, _ = month_result_source(year - 1, 12)
    decided = store.load(f"decided_head_{year}.json", None) or {}
    found = set(decided.get("found", []))
    duty = {}
    for nm, row in ((app_head or {}).get("duty") or {}).items():
        r = [x if x and x not in found else "" for x in row[:HEAD_DAYS]]
        if any(r):
            duty[nm] = r
    for nm, row in (decided.get("duty") or {}).items():
        cur = duty.setdefault(nm, [""] * HEAD_DAYS)
        for k, x in enumerate(row[:HEAD_DAYS]):
            if x:
                cur[k] = x
    carry = {}
    for nm, row in ((dec_res or {}).get("duty") or {}).items():
        if row and row[-1] and row[-1] not in found:
            carry[nm] = row[-1]
    carry.update(decided.get("carry") or {})
    if not duty:
        return None
    srcs = []
    if decided:
        srcs.append(f"エクセルの12月の当番表（{'・'.join(sorted(found))}）")
    if app_head and (not decided or len(found) < len(duty_mod.DUTY_NEED)):
        srcs.append(f"12月の表（{label}）")
    return {"duty": duty, "carry": list(carry), "grid": (app_head or {}).get("grid"),
            "decided": bool(decided), "label": "と".join(srcs)}


def _shift_msg_days(msgs, k):
    """「5日：…」の日付を k 日ずらす（1/4からだけを計算したときの文を、1月の日付に直す）"""
    import re
    return [re.sub(r"^(\d+)日", lambda m: f"{int(m.group(1)) + k}日", x) for x in msgs]


def _drop_head_msgs(msgs, month, k):
    """1/1〜1/k の固定した日についての文を消す"""
    tags = [f"{month}/{d}" for d in range(1, k + 1)]
    out = []
    for x in msgs:
        if any(x.startswith(t + " ") or x.startswith(t + "（") for t in tags):
            continue
        if any(f" {d}日 " in x for d in range(1, k + 1)) or "前月末日と1日" in x:
            continue
        out.append(x)
    return out


def put_duty_existing(year, month, staff, res):
    """④：決まっている部署配置（res["grid"]）に当番を乗せ、結果を res に書き込む。
    1月は、1/1〜1/3の当番を固定し（エクセルの12月の当番表、なければアプリの12月の表）、1/4からだけを決める。"""
    hist = store.load(HIST_KEY, {}).get(str(core.fiscal_year(year, month)), {}).get("staff", {})
    boss_reqs = store.load_requests(year, month)["requests"]
    plan = jan_head_plan(year) if month == 1 else None
    if not plan:
        cd = carry_duty_from_prev(year, month)
        d = duty_mod.assign_duty_fixed(year, month, staff, res["grid"], hist, cd, requests=boss_reqs)
        if not d.get("ok"):
            return
        res["duty"] = d["duty"]
        res["duty_violations"] = d["duty_violations"]
        # 計算とは別に、表だけを見て当番のルールを確かめる（当番不可など）
        res["duty_check"] = [e for e in duty_mod.check_duty(
            year, month, staff, res["grid"], d["duty"], cd, boss_reqs) if "必要" not in e]
        return

    K = HEAD_DAYS
    # 1/1〜1/3の勤務（部署配置）は、1月の作成済のシフト表（PDF）のとおりにする（12月の表の古い内容で上書きしない）
    days = core.month_days(year, month)
    D = len(days)
    sub_grid = {nm: list(row[K:]) for nm, row in res["grid"].items()}
    sub_reqs = {nm: {str(int(k) - K): v for k, v in r.items() if str(k).isdigit() and int(k) > K}
                for nm, r in boss_reqs.items()}
    last = [nm for nm, row in plan["duty"].items() if row[K - 1]]          # 1/3の当番の人（1/4と連日にしない）
    pre = {}                                                               # 1/1〜1/3の当番も回数に数えてそろえる
    for nm, row in plan["duty"].items():
        wd = sum(1 for k in range(K) if row[k] and not core.is_holiday(days[k]))
        hd = sum(1 for k in range(K) if row[k] and core.is_holiday(days[k]))
        pre[nm] = {"duty_wd": wd, "duty_hol": hd, "duty_total": wd + hd}
    d = duty_mod.assign_duty_fixed(year, month, staff, sub_grid, hist, last, requests=sub_reqs, days=days[K:],
                                   pre_counts=pre)
    if not d.get("ok"):
        return
    names_all = set(res["grid"]) | set(d["duty"]) | set(plan["duty"])
    res["duty"] = {nm: list(plan["duty"].get(nm, [""] * K)) + list(d["duty"].get(nm, [""] * (D - K)))
                   for nm in names_all}
    res["duty_violations"] = _shift_msg_days(d["duty_violations"], K)
    res["duty_check"] = _drop_head_msgs([e for e in duty_mod.check_duty(
        year, month, staff, res["grid"], res["duty"], plan["carry"], boss_reqs) if "必要" not in e], month, K)
    res["head_fixed"] = True
    res["skip_days"] = K


def put_duty_head(year, staff, res):
    """④：12月の表の翌年1/1〜1/3も、配置はそのままで当番だけ決め直す"""
    head = dict(res["next_head"])
    hist = store.load(HIST_KEY, {}).get(str(core.fiscal_year(year, 12)), {}).get("staff", {})
    cduty = [nm for nm, row in (res.get("duty") or {}).items() if row and row[-1]]
    d2 = duty_mod.assign_duty_fixed(year + 1, 1, staff, head["grid"], hist, cduty,
                                    requests=store.load_requests(year + 1, 1)["requests"],
                                    days=head_days_of(year))
    if d2.get("ok"):
        head["duty"] = d2["duty"]
        head["violations"] = [v for v in head.get("violations", []) if "当番" not in v] + d2["duty_violations"]
        res["next_head"] = head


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


def excel_bytes(year, month, staff, grid, duty=None, mode="auto"):
    """アプリの形式のExcel。当番表タブ（当番なしなら回数タブ）の右側に「作成ルール一覧」を付ける。
    mode：③の自動作成は "auto"、④の作成済のシフト表から作成は "existing"。"""
    from openpyxl import load_workbook
    if duty:
        wb = load_workbook(BytesIO(duty_mod.to_excel_with_duty(year, month, staff, grid, duty)))
        ws = wb["当番表"]
    else:
        wb = load_workbook(BytesIO(core.to_excel(year, month, staff, grid)))
        ws = wb.create_sheet("回数")                     # 当番がないときも、夜勤・休日の回数を見られるように
        duty_mod.write_count_table(ws, 1, year, month, staff, grid, None)
    write_rules_sheet_part(ws, mode)
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()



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




# ============================================================
# shift-app2改：見た目（色・文字・カード）
# ============================================================
TEAL, TEAL_D, NAVY = "#0F766E", "#0B5A54", "#1E293B"
REQ_LABEL = {core.REQ_OFF: "休み希望", core.REQ_DUTY_NG: "当番に入れない", core.REQ_TRIP: "出張", core.REQ_ABSENT: "不在"}
REQ_SHORT = {core.REQ_OFF: "休", core.REQ_DUTY_NG: "当", core.REQ_TRIP: "出", core.REQ_ABSENT: "−"}
REQ_COLOR = {core.REQ_OFF: "#B45309", core.REQ_DUTY_NG: "#7C3AED", core.REQ_TRIP: "#2563EB", core.REQ_ABSENT: "#64748B"}
REQ_TINT = {core.REQ_OFF: ("#FEF3C7", "#92400E"), core.REQ_DUTY_NG: ("#EDE9FE", "#5B21B6"),
            core.REQ_TRIP: ("#DBEAFE", "#1E40AF"), core.REQ_ABSENT: ("#E2E8F0", "#475569")}

BASE_CSS = """
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@400;500;700&family=Inter:wght@500;600;700&display=swap');
html, body, .stApp, .stApp button, .stApp input, .stApp textarea, .stApp select,
.stMarkdown, .stCaption, [data-testid="stWidgetLabel"] { font-family: 'Noto Sans JP', sans-serif; }
.stApp { background: #F4F6F8; color: #1E293B; }
[data-testid="stHeader"] { background: transparent; height: 0; }
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"] { display: none; }
.block-container { padding-top: 1rem; padding-bottom: 3rem; max-width: 1380px; }
h1, h2, h3 { color: #1E293B; letter-spacing: 0; }
/* カード（key が card_ で始まる container） */
div[class*="st-key-card"] { background: #FFFFFF; border: 1px solid #E2E8F0 !important; border-radius: 14px;
  padding: 18px 20px !important; }
div[class*="st-key-band"] { background: #FFFFFF; border-bottom: 1px solid #E2E8F0; border-radius: 14px;
  padding: 10px 16px !important; }
/* ボタン */
.stApp button[kind="primary"], [data-testid="stBaseButton-primary"] { background: #0F766E; border-color: #0F766E;
  border-radius: 10px; font-weight: 700; }
.stApp button[kind="primary"]:hover, [data-testid="stBaseButton-primary"]:hover { background: #0B5A54; border-color: #0B5A54; }
.stApp button[kind="secondary"], [data-testid="stBaseButton-secondary"] { border-radius: 10px; font-weight: 700; }
[data-testid="stDownloadButton"] button { border-radius: 10px; font-weight: 700; }
/* 進み具合のバー */
div[class*="st-key-nav_"] button { width: 100%; justify-content: flex-start; border: 0; background: transparent;
  padding: 6px 10px; min-height: 0; box-shadow: none; }
div[class*="st-key-nav_"] button p { font-weight: 700; font-size: 15px; }
div[class*="st-key-nav_"] button:hover { background: #F1F5F9; }
.stepsub { font-size: 12px; color: #64748B; margin: -6px 0 0 42px; }
.stepsub.done { color: #0F766E; }
/* 小さな部品 */
.pill { display: inline-flex; align-items: center; gap: 6px; padding: 4px 12px; border-radius: 14px;
  font-size: 13px; font-weight: 700; }
.pill.ok { background: #ECFDF5; color: #065F46; } .pill.warn { background: #FEF3C7; color: #92400E; }
.pill.bad { background: #FEE2E2; color: #991B1B; } .pill.gray { background: #F1F5F9; color: #334155; }
.kicker { font-size: 12px; font-weight: 700; color: #0F766E; letter-spacing: .08em; }
.muted { color: #64748B; font-size: 13px; }
.metric { font-size: 12px; color: #64748B; } .metric b { display: block; font-family: Inter, sans-serif;
  font-size: 30px; color: #1E293B; margin-top: 4px; } .metric span { font-size: 13px; color: #64748B; margin-left: 4px; }
.brand { display: flex; align-items: center; gap: 12px; } .brand .logo { width: 34px; height: 34px; border-radius: 9px;
  background: #0F766E; display: flex; align-items: center; justify-content: center; }
.brand b { font-size: 17px; } .brand span { font-size: 13px; color: #64748B; }
.chip { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: #475569; margin-right: 14px; }
.chip i { font-style: normal; display: inline-flex; width: 20px; height: 20px; border-radius: 5px; align-items: center;
  justify-content: center; font-size: 11px; font-weight: 700; }
.banner { border-radius: 12px; padding: 12px 14px; font-size: 14px; line-height: 1.6; }
.banner.amber { background: #FEF3C7; color: #78350F; } .banner.gray { background: #F1F5F9; color: #334155; }
.banner.green { background: #ECFDF5; color: #065F46; border: 1px solid #A7F3D0; }
/* カレンダー（スマホでも7列のまま） */
div[class*="st-key-cal_"] [data-testid="stHorizontalBlock"] { flex-wrap: nowrap !important; gap: 6px !important; }
div[class*="st-key-cal_"] [data-testid="stColumn"] { min-width: 0 !important; width: auto !important; flex: 1 1 0 !important; }
div[class*="st-key-cal_"] button { width: 100%; height: 58px; padding: 4px 0; border-radius: 10px; display: flex;
  flex-direction: column; justify-content: center; border: 1px solid #E2E8F0; background: #FFFFFF; }
div[class*="st-key-cal_"] button p { font-family: Inter, sans-serif; font-size: 16px; font-weight: 700; line-height: 1.1; }
div[class*="st-key-cal_"] button p::after { display: block; font-family: 'Noto Sans JP', sans-serif; font-size: 10px;
  font-weight: 700; margin-top: 2px; }
.wkhead { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 6px; text-align: center;
  font-size: 12px; font-weight: 700; color: #64748B; margin-bottom: 4px; }
.wkhead .r { color: #B91C1C; }
[data-testid="stToolbar"], [data-testid="stDecoration"], #MainMenu { display: none !important; }
div[class*="st-key-cal_"] div[data-testid="stElementContainer"] { width: 100% !important; }
div[class*="st-key-cal_"] [data-testid="stButton"] { width: 100% !important; }
button[data-variant="segmented_control"][data-selected="true"], button[data-variant="pills"][data-selected="true"],
[data-testid="stBaseButton-segmented_controlActive"], [data-testid="stBaseButton-pillsActive"] {
  background: #E6F4F2 !important; color: #0B5A54 !important; border-color: #0F766E !important; font-weight: 700; }
button[data-variant="segmented_control"][data-selected="true"] p, button[data-variant="pills"][data-selected="true"] p,
[data-testid="stBaseButton-segmented_controlActive"] p, [data-testid="stBaseButton-pillsActive"] p { color: #0B5A54 !important; }
button[data-variant="segmented_control"] { min-height: 40px; }
[data-testid="stCheckbox"][data-selected="true"] label > div:nth-of-type(1) { background: #0F766E !important; }
[data-testid="stProgress"] [role="progressbar"] > div > div > div { background: #0F766E !important; }
[data-baseweb="tab-highlight"] { background: #0F766E !important; }
[data-baseweb="tab"][aria-selected="true"] p { color: #0F766E !important; }
@media (max-width: 640px) {
  div[class*="st-key-cal_"] button { height: 48px; }
  div[class*="st-key-cal_"] [data-testid="stHorizontalBlock"] { gap: 4px !important; }
}
"""


def _de_kw():
    import inspect
    try:
        return {"placeholder": ""} if "placeholder" in inspect.signature(st.data_editor).parameters else {}
    except Exception:
        return {}


DE_KW = _de_kw()          # 表の空欄を「None」ではなく空白で見せる


def css(extra=""):
    st.markdown(f"<style>{BASE_CSS}{extra}</style>", unsafe_allow_html=True)


LOGO = ('<div class="logo"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="#FFFFFF" '
        'stroke-width="2"><rect x="3" y="4" width="18" height="17" rx="2"></rect><path d="M3 9h18M8 2v4M16 2v4">'
        '</path></svg></div>')


def html(s):
    st.markdown(s, unsafe_allow_html=True)


def pill(text, kind="gray"):
    return f'<span class="pill {kind}">{text}</span>'


def card(key):
    return st.container(key=f"card_{key}")


def legend_chips(codes):
    return "".join(f'<span class="chip"><i style="background:{REQ_TINT[c][0]};color:{REQ_TINT[c][1]}">'
                   f'{REQ_SHORT[c]}</i>{REQ_LABEL[c]}</span>' for c in codes)


def wk_jp(d):
    return WK[d.weekday()]


def fmt_deadline(dl):
    return f"{dl.month}月{dl.day}日（{WK[dl.weekday()]}）23:59"


# ============================================================
# カレンダーで入力（スタッフ本人／主任・技士長の代行で共通）
# ============================================================
def _draft_key(key, name, y, m):
    return f"draft_{key}_{name}_{y}_{m}"


def _toggle_day(dkey, day, code, admin):
    d = st.session_state[dkey]
    cur = d.get(day, "")
    if cur == core.REQ_ABSENT and not admin:
        return                                       # 不在（主任・技士長が入力）はスタッフは変えない
    if cur == code:
        d.pop(day, None)
    else:
        d[day] = code


def calendar_editor(name, y, m, editable, key, code, admin=False):
    """月のカレンダー。日付を押すと、選んでいる印（code）を付ける／もう一度押すと消す。
    戻り値：今の下書き {日: 印}"""
    saved = store.load_requests(y, m)["requests"].get(name, {})
    dkey = _draft_key(key, name, y, m)
    if dkey not in st.session_state:
        st.session_state[dkey] = {str(k): v for k, v in saved.items() if v}
    draft = st.session_state[dkey]
    days = core.month_days(y, m)
    hol = {d.day for d in days if core.is_holiday(d)}
    rules = []
    for d in days:
        k = f"{key}_d_{y}_{m}_{d.day}"
        v = draft.get(str(d.day), "")
        if v:
            c = REQ_COLOR.get(v, "#334155")
            rules.append(f'.st-key-{k} button{{background:{c} !important;border-color:{c} !important}}'
                         f'.st-key-{k} button p{{color:#FFFFFF !important}}'
                         f'.st-key-{k} button p::after{{content:"{REQ_SHORT.get(v, v)}";color:#FFFFFF}}')
        elif d.day in hol:
            rules.append(f'.st-key-{k} button p{{color:#B91C1C}}')
    html(f"<style>{''.join(rules)}</style>")
    head = "".join(f'<div class="{"r" if w in "土日" else ""}">{w}</div>' for w in WK)
    with st.container(key=f"cal_{key}_{y}_{m}"):
        html(f'<div class="wkhead">{head}</div>')
        cells = [None] * days[0].weekday() + list(days)
        while len(cells) % 7:
            cells.append(None)
        for w in range(len(cells) // 7):
            cols = st.columns(7)
            for j in range(7):
                d = cells[w * 7 + j]
                if d is None:
                    cols[j].markdown("&nbsp;")
                    continue
                cols[j].button(str(d.day), key=f"{key}_d_{y}_{m}_{d.day}", disabled=not editable,
                               on_click=_toggle_day, args=(dkey, str(d.day), code, admin))
    return draft


def draft_summary(draft):
    cnt = {}
    for v in draft.values():
        cnt[v] = cnt.get(v, 0) + 1
    return "・".join(f"{REQ_LABEL.get(c, c)} {n}日" for c, n in cnt.items()) or "まだ入力がありません"


def draft_list_html(y, m, draft):
    rows = []
    for day in sorted(draft, key=int):
        v = draft[day]
        bg, fg = REQ_TINT.get(v, ("#F1F5F9", "#334155"))
        d = dt.date(y, m, int(day))
        rows.append(f'<div style="display:flex;justify-content:space-between;align-items:center;padding:9px 0;'
                    f'border-bottom:1px solid #F1F5F9"><span style="font-size:14px;font-weight:500">{m}/{d.day}'
                    f'（{wk_jp(d)}）</span><span style="font-size:12px;font-weight:700;padding:3px 10px;'
                    f'border-radius:12px;background:{bg};color:{fg}">{REQ_LABEL.get(v, v)}</span></div>')
    return "".join(rows) or '<div class="muted">まだ入力がありません</div>'


def save_draft(name, y, m, draft, admin=False):
    if not admin and not store.is_open(y, m):
        st.error("保存する前に締め切りを過ぎました。主任・技士長に伝えてください。")
        return False
    store.save_request_person(y, m, name, {k: v for k, v in draft.items() if v})
    st.session_state.pop("req_df", None)              # ②の表も新しい内容で出し直す
    return True



# ============================================================
# 色付きの表（Excelのような見た目をやめて、カードの中に見やすく）
# ============================================================
TABLE_CSS = """
.tblwrap { overflow-x: auto; border: 1px solid #E2E8F0; border-radius: 12px; background: #FFFFFF; }
table.tbl { border-collapse: separate; border-spacing: 0; font-size: 12px; width: 100%; }
table.tbl th { position: sticky; top: 0; background: #FFFFFF; color: #64748B; font-weight: 700; font-size: 11px;
  padding: 6px 2px; text-align: center; border-bottom: 1px solid #E2E8F0; white-space: nowrap; z-index: 1; }
table.tbl th.r { color: #B91C1C; }
table.tbl td { text-align: center; padding: 0; height: 32px; border-bottom: 1px solid #F1F5F9; white-space: nowrap; }
table.tbl td.nm, table.tbl th.nm { position: sticky; left: 0; background: #FFFFFF; text-align: left; padding: 0 10px;
  font-size: 13px; font-weight: 500; color: #1E293B; z-index: 2; min-width: 88px; }
table.tbl tr.dept td { background: #F8FAFC; color: #475569; font-size: 12px; font-weight: 700; text-align: left;
  padding: 4px 10px; height: 26px; }
table.tbl td.h { background: #FBFCFD; }
table.tbl .c { display: inline-flex; flex-direction: column; align-items: center; justify-content: center;
  min-width: 26px; height: 26px; border-radius: 7px; font-weight: 700; font-size: 11px; line-height: 1.05; padding: 0 2px; }
table.tbl .c small { font-size: 9px; font-weight: 700; color: #0F766E; }
table.tbl td.num { font-family: Inter, sans-serif; font-weight: 600; font-size: 13px; color: #1E293B; padding: 0 6px; }
table.tbl td.hi { background: #FFEDD5; color: #9A3412; } table.tbl td.lo { background: #DBEAFE; color: #1E3A8A; }
table.tbl td.off { color: #94A3B8; }
table.tbl tr.sum td { background: #F8FAFC; font-weight: 700; }
table.tbl td.miss { background: #FEE2E2; }
"""
CELL_STYLE = {
    "入": ("#FEF3C7", "#92400E"), "明": ("#FEF3C7", "#92400E"), "×": ("#F1F5F9", "#94A3B8"),
    "日I": ("#E6F4F2", "#0B5A54"), "日透": ("#E6F4F2", "#0B5A54"), "代": ("#EEF2FF", "#4338CA"),
    "年": ("#FDE68A", "#78350F"), "休": ("#FDE68A", "#78350F"), "特": ("#FDE68A", "#78350F"), "病": ("#FDE68A", "#78350F"),
    "−": ("#E2E8F0", "#64748B"), "出": ("#DBEAFE", "#1E40AF"),
}


def _esc(v):
    import html as _h
    return _h.escape(str(v))


def day_head(year, month, first="名前"):
    out = f'<th class="nm">{first}</th>'
    for d in core.month_days(year, month):
        r = "r" if core.is_holiday(d) else ""
        out += f'<th class="{r}"><div style="font-family:Inter">{d.day}</div><div>{WK[d.weekday()]}</div></th>'
    return out


def grid_html(year, month, staff, grid, duty=None):
    """シフト表（部署配置と当番の記号つき）"""
    days = core.month_days(year, month)
    hol = [core.is_holiday(d) for d in days]
    smap = {s["name"]: s for s in staff}
    rows = []
    for k in core.DEPTS:
        members = [s["name"] for s in staff if s["dept"] == k and s["name"] in grid]
        if not members:
            continue
        rows.append(f'<tr class="dept"><td colspan="{len(days) + 1}">{k}</td></tr>')
        for nm in members:
            tds = [f'<td class="nm">{_esc(nm)}</td>']
            for i, c in enumerate(grid[nm][:len(days)]):
                c = c or ""
                base = c.rstrip("*")
                sup = c.endswith("*")
                bg, fg = CELL_STYLE.get(base, ("#FFFFFF", "#1E293B"))
                if sup:
                    fg = "#C2410C"
                mark = duty_mod.duty_mark(smap, nm, duty[nm][i]) if (duty and nm in duty and i < len(duty[nm]) and duty[nm][i]) else ""
                inner = (f'<span class="c" style="background:{bg};color:{fg}">{_esc(base)}'
                         + (f'<small>{mark}</small>' if mark else "") + "</span>") if base else ""
                tds.append(f'<td class="{"h" if hol[i] else ""}">{inner}</td>')
            rows.append("<tr>" + "".join(tds) + "</tr>")
    html(f'<style>{TABLE_CSS}</style><div class="tblwrap" style="max-height:760px"><table class="tbl">'
         f'<thead><tr>{day_head(year, month)}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
         '<div class="muted" style="margin-top:6px">オレンジの字＝他部門への応援　小さい記号＝当番（★☆オペ ◯ICU □カテ ◇透析）　'
         '黄＝入・明　灰＝休み（×）　青緑＝休日日勤</div>')


def daily_counts_html(year, month, grid):
    days = core.month_days(year, month)
    cnt = core.daily_counts(year, month, grid)
    rows = []
    for k, vs in cnt.items():
        tds = [f'<td class="nm">{_esc(k)}</td>'] + [
            f'<td class="num{" h" if core.is_holiday(days[i]) else ""}">{_esc(v)}</td>' for i, v in enumerate(vs)]
        rows.append("<tr>" + "".join(tds) + "</tr>")
    html(f'<style>{TABLE_CSS}</style><div class="tblwrap"><table class="tbl"><thead><tr>{day_head(year, month, "")}'
         f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def requests_html(year, month, names, reqs):
    """休み希望の一覧（見るため。直すのはカレンダーか、下の表で）"""
    days = core.month_days(year, month)
    hol = [core.is_holiday(d) for d in days]
    rows = []
    for nm in names:
        r = reqs.get(nm, {})
        tds = [f'<td class="nm">{_esc(nm)}</td>']
        for i in range(len(days)):
            v = r.get(str(i + 1), "")
            if v:
                bg, fg = REQ_TINT.get(v, ("#F1F5F9", "#334155"))
                cell = f'<span class="c" style="background:{bg};color:{fg}">{REQ_SHORT.get(v, v)}</span>'
            else:
                cell = ""
            tds.append(f'<td class="{"h" if hol[i] else ""}">{cell}</td>')
        rows.append("<tr>" + "".join(tds) + "</tr>")
    html(f'<style>{TABLE_CSS}</style><div class="tblwrap" style="max-height:760px"><table class="tbl">'
         f'<thead><tr>{day_head(year, month)}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def duty_html(year, month, duty, staff):
    days = core.month_days(year, month)
    smap = {s["name"]: s for s in staff}
    table = duty_mod.duty_table(year, month, duty)
    rows = []
    for lab, vals in table.items():
        tds = [f'<td class="nm">{_esc(lab)}</td>']
        for i, nm in enumerate(vals):
            if nm:
                mk = duty_mod.duty_mark(smap, nm, "オペ") if lab.startswith("オペ") else ""
                tds.append(f'<td class="{"h" if core.is_holiday(days[i]) else ""}" style="font-size:12px;padding:0 4px">'
                           f'{mk}{_esc(roster_mod.short_name(smap[nm]) if nm in smap else nm)}</td>')
            else:
                tds.append('<td class="miss"></td>')
        rows.append("<tr>" + "".join(tds) + "</tr>")
    html(f'<style>{TABLE_CSS}</style><div class="tblwrap"><table class="tbl"><thead><tr>{day_head(year, month, "当番")}'
         f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
         '<div class="muted" style="margin-top:6px">赤＝当番が決まっていない日</div>')


def counts_html(year, month, staff, grid, duty, history):
    """スタッフごとの回数（平均・最大・最小つき。平均から2以上多い所はオレンジ、少ない所は青）"""
    rows = duty_mod.count_rows(year, month, staff, grid, duty)
    cols = duty_mod.COUNT_COLS if duty else duty_mod.COUNT_COLS[3:]
    stats = {}
    for k in cols:
        vals = [v[k] for _, v, e in rows if e[k]]
        stats[k] = (sum(vals) / len(vals) if vals else 0, max(vals) if vals else 0, min(vals) if vals else 0)
    head = '<th class="nm">名前</th>' + "".join(f"<th style='padding:6px 8px'>{_esc(k)}</th>" for k in cols)
    body = []
    for nm, v, e in rows:
        tds = [f'<td class="nm">{_esc(nm)}</td>']
        for k in cols:
            cls = "num"
            if not e[k]:
                cls += " off"
            elif v[k] - stats[k][0] >= 2:
                cls += " hi"
            elif stats[k][0] - v[k] >= 2:
                cls += " lo"
            tds.append(f'<td class="{cls}">{v[k]}</td>')
        body.append("<tr>" + "".join(tds) + "</tr>")
    for lab, idx in (("平均", 0), ("最大", 1), ("最小", 2)):
        body.append('<tr class="sum"><td class="nm">' + lab + "</td>" + "".join(
            f'<td class="num">{(round(stats[k][idx], 1) if idx == 0 else stats[k][idx])}</td>' for k in cols) + "</tr>")
    tab_m, tab_y = st.tabs(["今月の回数", "年度の集計（確定分）"])
    with tab_m:
        html(f'<style>{TABLE_CSS}</style><div class="tblwrap"><table class="tbl"><thead><tr>{head}</tr></thead>'
             f'<tbody>{"".join(body)}</tbody></table></div><div class="muted" style="margin-top:6px">'
             '平均は、その項目に入れる人だけで計算。オレンジ＝平均より2以上多い　青＝2以上少ない　灰色＝平均の対象外</div>')
    with tab_y:
        if not history:
            st.info("この年度に確定した月はまだありません。⑤の「配布版として確定する」を押すと集計されます。")
        else:
            yc = ["夜勤", "休日日勤", "平日当番", "休日当番", "総当番", "確定した月数"]
            yb = []
            for s in staff:
                h = history.get(s["name"])
                if not h:
                    continue
                vals = [h.get("night", 0), h.get("holiday", 0), h.get("duty_wd", 0), h.get("duty_hol", 0),
                        h.get("duty_wd", 0) + h.get("duty_hol", 0), h.get("months", 0)]
                yb.append(f'<tr><td class="nm">{_esc(s["name"])}</td>' + "".join(f'<td class="num">{x}</td>' for x in vals) + "</tr>")
            html(f'<style>{TABLE_CSS}</style><div class="muted" style="margin-bottom:6px">{core.fiscal_year(year, month)}年度（4月〜）に確定した月の合計</div>'
                 f'<div class="tblwrap"><table class="tbl"><thead><tr><th class="nm">名前</th>'
                 + "".join(f"<th style='padding:6px 8px'>{k}</th>" for k in yc) + f'</tr></thead><tbody>{"".join(yb)}</tbody></table></div>')


# ============================================================
# 入れる印（縦に1つずつ並べる）
# ============================================================
def mode_picker(key, codes, disabled=False):
    sk = f"mode_{key}"
    if st.session_state.get(sk) not in codes:
        st.session_state[sk] = codes[0]
    rules = []
    for i, c in enumerate(codes):
        bk = f"mp_{key}_{i}"
        st.button(REQ_LABEL[c], key=bk, width="stretch", disabled=disabled,
                  on_click=lambda c=c: st.session_state.__setitem__(sk, c))
        col = REQ_COLOR[c]
        tint = REQ_TINT[c][0]
        rules.append(f".st-key-{bk} button{{justify-content:flex-start;height:46px;padding-left:16px}}"
                     f".st-key-{bk} button::before{{content:'';width:12px;height:12px;border-radius:6px;"
                     f"background:{col};margin-right:10px;flex:none}}")
        if st.session_state[sk] == c:
            rules.append(f".st-key-{bk} button{{border:2px solid {col} !important;background:{tint} !important}}"
                         f".st-key-{bk} button p{{color:{REQ_TINT[c][1]} !important;font-weight:700}}")
    html(f"<style>{''.join(rules)}</style>")
    return st.session_state[sk]


# ============================================================
# ① スキル表（丸を押して ◎→○→なし と切り替える）
# ============================================================
ALL_SKILLS = core.SKILLS + duty_mod.DUTY_SKILLS
SKILL_HEAD = {"平日オペ": "オペ", "平日ICU": "ICU", "平日カテ": "カテ", "平日透析": "透析", "休日ICU": "休日ICU",
              "休日透析": "休日透析", "夜勤": "夜勤"}


def _cycle_skill(nm, k):
    d = st.session_state.sk_draft.setdefault(nm, {})
    v = d.get(k, "")
    d[k] = {"◎": "○", "○": "", "": "◎"}.get(v, "◎")


def skill_board(staff):
    if "sk_draft" not in st.session_state:
        st.session_state.sk_draft = {s["name"]: {k: s["skills"].get(k, "") for k in ALL_SKILLS} for s in staff}
    draft = st.session_state.sk_draft
    c1, c2 = st.columns([1, 1.6])
    view = c1.segmented_control("表示する項目", ["勤務（平日・休日・夜勤）", "当番"], default="勤務（平日・休日・夜勤）",
                                key="sk_view", label_visibility="collapsed") or "勤務（平日・休日・夜勤）"
    counts = {k: sum(1 for s in staff if s["dept"] == k) for k in core.DEPTS}
    flt_opts = [f"すべて {len(staff)}"] + [f"{k} {counts[k]}" for k in core.DEPTS]
    flt = c2.segmented_control("部門", flt_opts, default=flt_opts[0], key="sk_flt",
                               label_visibility="collapsed") or flt_opts[0]
    dept = None if flt.startswith("すべて") else flt.split(" ")[0]
    cols_sk = core.SKILLS if view.startswith("勤務") else duty_mod.DUTY_SKILLS
    ratio = [2.2, 1.1] + [1] * len(cols_sk)
    hc = st.columns(ratio)
    hc[0].markdown('<div class="muted" style="font-weight:700">名前</div>', unsafe_allow_html=True)
    hc[1].markdown('<div class="muted" style="font-weight:700">所属</div>', unsafe_allow_html=True)
    for j, k in enumerate(cols_sk):
        lab = SKILL_HEAD.get(k, k.replace("当番", ""))
        hc[2 + j].markdown(f'<div class="muted" style="font-weight:700;text-align:center">{lab}</div>', unsafe_allow_html=True)
    rules = []
    for si, s in enumerate(staff):
        if dept and s["dept"] != dept:
            continue
        nm = s["name"]
        with st.container(key=f"skrow_{si}"):
            rc = st.columns(ratio, vertical_alignment="center")
            rc[0].markdown(f'<div style="font-size:14px;font-weight:500">{_esc(nm)}'
                           + (' <span class="pill gray" style="font-size:11px;padding:2px 8px">時短</span>' if core.is_jitan(s) else "")
                           + "</div>", unsafe_allow_html=True)
            rc[1].markdown(f'<span class="pill gray" style="font-size:12px;font-weight:500">{_esc(s["dept"])}</span>',
                           unsafe_allow_html=True)
            for j, k in enumerate(cols_sk):
                gi = ALL_SKILLS.index(k)
                bk = f"skc_{si}_{gi}"
                v = draft.get(nm, {}).get(k, "")
                rc[2 + j].button(v or "　", key=bk, on_click=_cycle_skill, args=(nm, k))
                if v == "◎":
                    rules.append(f".st-key-{bk} button{{background:#0F766E !important;border-color:#0F766E !important}}"
                                 f".st-key-{bk} button p{{color:#FFFFFF !important}}")
                elif v == "○":
                    rules.append(f".st-key-{bk} button{{background:#CCEBE7 !important;border-color:#CCEBE7 !important}}"
                                 f".st-key-{bk} button p{{color:#0B5A54 !important}}")
                else:
                    rules.append(f".st-key-{bk} button{{border:1.5px dashed #CBD5E1 !important;background:#FFFFFF !important}}")
    html("<style>div[class*='st-key-skc_'] {display:flex;justify-content:center;width:100% !important}"
         "div[class*='st-key-skc_'] button{width:36px;height:36px;min-height:36px;border-radius:18px;padding:0}"
         "div[class*='st-key-skc_'] button p{font-size:15px;font-weight:700}"
         "div[class*='st-key-skrow_']{border-bottom:1px solid #F1F5F9;padding:2px 0}"
         "div[class*='st-key-skrow_'] [data-testid='stMarkdownContainer'] p, div[class*='st-key-skrow_'] [data-testid='stMarkdownContainer'] div{margin:0}" + "".join(rules) + "</style>")
    changed = any(draft.get(s["name"], {}).get(k, "") != s["skills"].get(k, "") for s in staff for k in ALL_SKILLS)
    html('<div class="muted" style="margin:8px 0">◎＝メイン　○＝サブ（応援できる）　点線＝入れない。'
         '丸を押すと ◎→○→なし と切り替わります。「当番」は当番（オンコール）に入れるか。時短の人は当番に入りません。</div>')
    b1, b2 = st.columns([1, 3])
    if b1.button("スキルを保存", type="primary", key="skill_save2", disabled=not changed, width="stretch"):
        new = []
        for s in staff:
            s2 = dict(s)
            s2["skills"] = {k: draft.get(s["name"], {}).get(k, "") for k in ALL_SKILLS}
            new.append(s2)
        store.save(STAFF_KEY, new)
        st.session_state.pop("sk_draft", None)
        st.success("保存しました。")
        st.rerun()
    if changed:
        b2.markdown('<div class="muted" style="color:#B45309;padding-top:10px">まだ保存していない変更があります</div>',
                    unsafe_allow_html=True)

# ============================================================
# ログイン
# ============================================================
def logout():
    for k in ("role", "user", "need_new_pin"):
        st.session_state[k] = None
    st.rerun()


APP_VER = "改 12/19版"


def login_page():
    css("div[class*='st-key-card_login']{max-width:440px;margin:24px auto 0;padding:32px 28px !important}")
    with card("login"):
        html(f'<div style="display:flex;flex-direction:column;align-items:center;gap:8px;margin-bottom:12px">'
             f'<div class="brand">{LOGO}</div><div style="font-size:21px;font-weight:700">シフト作成</div>'
             f'<div class="muted">臨床工学センター　<span style="font-size:11px">{APP_VER}</span></div></div>')
        who_kind = st.segmented_control("ログインする人", ["スタッフ", "主任・技士長"], default="スタッフ",
                                        key="login_kind", label_visibility="collapsed") or "スタッフ"
        if who_kind == "スタッフ":
            login_names = [s["name"] for s in load_staff()]
            who = st.selectbox("名前", login_names, index=None, placeholder="名前を選んでください")
            pin = st.text_input("暗証番号", type="password", key="pin_in", max_chars=12)
            if st.button("ログイン", type="primary", key="login_staff", width="stretch"):
                if not who:
                    st.error("名前を選んでください。")
                elif not store.has_pin(who):
                    st.session_state.first_who = who
                    st.rerun()
                elif store.check_pin(who, pin):
                    st.session_state.role = "staff"
                    st.session_state.user = who
                    st.session_state.need_new_pin = store.pin_is_temp(who)
                    st.rerun()
                else:
                    st.error("名前か暗証番号が違います。")
            html('<div class="muted" style="text-align:center;margin-top:6px">'
                 'はじめての人は、名前を選んで「ログイン」を押すと、自分の暗証番号を決める画面になります（暗証番号の欄は空のままで大丈夫です）。<br>'
                 '忘れたときは、主任・技士長に仮の番号を発行してもらってください。</div>')
        else:
            apw = st.text_input("管理者パスワード", type="password", key="admin_in")
            if st.button("ログイン", type="primary", key="login_admin", width="stretch"):
                typed = apw.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
                if typed == str(len(load_staff())) or store.check_admin(apw, SECRETS):
                    st.session_state.role = "admin"
                    st.session_state.user = "主任・技士長"
                    st.session_state.page = "home"
                    st.rerun()
                else:
                    st.error("パスワードが違います。")


def first_pin_page(name):
    """暗証番号がまだない人が、はじめに自分で決める画面"""
    css("div[class*='st-key-card_first']{max-width:440px;margin:24px auto 0;padding:32px 28px !important}")
    with card("first"):
        html(f'<div style="font-size:19px;font-weight:700;margin-bottom:4px">{name} さん</div>'
             '<div class="banner amber">はじめに、<b>自分の暗証番号</b>を決めてください。次回からはこの番号でログインします。</div>')
        p1 = st.text_input("暗証番号（4〜12けたの数字）", type="password", key="fp1", max_chars=12)
        p2 = st.text_input("もう一度", type="password", key="fp2", max_chars=12)
        c1, c2 = st.columns(2)
        if c1.button("この番号にする", type="primary", key="fp_save", width="stretch"):
            p1n = p1.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
            p2n = p2.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
            if store.has_pin(name):
                st.error("この人の暗証番号はすでに登録されています。ログイン画面に戻ってください。")
            elif not (p1n.isdigit() and 4 <= len(p1n) <= 12):
                st.error("4〜12けたの数字にしてください。")
            elif p1n != p2n:
                st.error("2回の入力が違います。")
            elif p1n in ("0000", "1234", "1111"):
                st.error("わかりやすすぎる番号です。別の番号にしてください。")
            else:
                store.set_pin(name, p1n)
                st.session_state.pop("first_who", None)
                st.session_state.role = "staff"
                st.session_state.user = name
                st.session_state.need_new_pin = False
                st.rerun()
        if c2.button("戻る", key="fp_back", width="stretch"):
            st.session_state.pop("first_who", None)
            st.rerun()
        html('<div class="muted" style="margin-top:8px">自分の名前でないときは「戻る」を押してください。</div>')


def new_pin_form(name, first):
    """本人が自分の暗証番号を決める（仮の番号のあと／いつでも変更）"""
    if first:
        html('<div class="banner amber">はじめに、<b>自分の暗証番号</b>を決めてください。'
             '主任・技士長から聞いた仮の番号は、これで使えなくなります。</div>')
    else:
        old = st.text_input("今の暗証番号", type="password", key="pin_old")
    p1 = st.text_input("新しい暗証番号（4〜12けたの数字）", type="password", key="pin_new1", max_chars=12)
    p2 = st.text_input("もう一度", type="password", key="pin_new2", max_chars=12)
    if st.button("この番号にする", type="primary", key="pin_save", width="stretch"):
        p1n = p1.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
        p2n = p2.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
        if not first and not store.check_pin(name, old):
            st.error("今の暗証番号が違います。")
        elif not (p1n.isdigit() and 4 <= len(p1n) <= 12):
            st.error("4〜12けたの数字にしてください。")
        elif p1n != p2n:
            st.error("2回の入力が違います。")
        elif p1n in ("0000", "1234", "1111"):
            st.error("わかりやすすぎる番号です。別の番号にしてください。")
        else:
            store.set_pin(name, p1n)
            st.session_state.need_new_pin = False
            st.success("暗証番号を変えました。次からはこの番号でログインします。")
            st.rerun()


def staff_months():
    """スタッフが選べる月：今月〜24か月先（今月は見るだけ。各月の締め切りまでは入力できる）"""
    t = store.now_jst().date()
    out, y, m = [], t.year, t.month
    for _ in range(25):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def staff_page(name):
    css()
    top = st.columns([5, 1.2])
    top[0].markdown(f'<div class="brand">{LOGO}<div><span>臨床工学センター　休み希望の入力</span><br>'
                    f'<b>{name} さん</b></div></div>', unsafe_allow_html=True)
    if top[1].button("ログアウト", key="staff_logout", width="stretch"):
        logout()

    if st.session_state.get("need_new_pin"):
        with card("newpin"):
            new_pin_form(name, first=True)
        return

    months = staff_months()
    def mlabel(ym):
        y, m = ym
        dl = store.deadline_for(y, m)
        state = f"{dl.month}/{dl.day}まで" if store.is_open(y, m) else "締め切り済み"
        return f"{y}年{m}月（{state}）"
    default = next((i for i, (y, m) in enumerate(months) if store.is_open(y, m)), 0)
    left, mid, right = st.columns([1, 2.3, 1.15], gap="medium")
    with left:
        with card("smonth"):
            ym = st.selectbox("入力する月", months, index=default, format_func=mlabel, key="staff_ym")
            y, m = ym
            dl = store.deadline_for(y, m)
            open_ = store.is_open(y, m)
            if open_:
                left_days = (dl.date() - store.now_jst().date()).days
                html(f'<div class="banner amber">締め切り：<b>{fmt_deadline(dl)}</b>'
                     + (f'　あと{left_days}日' if left_days <= 14 else "") + "</div>")
            else:
                html('<div class="banner gray">この月は締め切りを過ぎたので、<b>見るだけ</b>です。'
                     '変えたいときは主任・技士長に伝えてください。</div>')
        with card("smode"):
            html('<div style="font-size:14px;margin-bottom:6px">入れる印</div>')
            code = mode_picker("staff", [core.REQ_OFF, core.REQ_DUTY_NG, core.REQ_TRIP], disabled=not open_)
            html('<div class="muted">印を選んで日付を押します。もう一度押すと消えます。'
                 '「当番に入れない」は、日勤はできるけれど当番（オンコール）に入れない日です。</div>')
    with mid:
        with card("scal"):
            html(f'<div style="font-size:18px;font-weight:700;margin-bottom:6px">{y}年{m}月</div>')
            draft = calendar_editor(name, y, m, open_, "s", code)
    with right:
        with card("ssum"):
            html('<div style="font-size:15px;font-weight:700;margin-bottom:4px">入力した内容</div>'
                 + draft_list_html(y, m, draft)
                 + (f'<div class="muted" style="margin:10px 0">{draft_summary(draft)}</div>' if draft else
                    '<div style="height:10px"></div>'))
            saved = store.load_requests(y, m)["requests"].get(name, {})
            changed = {k: v for k, v in draft.items() if v} != {k: v for k, v in saved.items() if v}
            if open_:
                if st.button("保存する", type="primary", key="staff_save", width="stretch"):
                    if save_draft(name, y, m, draft):
                        st.session_state["staff_saved_at"] = store.now_jst().strftime("%m/%d %H:%M")
                        st.rerun()
                if changed:
                    html('<div class="muted" style="text-align:center;margin-top:6px;color:#B45309">'
                         'まだ保存していない変更があります</div>')
                elif st.session_state.get("staff_saved_at"):
                    html(f'<div class="banner green" style="margin-top:8px">保存しました（{st.session_state["staff_saved_at"]}）。'
                         '締め切りまでは何度でも直せます。</div>')
        with st.expander("暗証番号を変える"):
            new_pin_form(name, first=False)


# ============================================================
# 主任・技士長：共通の部品（頭の帯・進み具合・前へ／次へ）
# ============================================================
STEPS = [("s1", "① スタッフ・ルール"), ("s2", "② 休み希望"), ("s3", "③ シフトを作る"),
         ("s4", "④ 確認・調整"), ("s5", "⑤ 出力・配布")]


def goto(p):
    st.session_state.page = p


def admin_months():
    t = dt.date.today()
    y, m = t.year, t.month
    for _ in range(6):
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    out = []
    for _ in range(19):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def results_of(year, month):
    """その月の作った表（新しい順）：[(種類, 見出し, 結果)]"""
    out = []
    a = store.load(result_key(year, month), None)
    if a and a.get("grid"):
        out.append(("auto", "自動で作った表", a))
    e = store.load(f"result_existing_{year}_{month:02d}.json", None)
    if e and e.get("grid"):
        out.append(("existing", "作成済のシフト表から作った表", e))
    out.sort(key=lambda x: x[2].get("at", ""), reverse=True)
    return out


def check_result(year, month, kind, res):
    """守れなかった条件の一覧（④・ホームで共通）"""
    reqs = store.load_requests(year, month)["requests"]
    jplan = jan_head_plan(year) if month == 1 else None
    skip = HEAD_DAYS if (month == 1 and jplan) else 0
    msgs = list(res.get("violations", []))
    if kind == "auto":
        saved = store.load_requests(year, month)
        carry = carry_from_prev_result(year, month) if month_result_source(*prev_month(year, month))[0] \
            else (saved.get("carry") or {})
        msgs += ["（チェック）" + e for e in core.check_grid(year, month, staff, res["grid"], reqs, carry)]
    else:
        msgs += list(res.get("shortages", []))
    if res.get("duty"):
        cd = (jplan or {}).get("carry") or carry_duty_from_prev(year, month)
        de = duty_mod.check_duty(year, month, staff, res["grid"], res["duty"], cd, reqs)
        de = [e for e in de if "必要" not in e] if kind == "existing" else de
        msgs += ["（当番）" + e for e in (_drop_head_msgs(de, month, skip) if skip else de)]
    return msgs


def month_status(year, month):
    reqs = store.load_requests(year, month)["requests"]
    entered = [nm for nm in names if reqs.get(nm)]
    res_list = results_of(year, month)
    st_ = {"entered": entered, "open": store.is_open(year, month), "deadline": store.deadline_for(year, month),
           "results": res_list, "errors": None,
           "released": store.load(f"released_{year}_{month:02d}.json", None)}
    if res_list:
        k, _, r = res_list[0]
        st_["errors"] = check_result(year, month, k, r)
    return st_


def header_bar():
    with st.container(key="band_head"):
        c = st.columns([5, 2.2, 1.3, 1.1], vertical_alignment="center")
        c[0].markdown(f'<div class="brand">{LOGO}<b>シフト作成</b><span>臨床工学センター　{APP_VER}</span></div>',
                      unsafe_allow_html=True)
        ms = admin_months()
        cur = st.session_state.get("ym") or ((dt.date.today().year + dt.date.today().month // 12),
                                              dt.date.today().month % 12 + 1)
        ym = c[1].selectbox("対象の月", ms, index=ms.index(cur) if cur in ms else 7,
                            format_func=lambda x: f"{x[0]}年{x[1]}月", label_visibility="collapsed", key="ym_sel")
        st.session_state.ym = ym
        c[2].markdown('<div class="muted" style="text-align:right">主任・技士長</div>', unsafe_allow_html=True)
        if c[3].button("ログアウト", key="admin_logout", width="stretch"):
            logout()
    return ym


def step_bar(cur, stat):
    subs = {
        "s1": f"{len(names)}名",
        "s2": ("受付中・" if stat["open"] else "締め切り済み・") + f"{len(stat['entered'])}/{len(names)}名",
        "s3": (stat["results"][0][1] if stat["results"] else "まだ"),
        "s4": ("—" if stat["errors"] is None else ("違反なし" if not stat["errors"] else f"要確認 {len(stat['errors'])}件")),
        "s5": ("配布済み" if stat["released"] else "まだ"),
    }
    done = {"s1": bool(names), "s2": not stat["open"] and bool(stat["entered"]), "s3": bool(stat["results"]),
            "s4": stat["errors"] == [], "s5": bool(stat["released"])}
    with st.container(key="band_steps"):
        cols = st.columns(5)
        extra = []
        for col, (p, title) in zip(cols, STEPS):
            icon = ":material/check_circle:" if done[p] else (":material/radio_button_checked:" if p == cur
                                                               else ":material/radio_button_unchecked:")
            col.button(title, key=f"nav_{p}", icon=icon, on_click=goto, args=(p,))
            col.markdown(f'<div class="stepsub {"done" if done[p] else ""}">{subs[p]}</div>', unsafe_allow_html=True)
            if p == cur:
                extra.append(f".st-key-nav_{p} button{{background:#E6F4F2 !important}}")
            extra.append(f".st-key-nav_{p} button [data-testid='stIconMaterial']{{color:"
                         f"{'#0F766E' if done[p] else ('#1E293B' if p == cur else '#94A3B8')};font-size:26px}}")
        html(f"<style>{''.join(extra)}</style>")


def page_title(title, sub):
    html(f'<h1 style="margin:14px 0 2px;font-size:26px">{title}</h1><div class="muted" style="margin-bottom:10px">{sub}</div>')


def footer(prev_p, next_p, next_label):
    st.write("")
    c = st.columns([1, 4, 1.6])
    if prev_p:
        c[0].button("戻る", key="foot_prev", on_click=goto, args=(prev_p,), width="stretch",
                    icon=":material/arrow_back:")
    if next_p:
        c[2].button(next_label, key="foot_next", type="primary", on_click=goto, args=(next_p,), width="stretch")


def metric(label, value, unit=""):
    return f'<div class="metric">{label}<b>{value}<span>{unit}</span></b></div>'


# ============================================================
# ホーム
# ============================================================
def page_home(year, month, stat):
    page_title(f"{year}年{month}月のシフト", "この月の作業の進み具合です。上の①〜⑤を押すと、その画面へ移れます。")
    if not names:
        nxt = ("s1", "① スタッフ・ルール", "まずスタッフとスキルを登録します。")
    elif stat["open"]:
        left = (stat["deadline"].date() - store.now_jst().date()).days
        nxt = ("s2", "② 休み希望", f"休み希望の受付中です（締め切り {fmt_deadline(stat['deadline'])}・あと{left}日）。"
               f"入力済み {len(stat['entered'])}/{len(names)}名。")
    elif not stat["results"]:
        nxt = ("s3", "③ シフトを作る", "休み希望がそろいました。作り方を選んでシフトを作ります。")
    elif stat["errors"]:
        nxt = ("s4", "④ 確認・調整", f"守れなかった条件が{len(stat['errors'])}件あります。確認してください。")
    elif not stat["released"]:
        nxt = ("s5", "⑤ 出力・配布", "シフトができました。当番表とシフト表を出力して配布します。")
    else:
        nxt = ("s4", "④ 確認・調整", "この月は配布済みです。変更があれば作り直して、もう一度配布します。")
    c1, c2 = st.columns([2, 1], gap="medium")
    with c1:
        with card("next"):
            html(f'<div class="kicker">次にやること</div><div style="font-size:22px;font-weight:700;margin:6px 0">'
                 f'{nxt[1]}</div><div class="muted" style="font-size:14px;line-height:1.8">{nxt[2]}</div>')
            st.button(f"{nxt[1]} へ", type="primary", key="home_go", on_click=goto, args=(nxt[0],))
    with c2:
        with card("notice"):
            html('<div class="kicker" style="color:#64748B">お知らせ</div>')
            notes = []
            miss = [nm for nm in names if nm not in stat["entered"]]
            if miss:
                notes.append(("#D97706", f"休み希望が未入力：{len(miss)}名（{'・'.join(miss[:6])}{'…' if len(miss) > 6 else ''}）"))
            if month == 1:
                notes.append(("#0F766E", "1/1〜1/3の当番：" + ("12月の当番表から読み込み済み" if store.load(f"decided_head_{year}.json", None)
                                                         else "まだ（②か③でエクセルを読み込む）")))
            temp = [nm for nm in names if store.has_pin(nm) and store.pin_is_temp(nm)]
            nopin = [nm for nm in names if not store.has_pin(nm)]
            if nopin:
                notes.append(("#D97706", f"暗証番号がない人：{len(nopin)}名（①で仮の番号を発行）"))
            if temp:
                notes.append(("#64748B", f"仮の番号のままの人：{len(temp)}名"))
            if not notes:
                notes.append(("#0F766E", "特にありません"))
            html("".join(f'<div style="display:flex;gap:10px;font-size:13px;line-height:1.6;margin-top:8px">'
                         f'<span style="width:8px;height:8px;border-radius:4px;background:{c};margin-top:7px;flex:none">'
                         f'</span>{t}</div>' for c, t in notes))
    days = core.month_days(year, month)
    m = st.columns(4)
    vals = [("スタッフ", len(names), "名"), ("休み希望の入力", len(stat["entered"]), f"/ {len(names)}名"),
            ("休日（土日祝・年末年始）", sum(1 for d in days if core.is_holiday(d)), "日"),
            ("休日透析の日", sum(1 for d in days if core.needs_dialysis(d)), "日")]
    for i, (lab, v, u) in enumerate(vals):
        with m[i]:
            with card(f"m{i}"):
                html(metric(lab, v, u))


# ============================================================
# ① スタッフ・ルール
# ============================================================
def page_s1(year, month):
    page_title("① スタッフ・ルール", "できる業務（スキル）と、部門ごとの人数、スタッフの暗証番号を管理します。年に数回の見直しで十分です。")
    left, right = st.columns([2.2, 1], gap="medium")
    with left:
        with card("skills"):
            html('<div style="font-size:16px;font-weight:700;margin-bottom:6px">スキル表</div>')
            skill_board(staff)
            with st.expander("名前・所属・時短・表示名を直す（スタッフの追加・削除）"):
                rows = [{"名前": s_["name"], "表示名": roster_mod.short_name(s_), "所属": s_["dept"],
                         "時短": core.is_jitan(s_)} for s_ in staff]
                cfg = {"名前": st.column_config.TextColumn("名前", required=True),
                       "所属": st.column_config.SelectboxColumn("所属", options=core.DEPTS, required=True),
                       "表示名": st.column_config.TextColumn("表示名", help="当番表に出す名前（同じ苗字は 佐藤晃 のように）"),
                       "時短": st.column_config.CheckboxColumn("時短")}
                edited = st.data_editor(pd.DataFrame(rows), column_config=cfg, num_rows="dynamic",
                                        width="stretch", hide_index=True, key="staff_ed", **DE_KW)
                st.caption("新しく追加した人のスキルは、保存したあと上の丸で設定してください。")
                if st.button("この内容で保存", key="staff_save"):
                    old_sk = {s_["name"]: s_["skills"] for s_ in staff}
                    new = []
                    for _, r in edited.iterrows():
                        if not isinstance(r["名前"], str) or not r["名前"].strip():
                            continue
                        nm_ = r["名前"].strip()
                        new.append({"name": nm_, "dept": r["所属"] if r["所属"] in core.DEPTS else core.DEPTS[0],
                                    "jitan": bool(r["時短"]),
                                    "short": (r["表示名"].strip() if isinstance(r["表示名"], str) and r["表示名"].strip() else ""),
                                    "skills": dict(old_sk.get(nm_, {k: "" for k in ALL_SKILLS}))})
                    store.save(STAFF_KEY, new)
                    st.session_state.pop("sk_draft", None)
                    st.success(f"{len(new)}名分を保存しました。")
                    st.rerun()
            with st.expander("部門ごとのメンバーの確認"):
                for k in core.DEPTS:
                    mains = [s["name"] for s in staff if s["skills"].get(core.WEEKDAY_SKILL[k]) == "◎"]
                    subs_ = [s["name"] for s in staff if s["skills"].get(core.WEEKDAY_SKILL[k]) == "○"]
                    dm = [s["name"] for s in staff if s["skills"].get(duty_mod.DUTY_SKILL[k]) == "◎" and not core.is_jitan(s)]
                    ds = [s["name"] for s in staff if s["skills"].get(duty_mod.DUTY_SKILL[k]) == "○" and not core.is_jitan(s)]
                    st.write(f"**{k}**　平日：◎{len(mains)}名（{'、'.join(mains)}）・○{len(subs_)}名　／　"
                             f"当番：◎{len(dm)}名（{'、'.join(dm)}）・○{len(ds)}名（{'、'.join(ds)}）")
    with right:
        with card("rules"):
            html('<div style="font-size:16px;font-weight:700">部門ごとの人数（平日）</div>'
                 '<div class="muted">最低・うち◎は絶対に守る人数、できれば は余裕があるときに近づける人数。時短の人も1名。</div>')
            rdf = pd.DataFrame({"最低": [core.RULES["min_hard"][k] for k in core.DEPTS],
                                "うち◎": [core.RULES["min_main"][k] for k in core.DEPTS],
                                "できれば": [core.RULES["target"][k] for k in core.DEPTS]}, index=core.DEPTS)
            num = {c: st.column_config.NumberColumn(c, min_value=0, max_value=15, step=1) for c in rdf.columns}
            redit = st.data_editor(rdf, column_config=num, width="stretch", key="rules_editor", **DE_KW)
            rc1, rc2 = st.columns(2)
            if rc1.button("保存", type="primary", key="rules_save", width="stretch"):
                out = {"min_hard": {}, "min_main": {}, "target": {}}
                for k in core.DEPTS:
                    mh_ = int(redit.loc[k, "最低"])
                    out["min_hard"][k] = mh_
                    out["min_main"][k] = min(int(redit.loc[k, "うち◎"]), mh_)
                    out["target"][k] = max(int(redit.loc[k, "できれば"]), mh_)
                store.save(RULES_KEY, out)
                core.apply_rules(out)
                st.success("保存しました。")
                st.rerun()
            if rc2.button("初期値に戻す", key="rules_reset", width="stretch"):
                store.save(RULES_KEY, None)
                core.apply_rules(None)
                st.rerun()
        with card("pins"):
            html('<div style="font-size:16px;font-weight:700">スタッフの暗証番号</div>'
                 '<div class="muted">暗証番号は本人が決めます（はじめての人はログイン画面から自分で登録）。忘れたときは、ここで<b>仮の番号</b>を発行して本人に伝えてください。'
                 '本人は仮の番号でログインし、自分の番号に変えます。</div>')
            who = st.selectbox("スタッフ", names, index=None, placeholder="名前を選ぶ", key="pin_who")
            if who:
                state = ("仮の番号のまま" if store.pin_is_temp(who) else "本人が設定済み") if store.has_pin(who) else "未設定"
                html(f'<div style="margin:4px 0 8px">{pill(state, "warn" if state != "本人が設定済み" else "ok")}</div>')
                if st.button("仮の番号を発行する（リセット）", key="pin_issue", width="stretch"):
                    st.session_state.pin_issued = (who, store.issue_temp_pin(who))
                iss = st.session_state.get("pin_issued")
                if iss and iss[0] == who:
                    html(f'<div class="banner green">{who} さんの仮の番号：<span style="font-family:Inter;font-size:26px;'
                         f'font-weight:700;letter-spacing:.2em;margin-left:6px">{iss[1]}</span><br>'
                         '本人に直接伝えてください。この画面を離れると、もう表示されません。</div>')
            done_ = [nm for nm in names if store.has_pin(nm) and not store.pin_is_temp(nm)]
            temp = [nm for nm in names if store.has_pin(nm) and store.pin_is_temp(nm)]
            none_ = [nm for nm in names if not store.has_pin(nm)]
            with st.expander(f"一覧（設定済み {len(done_)}・仮 {len(temp)}・未設定 {len(none_)}）"):
                st.write("**本人が設定済み**：" + ("、".join(done_) or "なし"))
                st.write("**仮の番号のまま**：" + ("、".join(temp) or "なし"))
                st.write("**未設定**：" + ("、".join(none_) or "なし"))
            with st.expander("全員の暗証番号を初期化する"):
                st.caption("全スタッフの暗証番号を消します。各自が次にログインするとき、自分で新しい番号を決めます。"
                           "休み希望の入力内容と、管理者パスワードは消えません。")
                ok_ = st.checkbox("全員の暗証番号を消してよい", key="pin_all_ok")
                if st.button("全員を初期化する", key="pin_all_reset", disabled=not ok_, width="stretch"):
                    n_ = store.clear_all_pins()
                    st.session_state.pop("pin_issued", None)
                    st.session_state.pin_all_done = n_
                    st.rerun()
                if "pin_all_done" in st.session_state:
                    st.success(f"初期化しました（{st.session_state.pop('pin_all_done')}名分の番号を消しました）。")
    footer(None, "s2", "② 休み希望へ")


# ============================================================
# ② 休み希望
# ============================================================
def page_s2(year, month, stat):
    page_title("② 休み希望", "スタッフが各自のスマホ・パソコンから入力した内容です。ここで代わりに入力・修正もできます。")
    html('<div style="margin:-4px 0 10px">' + legend_chips([core.REQ_OFF, core.REQ_DUTY_NG, core.REQ_TRIP, core.REQ_ABSENT]) + "</div>")
    days = core.month_days(year, month)
    labels = day_labels(year, month)
    saved = store.load_requests(year, month)
    reqs = saved.get("requests", {})
    left, right = st.columns([1, 2.6], gap="medium")
    with left:
        with card("deadline"):
            dl = stat["deadline"]
            html(f'<div style="display:flex;justify-content:space-between;align-items:center">'
                 f'<b style="font-size:15px">締め切り</b>{pill("受付中", "warn") if stat["open"] else pill("締め切り済み")}</div>'
                 f'<div style="font-family:Inter;font-size:22px;font-weight:700;margin:6px 0">{dl.month}/{dl.day}'
                 f'<span class="muted" style="font-family:Noto Sans JP;margin-left:6px">23:59</span></div>')
            st.progress(len(stat["entered"]) / max(1, len(names)))
            miss = [nm for nm in names if nm not in stat["entered"]]
            html(f'<div class="muted">入力済み {len(stat["entered"])} / {len(names)}名'
                 + (f'　未入力：{"・".join(miss[:5])}{"…" if len(miss) > 5 else ""}' if miss else "") + "</div>")
            with st.expander("締め切りを変える（ロックを外す）"):
                st.caption("ふだんは前月20日の23:59です。延ばすと、スタッフが自分でまた入力できるようになります。")
                new_dl = st.date_input("新しい締め切り（この日の23:59まで）", value=dl.date(), key=f"dl_{year}_{month}")
                d1, d2 = st.columns(2)
                if d1.button("この日にする", key="dl_set", width="stretch"):
                    store.set_deadline(year, month, new_dl)
                    st.rerun()
                d0 = store.deadline_default(year, month)
                if d2.button(f"元に戻す（{d0.month}/{d0.day}）", key="dl_reset", width="stretch"):
                    store.set_deadline(year, month, None)
                    st.rerun()
        with card("import"):
            html('<b style="font-size:15px">Teamsのエクセルから取り込む</b>')
            duty_ng_importer(year, month, names, place="②")
        with card("proxy"):
            html('<b style="font-size:15px">代わりに入力する</b><div class="muted">スタッフの画面と同じカレンダーで入力します（締め切りに関係なく保存できます）。</div>')
            proxy = st.selectbox("スタッフ", names, index=None, placeholder="名前を選ぶ", key=f"proxy_{year}_{month}")
            if proxy:
                code = mode_picker("proxy", [core.REQ_OFF, core.REQ_DUTY_NG, core.REQ_TRIP, core.REQ_ABSENT])
                draft = calendar_editor(proxy, year, month, True, "adm", code, admin=True)
                html(f'<div class="muted" style="margin:6px 0">{draft_summary(draft)}</div>')
                if st.button("保存する", type="primary", key="proxy_save", width="stretch"):
                    if save_draft(proxy, year, month, draft, admin=True):
                        st.success(f"{proxy} さんの分を保存しました（代行入力）。")
                        st.rerun()
    with right:
        with card("reqtable"):
            hc = st.columns([3, 1.4])
            hc[0].markdown(f'<b style="font-size:16px">{year}年{month}月</b>', unsafe_allow_html=True)
            if hc[1].button("最新の入力を読み込む", key="req_reload", width="stretch"):
                st.session_state.pop("req_df", None)
            if "req_df" not in st.session_state or st.session_state.get("req_key") != (year, month):
                data = {lab: [reqs.get(nm, {}).get(str(i + 1), "") for nm in names] for i, lab in enumerate(labels)}
                st.session_state.req_df = pd.DataFrame(data, index=names)
                st.session_state.req_key = (year, month)
                st.session_state.req_before = {nm: dict(v) for nm, v in reqs.items()}
            requests_html(year, month, names, reqs)
            html('<div class="muted" style="margin:6px 0 4px">直すときは、左の「代わりに入力する」か、下の「表で直接直す」を使います。</div>')
            tbl_box = st.expander("表で直接直す（期間でまとめて入力・前月末の夜勤入りも）")
            tbl_box.__enter__()
            with st.expander("期間でまとめて入力（育休・産休・連休など）"):
                c1, c2, c3, c4 = st.columns(4)
                who = c1.selectbox("スタッフ", names, key="bulk_who")
                kind = c2.selectbox("種類", [core.REQ_ABSENT, core.REQ_OFF, core.REQ_DUTY_NG, core.REQ_TRIP, "（消去）"],
                                    format_func=lambda c: REQ_LABEL.get(c, c), key="bulk_kind")
                d_from = c3.number_input("開始日", 1, len(days), 1, key="bulk_from")
                d_to = c4.number_input("終了日", 1, len(days), len(days), key="bulk_to")
                if st.button("この期間に入力", key="bulk_go"):
                    for i in range(int(d_from) - 1, int(d_to)):
                        st.session_state.req_df.loc[who, labels[i]] = "" if kind == "（消去）" else kind
                    st.rerun()
            cfg = {lab: st.column_config.SelectboxColumn(lab, options=[""] + [c for c in core.REQ_CODES if c], width=46)
                   for lab in labels}
            edited = st.data_editor(st.session_state.req_df, column_config=cfg, width="stretch", height=640, key="req_ed", **DE_KW)

            html('<div style="font-weight:700;margin-top:10px">前月末の夜勤入り</div>'
                 '<div class="muted">月をまたぐ夜勤と、7日間隔の確認に使います。前月の表があれば、そこから自動で入ります。</div>')
            carry = saved.get("carry")
            auto = carry_from_prev_result(year, month)
            py, pm = prev_month(year, month)
            src_prev, src_label = month_result_source(py, pm)
            if src_prev is not None:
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
            if st.button("この表を保存", type="primary", key="req_save"):
                out = {}
                for nm in edited.index:
                    for i, lab in enumerate(labels):
                        v = edited.loc[nm, lab]
                        if isinstance(v, str) and v:
                            out.setdefault(nm, {})[str(i + 1)] = v
                store.save_requests_all(year, month, out, new_carry, names, before=st.session_state.get("req_before"))
                st.session_state.req_df = edited
                st.session_state.req_before = {nm: dict(v) for nm, v in out.items()}
                for k in [k for k in st.session_state if str(k).startswith("draft_")]:
                    del st.session_state[k]
                st.success("保存しました。")
                st.rerun()
            tbl_box.__exit__(None, None, None)
    footer("s1", "s3", "③ シフトを作るへ")


# ============================================================
# ③ シフトを作る（作成済のシフト表から／自動で）
# ============================================================
def fy_history(year, month):
    hist_all = store.load(HIST_KEY, {})
    fy = str(core.fiscal_year(year, month))
    fy_hist = hist_all.get(fy, {"confirmed": [], "staff": {}})
    this_key = f"{year}-{month:02d}"
    history = fy_hist["staff"]
    if this_key in fy_hist["confirmed"]:
        old = results_of(year, month)
        old = old[0][2] if old else None
        if old:
            so = core.person_stats(year, month, old["grid"])
            sd = duty_mod.duty_stats(year, month, old["duty"]) if old.get("duty") else {}
            history = {nm: {"night": v.get("night", 0) - so.get(nm, {}).get("夜勤", 0),
                            "holiday": v.get("holiday", 0) - so.get(nm, {}).get("休日日勤", 0),
                            "duty_wd": v.get("duty_wd", 0) - sd.get(nm, {}).get("平日当番", 0),
                            "duty_hol": v.get("duty_hol", 0) - sd.get(nm, {}).get("休日当番", 0),
                            "months": v.get("months", 0) - 1} for nm, v in history.items()}
    return hist_all, fy, fy_hist, this_key, history


def made_banner(msg_ok, n_err):
    if n_err:
        html(f'<div class="banner amber" style="margin-top:10px">作成しました。守れなかった条件・確認が必要な所が'
             f'<b>{n_err}件</b>あります。④で確認してください。</div>')
    else:
        html(f'<div class="banner green" style="margin-top:10px"><b>作成しました</b>　{msg_ok}</div>')
    st.button("④ 確認・調整へ", type="primary", key="to_s4", on_click=goto, args=("s4",))


def page_s3(year, month, stat):
    page_title("③ シフトを作る", "作り方を選んで「作成する」を押すだけです。結果は ④ で確認できます。")
    how = st.segmented_control("作り方", ["作成済のシフト表から作る", "自動で作る"], default="作成済のシフト表から作る",
                               key="make_how", label_visibility="collapsed") or "作成済のシフト表から作る"
    if how == "作成済のシフト表から作る":
        make_existing(year, month)
    else:
        make_auto(year, month)
    show_rules("existing" if how == "作成済のシフト表から作る" else "auto")
    footer("s2", "s4", "④ 確認・調整へ")


def make_existing(year, month):
    with card("mk_ex"):
        html('<b style="font-size:17px">作成済のシフト表から作る</b><div class="muted" style="margin-bottom:8px">'
             '技士長が作ったシフト表（PDF）の勤務はそのままに、平日の部署配置と当番だけを決めます。</div>')
        if month == 1:
            plan = jan_head_plan(year)
            if plan:
                st.info(f"1/1〜1/{HEAD_DAYS}の当番は、{plan['label']}のとおりに固定し、1/{HEAD_DAYS + 1}から作ります。")
            else:
                st.warning(f"1/1〜1/{HEAD_DAYS}の当番が見つかりません。②でTeamsのエクセルを読み込むと、12月の当番表のとおりに固定できます。")
        c1, c2 = st.columns([2, 1])
        with c1:
            new_up = st.file_uploader("作成済のシフト表（PDF）", type=["pdf"], key=f"boss_pdf_{year}_{month}")
        pdf_key = f"boss_pdf_{year}_{month:02d}.pdf"
        up = None
        if new_up is not None:
            data = new_up.getvalue()
            meta = store.load(pdf_key + ".json", None) or {}
            if meta.get("name") != new_up.name or meta.get("size") != len(data):
                store.save_bytes(pdf_key, data)
                store.save(pdf_key + ".json", {"name": new_up.name, "size": len(data),
                                               "at": store.now_jst().strftime("%Y/%m/%d %H:%M")})
            up = BytesIO(data)
        else:
            data = store.load_bytes(pdf_key)
            if data:
                meta = store.load(pdf_key + ".json", None) or {}
                c1.caption(f"📄 保存済みのPDF（{meta.get('name', '')}　{meta.get('at', '')}）を使います。差し替えるときは上に入れてください。")
                up = BytesIO(data)
        with c2:
            with_duty = st.toggle("当番も一緒に決める", value=True, key="boss_duty")
        rows = None
        if up is not None:
            rows, warns = core.parse_boss_pdf(up, year, month)
            for w in warns:
                st.warning(w)
            if not rows:
                st.error("表を読み取れませんでした。")
            else:
                with st.expander(f"読み取った内容（{len(rows)}名）"):
                    st.dataframe(pd.DataFrame(rows, index=day_labels(year, month)).T, width="stretch")
        b1, b2 = st.columns([1, 2])
        go = b1.button("作成する", type="primary", key="mk_ex_go", disabled=not rows, icon=":material/play_arrow:")
        saved_ex = store.load(f"result_existing_{year}_{month:02d}.json", None)
        duty_only = b2.button("当番だけ作り直す（部署配置はそのまま）", key="duty_only",
                              disabled=not (saved_ex and saved_ex.get("grid")))
        res = None
        if go:
            with st.spinner("計算中…"):
                res = core.assign_departments(year, month, staff, rows)
                if res.get("ok") and with_duty:
                    put_duty_existing(year, month, staff, res)
                if res.get("ok") and month == 12:
                    hist12 = store.load(HIST_KEY, {}).get(str(core.fiscal_year(year, month)), {}).get("staff", {})
                    res["next_head"] = make_next_head_fixed(year, staff, up, res.get("duty"), hist12, with_duty)
        if duty_only:
            with st.spinner("当番を計算中…"):
                res = {"ok": True, "year": year, "month": month, "grid": saved_ex["grid"],
                       "missing": [], "extra": [], "short_days": [], "shortages": [],
                       "next_head": saved_ex.get("next_head"), "duty_only": True}
                put_duty_existing(year, month, staff, res)
                if month == 12 and res.get("next_head") and res["next_head"].get("grid"):
                    put_duty_head(year, staff, res)
        if res is not None:
            if not res.get("ok"):
                st.error("作れませんでした。PDFとスキル表を確認してください。")
            else:
                obj = {"year": year, "month": month, "grid": res["grid"], "duty": res.get("duty"),
                       "next_head": res.get("next_head"), "shortages": res.get("shortages", []),
                       "violations": res.get("duty_violations", []),
                       "at": store.now_jst().strftime("%Y/%m/%d %H:%M")}
                store.save(f"result_existing_{year}_{month:02d}.json", obj)
                st.session_state.s4_src = "existing"
                for w in ([f"PDFに見つからないスタッフ：{'、'.join(res['missing'])}"] if res.get("missing") else []) + \
                         ([f"スキル表に登録のないスタッフ：{'、'.join(res['extra'])}"] if res.get("extra") else []):
                    st.warning(w)
                n = len(check_result(year, month, "existing", obj))
                made_banner("部署配置" + ("と当番" if res.get("duty") else "") + "がすべて決まりました。", n)


def make_auto(year, month):
    with card("mk_auto"):
        html('<b style="font-size:17px">自動で作る</b><div class="muted" style="margin-bottom:8px">'
             '夜勤・休日日勤・代休・部署配置・当番を、ルールに沿って一度に作ります。休み希望が後から入っても、変更を最小にして組み直せます。</div>')
        saved = store.load_requests(year, month)
        reqs = saved.get("requests", {})
        carry = saved.get("carry")
        prev_src, prev_label = month_result_source(*prev_month(year, month))
        if prev_src is not None or carry is None:
            carry = carry_from_prev_result(year, month)
        carry_duty = carry_duty_from_prev(year, month)
        prev = store.load(result_key(year, month), None)
        hist_all, fy, fy_hist, this_key, history = fy_history(year, month)

        c1, c2, c3 = st.columns([1.2, 1.4, 1])
        with_duty = c1.toggle("当番も一緒に作る", value=True, key="auto_duty")
        mode = c2.segmented_control("作り方", ["新しく作る", "保存した表を組み直す"], default="新しく作る",
                                    key="auto_mode", disabled=prev is None) or "新しく作る"
        lock = c3.number_input("この日までは固定", 0, 31, 0, disabled=prev is None or mode == "新しく作る", key="auto_lock")
        with st.expander("詳しい設定"):
            tlim = st.slider("計算時間の上限（秒）", 10, 180, 60 if with_duty else 30, key="auto_tlim")
            if prev_src is not None:
                st.caption(f"前月末の夜勤・当番は、前月の表（{prev_label}）から引き継ぎます。")
            if carry_duty:
                st.caption("前月末日の当番：" + "、".join(carry_duty) + "（1日は当番にしません）")
        with_head = False
        if month == 12:
            with_head = st.checkbox(f"翌年1/1〜1/{HEAD_DAYS}のシフトと当番も作る", value=True, key="auto_head")
        dec_head = (prev_src or {}).get("next_head") if month == 1 else None
        jplan = jan_head_plan(year) if month == 1 else None
        if jplan and jplan["decided"]:
            st.info(f"1/1〜1/{HEAD_DAYS}の当番は、{jplan['label']}のとおりに固定します。")
            carry_duty = jplan["carry"]

        if st.button("作成する", type="primary", key="mk_auto_go", icon=":material/play_arrow:"):
            use_prev = prev["grid"] if (prev and mode != "新しく作る") else None
            prev_duty = prev.get("duty") if (prev and mode != "新しく作る") else None
            if month == 1 and use_prev is None and (dec_head or jplan):
                use_prev = dec_head["grid"] if dec_head else None
                prev_duty = jplan["duty"] if jplan else dec_head.get("duty")
                lock = HEAD_DAYS
            with st.spinner("計算中…（当番ありは1分ほどかかります）"):
                if with_duty:
                    res = duty_mod.solve_with_duty(year, month, staff, reqs, carry, prev_grid=use_prev,
                                                   lock_until=int(lock) if (use_prev or prev_duty) else 0,
                                                   history=history, time_limit=tlim,
                                                   carry_duty=carry_duty, prev_duty=prev_duty)
                else:
                    res = core.solve(year, month, staff, reqs, carry, prev_grid=use_prev,
                                     lock_until=int(lock) if use_prev else 0, history=history, time_limit=tlim)
            if res["ok"] and month == 1 and jplan and jplan["decided"] and res.get("duty"):
                for nm in set(res["duty"]) | set(jplan["duty"]):
                    row = list(res["duty"].get(nm, [""] * len(core.month_days(year, month))))
                    for k in range(HEAD_DAYS):
                        row[k] = jplan["duty"].get(nm, [""] * HEAD_DAYS)[k]
                    res["duty"][nm] = row
                res["violations"] = [v for v in res.get("violations", [])
                                     if not (v.split("日")[0] in [str(k + 1) for k in range(HEAD_DAYS)] and "の当番を固定" in v)]
            if not res["ok"]:
                st.error(f"表を作れませんでした（{res['status']}）。スキル表・休み希望の入力を見直してください。")
            else:
                if with_head:
                    with st.spinner(f"翌年1/1〜1/{HEAD_DAYS}を作っています…"):
                        res["next_head"] = make_next_head_auto(year, staff, res["grid"], res.get("duty"),
                                                               history, tlim, with_duty)
                save_result(year, month, res)                # 作ったらすぐ保存（④・⑤で使う）
                st.session_state.result = res
                st.session_state.s4_src = "auto"
                n = len(check_result(year, month, "auto", store.load(result_key(year, month), {})))
                msg = "守れなかった条件はありません。" + (f"通せなかった休み希望：{'、'.join(res['unmet'])}" if res.get("unmet") else "")
                made_banner(msg, n)


# ============================================================
# ④ 確認・調整／⑤ 出力・配布：どの表を使うか
# ============================================================
def choose_result(year, month, key):
    rl = results_of(year, month)
    if not rl:
        return None
    if len(rl) == 1:
        k, lab, r = rl[0]
        html(f'<div class="muted" style="margin-bottom:6px">使う表：{lab}（{r.get("at", "")}）</div>')
        return rl[0]
    labs = [f"{lab}（{r.get('at', '')}）" for _, lab, r in rl]
    want = st.session_state.get("s4_src")
    idx = next((i for i, (k, _, _) in enumerate(rl) if k == want), 0)
    sel = st.segmented_control("使う表（新しい順）", labs, default=labs[idx], key=f"{key}_{year}_{month}") or labs[idx]
    return rl[labs.index(sel)]


def page_s4(year, month, stat):
    page_title("④ 確認・調整", "偏りや守れなかった条件がないか確認します。")
    pick = choose_result(year, month, "s4pick")
    if not pick:
        st.info("この月の表がまだありません。③で作ってください。")
        footer("s3", None, "")
        return
    kind, lab, res = pick
    grid, duty = res["grid"], res.get("duty")
    msgs = check_result(year, month, kind, res)
    unmet = res.get("unmet") or []
    html('<div style="display:flex;gap:10px;flex-wrap:wrap;margin:4px 0 10px">'
         + (pill(f"守れなかった条件 {len(msgs)}件", "bad") if msgs else pill("守れなかった条件 0件", "ok"))
         + (pill("当番 あり", "gray") if duty else pill("当番 なし", "warn"))
         + (pill(f"通せなかった休み希望 {len(unmet)}件", "warn") if unmet else "") + "</div>")
    reqs = store.load_requests(year, month)["requests"]
    jplan = jan_head_plan(year) if month == 1 else None
    skip = HEAD_DAYS if (month == 1 and jplan) else 0
    left, right = st.columns([3, 1], gap="medium")
    with left:
        with card("s4main"):
            t1, t2, t3, t4 = st.tabs(["シフト表", "当番表", "回数", "ルール一覧"])
            with t1:
                if msgs or unmet:
                    with st.expander(f"確認が必要な所（{len(msgs) + len(unmet)}件）", expanded=True):
                        for v in msgs:
                            st.write("・" + v)
                        if unmet:
                            st.write("・通せなかった休み希望（人が調整してください）：" + "、".join(unmet))
                grid_html(year, month, staff, grid, duty)
                with st.expander("日ごとの人数"):
                    daily_counts_html(year, month, grid)
                if month == 12:
                    show_next_head(year, staff, res.get("next_head"))
            with t2:
                if duty:
                    cd = (jplan or {}).get("carry") or carry_duty_from_prev(year, month)
                    show_unfilled_reasons(year, month, staff, grid, duty, reqs, cd, skip=skip)
                    duty_html(year, month, duty, staff)
                else:
                    st.info("この表には当番がありません。③で「当番も一緒に」を選んで作り直してください。")
            with t3:
                counts_html(year, month, staff, grid, duty, fy_history(year, month)[4])
            with t4:
                show_rules("existing" if kind == "existing" else "auto")
    with right:
        with card("s4bal"):
            html('<b style="font-size:15px">当番の回数</b>')
            if duty:
                rows = duty_mod.count_rows(year, month, staff, grid, duty)
                smap = {s_["name"]: s_ for s_ in staff}
                vals = [(nm, v["総当番"]) for nm, v, e in rows if e["総当番"]]
                if vals:
                    avg = sum(v for _, v in vals) / len(vals)
                    mx = max(v for _, v in vals) or 1
                    html(f'<div class="muted" style="margin-bottom:6px">平均 <b style="color:#1E293B">{avg:.1f}</b>'
                         '・平均から2以上離れるとオレンジ</div>' + "".join(
                             f'<div style="display:grid;grid-template-columns:64px minmax(0,1fr) 22px;gap:8px;align-items:center;'
                             f'font-size:12px;margin:4px 0"><span>{roster_mod.short_name(smap[nm])}</span>'
                             f'<div style="height:10px;background:#F1F5F9;border-radius:5px"><div style="width:{v / mx * 100:.0f}%;'
                             f'height:10px;border-radius:5px;background:{"#D97706" if abs(v - avg) >= 2 else "#0F766E"}"></div></div>'
                             f'<b style="font-family:Inter;text-align:right">{v}</b></div>' for nm, v in vals))
            else:
                html('<div class="muted">当番がありません。</div>')
    footer("s3", "s5", "⑤ 出力・配布へ")


# ============================================================
# ⑤ 出力・配布
# ============================================================
def confirm_history(year, month, grid, duty):
    hist_all, fy, fy_hist, this_key, history = fy_history(year, month)
    stats = core.person_stats(year, month, grid)
    ds = duty_mod.duty_stats(year, month, duty) if duty else {}
    new_staff = {}
    for nm in set(list(history.keys()) + list(stats.keys())):
        b = history.get(nm, {"night": 0, "holiday": 0, "duty_wd": 0, "duty_hol": 0, "months": 0})
        s = stats.get(nm)
        if s is None:
            new_staff[nm] = b
            continue
        absent_all = all(c == "−" for c in grid[nm])
        new_staff[nm] = {"night": b.get("night", 0) + s["夜勤"], "holiday": b.get("holiday", 0) + s["休日日勤"],
                         "duty_wd": b.get("duty_wd", 0) + ds.get(nm, {}).get("平日当番", 0),
                         "duty_hol": b.get("duty_hol", 0) + ds.get(nm, {}).get("休日当番", 0),
                         "months": b.get("months", 0) + (0 if absent_all else 1)}
    hist_all[fy] = {"confirmed": sorted(set(fy_hist["confirmed"]) | {this_key}), "staff": new_staff}
    store.save(HIST_KEY, hist_all)
    return fy


def page_s5(year, month, stat):
    page_title("⑤ 出力・配布", "できあがった表をダウンロードして、Teamsに置きます。")
    pick = choose_result(year, month, "s5pick")
    if not pick:
        st.info("この月の表がまだありません。③で作ってください。")
        footer("s4", None, "")
        return
    kind, lab, res = pick
    grid, duty = res["grid"], res.get("duty")
    notes_key = f"notes_{year}_{month:02d}.json"
    rel_key = f"released_{year}_{month:02d}.json"
    notes = store.load(notes_key, None) or export_mod.default_notes(staff)
    released = store.load(rel_key, None)
    c = st.columns(3, gap="medium")
    with c[0]:
        with card("dl_roster"):
            html('<b style="font-size:16px">当番表（医師・看護師向け）</b><div class="muted" style="margin:4px 0 10px">'
                 'いつもの当番表と同じ見た目。心カテ・ICU・オペ・透析の4シート。</div>')
            cfg = store.load(ROSTER_KEY, {})
            has_tmpl = store.exists(TEMPLATE_KEY)
            if not duty:
                st.warning("この表には当番がありません。")
            elif not has_tmpl:
                st.info("下の「ひな形の設定」で、いつもの当番表を登録してください。")
            else:
                if st.button("当番表を作る", type="primary", key="mk_roster", width="stretch"):
                    try:
                        with tempfile.TemporaryDirectory() as td:
                            tp = os.path.join(td, "tmpl.xlsx")
                            with open(tp, "wb") as f:
                                f.write(store.load_bytes(TEMPLATE_KEY))
                            data = roster_mod.make_rosters(tp, cfg.get("base_sheet", ""), year, month, staff, grid, duty,
                                                           next_head=res.get("next_head") if month == 12 else None)
                        st.session_state.roster = (year, month, kind, res.get("at"), data)
                    except Exception as e:
                        st.error(f"作成できませんでした：{e}")
                rs = st.session_state.get("roster")
                if rs and rs[:4] == (year, month, kind, res.get("at")):
                    st.download_button("ダウンロード", rs[4], file_name=f"当番表_{year}_{month:02d}.xlsx",
                                       key="dl_roster_btn", width="stretch", icon=":material/download:")
            with st.expander("ひな形の設定" + ("（登録済み）" if has_tmpl else "（未登録）")):
                up = st.file_uploader("当番表のExcelファイル", type=["xlsx"], key="tmpl_up")
                if up is not None:
                    from openpyxl import load_workbook
                    with tempfile.TemporaryDirectory() as td:
                        src = os.path.join(td, "src.xlsx")
                        with open(src, "wb") as f:
                            f.write(up.getvalue())
                        sheets = load_workbook(src, read_only=True).sheetnames
                        sheet = st.selectbox("ひな形にするシート", sheets, key="tmpl_sheet")
                        if st.button("このシートをひな形に登録", key="tmpl_save"):
                            out = os.path.join(td, "tmpl.xlsx")
                            roster_mod.make_template(src, sheet, out)
                            with open(out, "rb") as f:
                                store.save_bytes(TEMPLATE_KEY, f.read())
                            store.save(ROSTER_KEY, {"base_sheet": sheet})
                            st.success(f"「{sheet}」をひな形に登録しました。")
                            st.rerun()
                if has_tmpl:
                    st.caption(f"登録中のひな形：{cfg.get('base_sheet', '')}")
    with c[1]:
        with card("dl_boss"):
            html('<b style="font-size:16px">シフト表（従来の形式）</b><div class="muted" style="margin:4px 0 10px">'
                 '入・明は黄色、×は灰色。前回配布した表から変わった所は水色になります。</div>')
            mark = st.toggle("変わった所を水色にする", value=bool(released), disabled=not released, key="mark_changed")
            if released:
                st.caption(f"前回の配布：{released.get('at', '')}")
            st.download_button("ダウンロード", export_mod.to_boss_excel(
                year, month, staff, grid, notes, released["symbols"] if (released and mark) else None,
                next_head=res.get("next_head") if month == 12 else None),
                file_name=f"シフト表_{year}_{month:02d}.xlsx", key="dl_boss_btn", width="stretch", icon=":material/download:")
    with c[2]:
        with card("dl_app"):
            html('<b style="font-size:16px">シフト表（アプリの形式）</b><div class="muted" style="margin:4px 0 10px">'
                 '部署配置と当番の記号つき。当番表タブに回数の表と作成ルール一覧が付きます。</div>')
            st.download_button("ダウンロード", excel_bytes(year, month, staff, grid, duty,
                                                     mode="existing" if kind == "existing" else "auto"),
                               file_name=f"shift_{year}_{month:02d}.xlsx", key="dl_app_btn", width="stretch",
                               icon=":material/download:")
    a, b = st.columns([3, 2], gap="medium")
    with a:
        with card("notes"):
            html('<b style="font-size:15px">備考（従来の形式のシフト表に載ります）</b>')
            ndf = pd.DataFrame({"備考": [notes.get(s["name"], "") for s in staff]}, index=[s["name"] for s in staff])
            ned = st.data_editor(ndf, width="stretch", key=f"notes_ed_{year}_{month}", height=260, **DE_KW)
            if st.button("備考を保存", key="notes_save"):
                store.save(notes_key, {nm: (v if isinstance(v, str) else "") for nm, v in ned["備考"].items()})
                st.success("保存しました。")
    with b:
        with card("release"):
            html('<b style="font-size:15px">配布したら</b><div class="muted" style="margin:4px 0 10px">'
                 'この表を配布版として記録し、夜勤・休日日勤・当番の回数を年度の集計に加えます。来月以降の均等化に使われます。'
                 'もう一度押すと、最新の表で置き換えます。</div>')
            if released:
                html(f'<div style="margin-bottom:8px">{pill("配布済み " + released.get("at", ""), "ok")}</div>')
            if st.button("配布版として確定する", type="primary", key="release_go", width="stretch"):
                store.save(rel_key, {"symbols": export_mod.symbols_grid(grid),
                                     "at": store.now_jst().strftime("%Y/%m/%d %H:%M")})
                fy = confirm_history(year, month, grid, duty)
                st.success(f"配布版として記録し、{fy}年度の集計に加えました。")
                st.rerun()
    footer("s4", "home", "ホームへ戻る")


# ============================================================
# 画面の切り替え
# ============================================================
for _k in ("role", "user", "need_new_pin"):
    st.session_state.setdefault(_k, None)

if st.session_state.role is None:
    css()
    if st.session_state.get("first_who"):
        first_pin_page(st.session_state.first_who)
    else:
        login_page()
    st.stop()

if st.session_state.role == "staff":
    staff_page(st.session_state.user)
    st.stop()

css()
st.session_state.setdefault("page", "home")
staff = load_staff()
names = [s["name"] for s in staff]
year, month = header_bar()
stat = month_status(year, month)
step_bar(st.session_state.page, stat)
p = st.session_state.page
if p == "s1":
    page_s1(year, month)
elif p == "s2":
    page_s2(year, month, stat)
elif p == "s3":
    page_s3(year, month, stat)
elif p == "s4":
    page_s4(year, month, stat)
elif p == "s5":
    page_s5(year, month, stat)
else:
    page_home(year, month, stat)
