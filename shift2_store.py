# -*- coding: utf-8 -*-
"""
shift2_store.py  ―  データの保存先とログインの仕組み

保存先は自動で切り替わります。
  ・secrets に github_token と data_repo がある（Streamlit Cloud など）
      → GitHub の非公開リポジトリ（データ専用）の data フォルダに1データ1ファイルで保存
  ・secrets に gcp_service_account と sheet_key がある
      → Google スプレッドシートに保存（予備の方式）
  ・どちらもない（Mac・Windows で動かすとき）
      → これまでどおり shift2_data フォルダに JSON で保存

休み希望は「月×人」ごとに別々のファイルに保存するので、
何人かが同時に入力しても、他の人の入力を上書きしません。
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets as pysecrets
import time

JST = dt.timezone(dt.timedelta(hours=9))
CHUNK = 40000          # スプレッドシートの1セルは5万文字まで
DEADLINE_DAY = 20      # 翌月分の休み希望の締め切り（毎月この日まで）


def now_jst():
    return dt.datetime.now(JST)


# ============================================================
# 保存先
# ============================================================
class LocalBackend:
    name = "このパソコン（shift2_data フォルダ）"

    def __init__(self, folder):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)

    def _path(self, key):
        return os.path.join(self.folder, key)

    def get(self, key):
        p = self._path(key)
        if not os.path.exists(p):
            return None
        with open(p, "r", encoding="utf-8") as f:
            return f.read()

    def put(self, key, text):
        with open(self._path(key), "w", encoding="utf-8") as f:
            f.write(text)

    def keys(self, prefix=""):
        return [k for k in os.listdir(self.folder) if k.startswith(prefix)]

    def has(self, key):
        return os.path.exists(self._path(key))

    def get_bytes(self, key):
        p = self._path(key)
        if not os.path.exists(p):
            return None
        with open(p, "rb") as f:
            return f.read()

    def put_bytes(self, key, data):
        with open(self._path(key), "wb") as f:
            f.write(data)


class SheetBackend:
    name = "Google スプレッドシート"

    def __init__(self, service_account_info, sheet_key):
        import gspread
        gc = gspread.service_account_from_dict(dict(service_account_info))
        sh = gc.open_by_key(sheet_key)
        try:
            self.ws = sh.worksheet("store")
        except gspread.WorksheetNotFound:
            self.ws = sh.add_worksheet("store", rows=1000, cols=3)
            self.ws.update("A1:C1", [["key", "value", "updated"]])
        self._cache = None
        self._cache_t = 0

    def _rows(self):
        if self._cache is None or time.time() - self._cache_t > 3:
            vals = self.ws.get_all_values()
            self._cache = {r[0]: (i + 1, r[1] if len(r) > 1 else "") for i, r in enumerate(vals) if r and r[0]}
            self._cache_t = time.time()
        return self._cache

    def _get_raw(self, key):
        row = self._rows().get(key)
        return None if row is None else row[1]

    def _put_raw(self, key, text):
        rows = self._rows()
        stamp = now_jst().strftime("%Y-%m-%d %H:%M:%S")
        if key in rows:
            r = rows[key][0]
            self.ws.update(f"B{r}:C{r}", [[text, stamp]], value_input_option="RAW")
        else:
            self.ws.append_row([key, text, stamp], value_input_option="RAW")
        self._cache = None

    def get(self, key):
        head = self._get_raw(key)
        if head is None:
            return None
        if head.startswith("#chunks:"):
            n = int(head.split(":")[1])
            return "".join(self._get_raw(f"{key}#{i}") or "" for i in range(n))
        return head

    def put(self, key, text):
        if len(text) <= CHUNK:
            self._put_raw(key, text)
            return
        parts = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)]
        for i, part in enumerate(parts):
            self._put_raw(f"{key}#{i}", part)
        self._put_raw(key, f"#chunks:{len(parts)}")

    def keys(self, prefix=""):
        return [k for k in self._rows() if k.startswith(prefix) and "#" not in k and k != "key"]

    def has(self, key):
        return key in self._rows()

    def get_bytes(self, key):
        t = self.get(key)
        return None if t is None else base64.b64decode(t)

    def put_bytes(self, key, data):
        self.put(key, base64.b64encode(data).decode("ascii"))


class GitHubBackend:
    """GitHub の非公開リポジトリ（データ専用。プログラムとは別のリポジトリ）に保存する。
    プログラムと同じリポジトリにすると、保存のたびにアプリが再起動してしまうので分けること。"""
    name = "GitHub（非公開のデータ用リポジトリ）"

    def __init__(self, token, repo, branch="main", folder="data", session=None):
        import requests
        self.http = session or requests.Session()
        self.http.headers.update({"Authorization": f"Bearer {token}",
                                  "Accept": "application/vnd.github+json",
                                  "X-GitHub-Api-Version": "2022-11-28"})
        self.base = f"https://api.github.com/repos/{repo}/contents"
        self.branch = branch
        self.folder = folder
        self._list_cache = None
        self._list_t = 0
        self._content = {}          # sha -> bytes

    def _url(self, key=""):
        from urllib.parse import quote
        path = f"{self.folder}/{key}" if key else self.folder
        return f"{self.base}/{quote(path)}"

    def _list(self):
        if self._list_cache is None or time.time() - self._list_t > 3:
            r = self.http.get(self._url(), params={"ref": self.branch}, timeout=20)
            if r.status_code == 404:
                self._list_cache = {}
            else:
                r.raise_for_status()
                self._list_cache = {it["name"]: it["sha"] for it in r.json() if it.get("type") == "file"}
            self._list_t = time.time()
        return self._list_cache

    def _get_raw(self, key):
        sha = self._list().get(key)
        if sha is None:
            return None
        if sha not in self._content:
            r = self.http.get(self._url(key), params={"ref": self.branch},
                              headers={"Accept": "application/vnd.github.raw+json"}, timeout=20)
            r.raise_for_status()
            self._content[sha] = r.content
        return self._content[sha]

    def _put_raw(self, key, data):
        for attempt in range(2):
            sha = self._list().get(key)
            body = {"message": f"update {key}", "branch": self.branch,
                    "content": base64.b64encode(data).decode("ascii")}
            if sha:
                body["sha"] = sha
            r = self.http.put(self._url(key), json=body, timeout=30)
            if r.status_code in (409, 422) and attempt == 0:      # 同時に書かれた → 最新を読み直して再試行
                self._list_cache = None
                continue
            r.raise_for_status()
            new_sha = r.json()["content"]["sha"]
            self._list()[key] = new_sha
            self._content[new_sha] = data
            return

    def get(self, key):
        b = self._get_raw(key)
        return None if b is None else b.decode("utf-8")

    def put(self, key, text):
        self._put_raw(key, text.encode("utf-8"))

    def keys(self, prefix=""):
        return [k for k in self._list() if k.startswith(prefix)]

    def has(self, key):
        return key in self._list()

    def get_bytes(self, key):
        return self._get_raw(key)

    def put_bytes(self, key, data):
        self._put_raw(key, data)


_backend = None


def init(local_folder, st_secrets=None):
    """アプリの起動時に1回呼ぶ。secrets にスプレッドシートの設定があればそちらを使う。"""
    global _backend
    if _backend is not None:
        return _backend
    try:
        if st_secrets is not None and "github_token" in st_secrets and "data_repo" in st_secrets:
            _backend = GitHubBackend(st_secrets["github_token"], st_secrets["data_repo"],
                                     st_secrets.get("data_branch", "main"))
            return _backend
        if st_secrets is not None and "gcp_service_account" in st_secrets and "sheet_key" in st_secrets:
            _backend = SheetBackend(st_secrets["gcp_service_account"], st_secrets["sheet_key"])
            return _backend
    except Exception:
        pass
    _backend = LocalBackend(local_folder)
    return _backend


def backend_name():
    return _backend.name if _backend else ""


def is_cloud():
    return isinstance(_backend, (SheetBackend, GitHubBackend))


# ---------- JSON・バイナリ ----------
def load(key, default):
    t = _backend.get(key)
    if t is None:
        return default
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        return default


def save(key, obj):
    _backend.put(key, json.dumps(obj, ensure_ascii=False))


def load_bytes(key):
    return _backend.get_bytes(key)


def save_bytes(key, data):
    _backend.put_bytes(key, data)


def exists(key):
    """あるかどうかだけを調べる（Excel などの文字でないファイルも中身を読まない）"""
    return _backend.has(key)


# ---------- 休み希望（1人ずつ別に保存） ----------
def _req_prefix(y, m):
    return f"req_{y}_{m:02d}__"


def load_requests(y, m):
    """{"requests": {名前: {日: 記号}}, "carry": {...} or None}"""
    old = load(f"requests_{y}_{m:02d}.json", None)          # 以前の形式（1ファイル）
    reqs = dict(old.get("requests", {})) if old else {}
    carry = old.get("carry") if old else None
    pre = _req_prefix(y, m)
    for k in _backend.keys(pre):
        nm = k[len(pre):]
        if nm == "_carry":
            carry = load(k, None)
        else:
            reqs[nm] = load(k, {})
    reqs = {k: v for k, v in reqs.items() if v}
    return {"requests": reqs, "carry": carry}


def save_request_person(y, m, name, days):
    """1人分だけ保存する（スタッフの入力用）。days は {"5": "休", ...}"""
    save(f"{_req_prefix(y, m)}{name}", days)


def save_requests_all(y, m, requests, carry, names, before=None):
    """管理者の画面から保存する。before（画面を開いたときの内容）を渡すと、
    管理者が変えた人の分だけを書き込むので、その間にスタッフが入力した分を消さない。"""
    for nm in names:
        if before is not None and before.get(nm, {}) == requests.get(nm, {}):
            continue
        save_request_person(y, m, nm, requests.get(nm, {}))
    save(f"{_req_prefix(y, m)}_carry", carry)
    if _backend.get(f"requests_{y}_{m:02d}.json") is not None:     # 以前の形式は空にする
        save(f"requests_{y}_{m:02d}.json", {"requests": {}, "carry": carry})


def deadline_default(y, m):
    """y年m月分の休み希望のふだんの締め切り（前月20日の23:59）"""
    py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
    return dt.datetime(py, pm, DEADLINE_DAY, 23, 59, 59, tzinfo=JST)


def deadline_for(y, m):
    """管理者が締め切りを変えていればその日、なければ前月20日（どちらも23:59まで）"""
    ov = load("deadline_override.json", {}).get(f"{y}-{m:02d}")
    if ov:
        d = dt.date.fromisoformat(ov)
        return dt.datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=JST)
    return deadline_default(y, m)


def set_deadline(y, m, date=None):
    """締め切りを変える（date=None でふだんの締め切りに戻す）"""
    ov = load("deadline_override.json", {})
    key = f"{y}-{m:02d}"
    if date is None:
        ov.pop(key, None)
    else:
        ov[key] = date.isoformat()
    save("deadline_override.json", ov)


def is_open(y, m):
    return now_jst() <= deadline_for(y, m)


# ============================================================
# パスワード（元に戻せない形で保存）
# ============================================================
def _hash(pw, salt=None):
    salt = salt or pysecrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode(), 120000).hex()
    return f"{salt}${h}"


def _check(pw, stored):
    if not stored or "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(_hash(pw, salt), stored)


def auth_doc():
    return load("auth.json", {"admin": None, "pins": {}})


def admin_is_set(st_secrets=None):
    if st_secrets is not None:
        try:
            if "admin_password" in st_secrets:
                return True
        except Exception:
            pass
    return bool(auth_doc().get("admin"))


def set_admin(pw):
    a = auth_doc()
    a["admin"] = _hash(pw)
    save("auth.json", a)


def check_admin(pw, st_secrets=None):
    if st_secrets is not None:
        try:
            if "admin_password" in st_secrets:
                return hmac.compare_digest(pw, str(st_secrets["admin_password"]))
        except Exception:
            pass
    return _check(pw, auth_doc().get("admin"))


def set_pin(name, pin, temp=False):
    """暗証番号を設定する。temp=True は主任・技士長が発行した仮の番号（本人が最初のログインで変える）"""
    a = auth_doc()
    a.setdefault("pins", {})[name] = _hash(pin)
    t = set(a.get("temp", []))
    if temp:
        t.add(name)
    else:
        t.discard(name)
    a["temp"] = sorted(t)
    save("auth.json", a)


def clear_pin(name):
    a = auth_doc()
    a.setdefault("pins", {}).pop(name, None)
    a["temp"] = sorted(set(a.get("temp", [])) - {name})
    save("auth.json", a)


def clear_all_pins():
    """全スタッフの暗証番号を消す（管理者パスワードはそのまま）"""
    a = auth_doc()
    n = len(a.get("pins", {}))
    a["pins"] = {}
    a["temp"] = []
    save("auth.json", a)
    return n


def pin_is_temp(name):
    """仮の番号のままか（本人がまだ自分の番号を決めていない）"""
    return name in auth_doc().get("temp", [])


def issue_temp_pin(name):
    """リセット：4けたの仮の番号を発行して返す（主任・技士長が本人に伝える）"""
    code = f"{pysecrets.randbelow(10000):04d}"
    set_pin(name, code, temp=True)
    return code


def has_pin(name):
    return name in auth_doc().get("pins", {})


def check_pin(name, pin):
    return _check(pin, auth_doc().get("pins", {}).get(name))


# ============================================================
# 引っ越し：パソコンの shift2_data の中身をクラウドの保存先へ移す
# ============================================================
def migrate_items(items):
    """[(ファイル名, 中身のバイト列), ...] をクラウドの保存先へ移す。"""
    import re
    moved = []
    for fn, data in items:
        fn = os.path.basename(fn)
        if fn.startswith("_"):
            continue
        if fn.endswith(".xlsx"):
            save_bytes(fn, data)
            moved.append(fn)
            continue
        if not fn.endswith(".json"):
            continue
        obj = json.loads(data.decode("utf-8"))
        m = re.match(r"requests_(\d{4})_(\d{2})\.json$", fn)
        if m:                                   # 休み希望は1人ずつの形に分ける
            y, mo = int(m.group(1)), int(m.group(2))
            for nm, days in obj.get("requests", {}).items():
                save_request_person(y, mo, nm, days)
            save(f"{_req_prefix(y, mo)}_carry", obj.get("carry"))
        elif fn == "auth.json":                 # パスワードはクラウドで設定し直すので移さない
            continue
        else:
            save(fn, obj)
        moved.append(fn)
    return moved


def migrate_from_folder(folder):
    if not os.path.isdir(folder):
        return []
    items = []
    for fn in sorted(os.listdir(folder)):
        path = os.path.join(folder, fn)
        if os.path.isfile(path):
            with open(path, "rb") as f:
                items.append((fn, f.read()))
    return migrate_items(items)
