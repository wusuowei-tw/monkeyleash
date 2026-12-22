# -*- coding: utf-8 -*-
"""票 175 第一刀(丙):skills 同步根 `manifest.json` 的**正規化指紋候選**工具(規格 A1～A7)。

只產生候選,不登記、不改名冊、不提交。核准對象是一組值:正規化定義版本、整檔指紋、正規化指紋;
登記前須重新執行一次,三個值任一不同 ⇒ 舊核准失效(A6)。

**執行須 Jeff 明示核准**:本工具主動讀取家目錄下的同步資料夾,不適用「工具正常啟動載入自身設定」的既有例外。
由 Jeff 本人執行,或在 Jeff 明示核准的單次執行中由代理人執行。

讀取(A3):只讀 `skills/<bucket>/manifest.json` 一個檔,**只讀一次**;整檔指紋、正規化指紋、名稱、來源值、
結構摘要全部由這同一份記憶體中的位元組計算(本工具不適用票 175 設計 (i) 的雙讀取例外)。
同步根目錄由閘門現行的解析函式取得(redlight `_synced_contract_real_path`),不接受人工輸入路徑。
從同步根目錄到該檔的每一層都拒絕連結與重新導向點;讀取前後比對檔案狀態並重新解析目標路徑。
另讀 repo 內固定路徑的名冊一次,只為取出 manifest 已登記的整檔指紋。不開啟其他檔,不連網。
唯一的列舉是同步根目錄的直屬項目(辨識唯一 bucket;只取名稱與類型,不輸出),而且每次列舉前都先確認根目錄。

輸出(A4):畫面與候選檔內容相同。錯誤時只輸出 `STOP <代碼>`,不輸出原文、路徑、鍵名、例外訊息。
正規化呼叫 redlight 的 `normalize_skills_manifest`(與閘門同一個函式)。

用法(經 gatepy;不接受任何路徑引數):
  sh .claude/bin/gatepy .claude/portable/synced_manifest_candidate.py

退出碼:0 產生候選;2 停止(未產生可核准的候選)。
"""

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import unicodedata
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_ROOT = os.path.dirname(os.path.dirname(HERE))
_REDLIGHT_PATH = os.path.join(os.path.dirname(HERE), "hooks", "redlight.py")


def _load_redlight():
    """以檔案位置載入 R10 的判定模組(比照 inventory_evidence)。只呼叫它的函式,不改它的任何狀態。

    載入期間停用位元組碼寫入 —— 本工具只准寫一個候選檔,不得在 repo 留下 `__pycache__`。成功或失敗都恢復原設定。
    """
    before = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("_synced_manifest_candidate_redlight", _REDLIGHT_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = before


_rl = _load_redlight()

EXIT_OK = 0
EXIT_STOP = 2
TOOL_NAME = "synced-manifest-candidate"
MAX_BYTES = 1024 * 1024
INVENTORY_MAX_BYTES = 8 * 1024 * 1024
MANIFEST_LOGICAL = _rl.EXT_CONTRACT_PATHS[_rl.EXT_CONTRACT_SKM]
INVENTORY_PARTS = (".agents", "extension-inventory.json")
CANDIDATE_PARTS = (".dev", "inventory-evidence")
VALUE_MAX = 80
TOP_KEYS = ("lastUpdated", "skills")
SKILL_KEYS = ("name", "skillId", "description", "source", "updatedAt")
UNKNOWN_KEYS_CODE = "UNKNOWN_KEYS"
REPORTABLE_FIELDS = ("lastUpdated", "skills", "updatedAt", "name", "source")
GIT_TIMEOUT = 10
_REPARSE_POINT = 0x400
_BAD_CATEGORIES = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")

# 測試替換點(production 不改):檔案狀態、開檔、讀後掛勾、時間戳。
_lstat = os.lstat
_open = io.open
_after_read_hook = None


class Stop(Exception):
    """停止:`code` 是固定的類別代碼;`count` 只在「不符筆數」類使用。不帶任何值或路徑。"""

    def __init__(self, code, count=None):
        Exception.__init__(self, code)
        self.code = code
        self.count = count


def _timestamp(now=None):
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%SZ")


def default_claude_root():
    """與 R10 判定器相同的 fallback:`expanduser("~")/.claude`;家目錄沒有展開 ⇒ 停止。"""
    home = os.path.expanduser("~")
    if home.startswith("~"):
        raise Stop("claude_root_unresolved")
    return os.path.join(home, ".claude")


def _redirected(st):
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool((getattr(st, "st_file_attributes", 0) or 0) & _REPARSE_POINT)


def _layer(path, want_dir, code):
    """一層的狀態:不得是連結或重新導向點;型別須符合。回傳 stat。"""
    try:
        st = _lstat(path)
    except OSError:
        raise Stop(code)
    if _redirected(st):
        raise Stop(code)
    if want_dir and not stat.S_ISDIR(st.st_mode):
        raise Stop(code)
    if not want_dir and not stat.S_ISREG(st.st_mode):
        raise Stop(code)
    return st


def _inside(child, root):
    c = os.path.normcase(os.path.realpath(child))
    r = os.path.normcase(os.path.realpath(root))
    try:
        return os.path.commonpath([c, r]) == r
    except ValueError:
        return False


def _resolve_manifest(claude_root, changed=None):
    """⇒ `(實際路徑, 該檔狀態)`。讀取前後各呼叫一次;`changed` 給了 ⇒ 任何不符都用這個代碼(讀取後)。

    順序:**先確認同步根目錄**是一般目錄、不是連結或重新導向點,才呼叫閘門現行的解析函式 —— 它會列舉同步根目錄
    的直屬項目以辨識唯一 bucket(規格 A3 的限定例外:只取名稱與類型,不進子目錄、不讀內容、不輸出名稱)。
    之後確認 bucket 與檔案兩層,以及實際路徑仍在同步根目錄之下。
    """
    synced_root = os.path.join(os.fspath(claude_root), "skills", "synced")
    if not os.path.lexists(synced_root):
        raise Stop(changed or "path_unresolved")
    _layer(synced_root, True, changed or "path_redirect")
    real = _rl._synced_contract_real_path(claude_root, MANIFEST_LOGICAL)
    if real is None:
        raise Stop(changed or "path_unresolved")
    _layer(os.path.dirname(real), True, changed or "path_redirect")
    st = _layer(real, False, changed or "path_redirect")
    if not _inside(real, synced_root):
        raise Stop(changed or "path_outside_root")
    return real, st


def _same(a, b):
    return (a.st_size, a.st_mtime_ns, a.st_dev, a.st_ino) == (b.st_size, b.st_mtime_ns, b.st_dev, b.st_ino)


def _read_once(path, cap, code_changed, hook=None):
    """開檔一次、讀一次;前後的 lstat / fstat 必須一致,讀到的位元組數須等於狀態中的大小。"""
    before = _lstat(path)
    if _redirected(before) or not stat.S_ISREG(before.st_mode):
        raise Stop(code_changed)
    if before.st_size > cap:
        raise Stop("size_cap")
    try:
        fh = _open(path, "rb")
    except OSError:
        raise Stop(code_changed)
    try:
        s1 = os.fstat(fh.fileno())
        data = fh.read(cap + 1)
        if hook is not None:
            hook()
        s2 = os.fstat(fh.fileno())
    finally:
        fh.close()
    if len(data) > cap:
        raise Stop("size_cap")
    try:
        after = _lstat(path)
    except OSError:
        raise Stop(code_changed)
    if _redirected(after) or not stat.S_ISREG(after.st_mode):
        raise Stop(code_changed)
    if not (_same(before, s1) and _same(s1, s2) and _same(s2, after)) or len(data) != s1.st_size:
        raise Stop(code_changed)
    return data


def _registered_whole(repo_root):
    """repo 內名冊(固定路徑)目前登記的 manifest 整檔指紋;沒有登記 ⇒ None。"""
    agents = os.path.join(os.fspath(repo_root), INVENTORY_PARTS[0])
    path = os.path.join(agents, INVENTORY_PARTS[1])
    _layer(agents, True, "inventory_path_abnormal")
    _layer(path, False, "inventory_path_abnormal")
    data = _read_once(path, INVENTORY_MAX_BYTES, "inventory_path_abnormal")
    try:
        doc = json.loads(data.decode("utf-8"))
        entries = doc["entries"]
        for e in entries:
            if isinstance(e, dict) and e.get("path") == MANIFEST_LOGICAL and isinstance(e.get("sha256"), str):
                return e["sha256"]
    except Exception:
        raise Stop("inventory_unreadable")
    return None


def _presentable(value):
    """A4:字串、長 1～80、無控制 / 格式 / 代理 / 私用 / 未指定字元、無換行、首尾不是空白、與 NFC 相同。"""
    if not isinstance(value, str) or not 1 <= len(value) <= VALUE_MAX:
        return False
    if value != unicodedata.normalize("NFC", value):
        return False
    if value[0].isspace() or value[-1].isspace():
        return False
    return all(unicodedata.category(ch) not in _BAD_CATEGORIES for ch in value)


def _summary(doc):
    skills = doc["skills"]
    top = dict((k, k in doc) for k in TOP_KEYS)
    unknown_top = len([k for k in doc if k not in TOP_KEYS])
    fields = {}
    for k in SKILL_KEYS:
        n = len([s for s in skills if k in s])
        fields[k] = {"present": n, "absent": len(skills) - n}
    unknown_skill = sum(len([k for k in s if k not in SKILL_KEYS]) for s in skills)
    return {"top": top, "skill_fields": fields, "unknown_top_keys": unknown_top,
            "unknown_skill_keys": unknown_skill,
            "anomaly": UNKNOWN_KEYS_CODE if (unknown_top or unknown_skill) else None}


def _git_query(repo_root, args):
    """唯讀 git 查詢 ⇒ `(返回碼, stdout)`。無法執行或逾時 ⇒ 停止;不帶出 git 的原始錯誤。"""
    try:
        p = subprocess.run(["git", "--no-optional-locks"] + args, cwd=os.fspath(repo_root), capture_output=True,
                           timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        raise Stop("candidate_git_unverifiable")
    return p.returncode, p.stdout


def _candidate_path(repo_root, now):
    """候選檔路徑:每一層非連結;未受追蹤且被忽略;同名不存在。必要時建立目錄(建立後再查一次)。"""
    root = os.fspath(repo_root)
    cur = root
    for part in CANDIDATE_PARTS:
        cur = os.path.join(cur, part)
        if not os.path.lexists(cur):
            os.mkdir(cur)
        _layer(cur, True, "candidate_path_abnormal")
    name = "manifest-candidate-%s.json" % _timestamp(now)
    path = os.path.join(cur, name)
    if os.path.lexists(path):
        raise Stop("candidate_exists")
    rel = "/".join(CANDIDATE_PARTS + (name,))
    code, listed = _git_query(root, ["ls-files", "--", rel])
    if code != 0:
        raise Stop("candidate_git_unverifiable")
    if listed.strip():
        raise Stop("candidate_tracked")
    code, _out = _git_query(root, ["check-ignore", "-q", "--", rel])
    if code == 1:
        raise Stop("candidate_not_ignored")
    if code != 0:
        raise Stop("candidate_git_unverifiable")
    return path


def _build(repo_root, claude_root):
    real, before = _resolve_manifest(claude_root)
    data = _read_once(real, MAX_BYTES, "read_changed", hook=_after_read_hook)
    again, after = _resolve_manifest(claude_root, changed="read_changed")
    if again != real or not _same(before, after):
        raise Stop("read_changed")
    res, code = _rl.normalize_skills_manifest(data)
    if code is not None:
        # 欄位位置可能帶著 manifest 裡的鍵名(含路徑、換行)⇒ 只有完全等於固定欄位名時才附上,其餘省略。
        field = code["field"]
        raise Stop("normalization_failed:%s%s" % (code["category"], "/" + field if field in REPORTABLE_FIELDS else ""))
    doc = res["doc"]
    skills = doc["skills"]
    bad = 0
    for s in skills:
        for key in ("name", "source"):
            if not _presentable(s[key]):
                bad += 1
    if bad:
        raise Stop("value_unpresentable", bad)
    registered = _registered_whole(repo_root)
    if registered is None:
        relation = "NOT_REGISTERED"
    elif registered == res["sha256"]:
        relation = "MATCH_REGISTERED"
    else:
        relation = "DIFFERENT"
    dist = {}
    for s in skills:
        dist[s["source"]] = dist.get(s["source"], 0) + 1
    return {"tool": TOOL_NAME, "definition_version": res["definition_version"], "path": MANIFEST_LOGICAL,
            "sha256": res["sha256"], "normalized_sha256": res["normalized_sha256"],
            "registered_relation": relation, "skill_count": len(skills),
            "skills": [{"name": s["name"], "source": s["source"]} for s in skills],
            "source_distribution": [{"source": k, "count": dist[k]} for k in sorted(dist)],
            "structure": _summary(doc)}


def run(repo_root, claude_root, now=None):
    """⇒ `(退出碼, 輸出文字)`。成功時候選檔內容與輸出文字逐位元組相同。"""
    try:
        out = _build(repo_root, claude_root)
        text = json.dumps(out, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        path = _candidate_path(repo_root, now)
        with _open(path, "xb") as fh:
            fh.write(text.encode("utf-8"))
        return EXIT_OK, text
    except Stop as s:
        return EXIT_STOP, "STOP %s%s\n" % (s.code, "" if s.count is None else " count=%d" % s.count)
    except Exception:
        return EXIT_STOP, "STOP internal_error\n"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv:
        sys.stdout.write("STOP no_arguments_accepted\n")
        return EXIT_STOP
    try:
        claude_root = default_claude_root()
    except Stop as s:
        sys.stdout.write("STOP %s\n" % s.code)
        return EXIT_STOP
    rc, text = run(SRC_ROOT, claude_root)
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.flush()
    return rc


if __name__ == "__main__":
    sys.exit(main())
