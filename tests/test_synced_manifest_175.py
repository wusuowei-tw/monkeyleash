# -*- coding: utf-8 -*-
"""票 175 第一刀紅燈:skills 同步根 `manifest.json` 的「純時間戳放行」(名冊 version 6)。

規格唯一來源:票 175 §3.3 與紅燈站交付指令 §3。被測行為**尚未實作**。

進入點只用現行已存在的 `redlight.extension_report`、`gate.check_extension_integrity`、
status 的 `_extension_lines`(端到端:tmp git repo 提交名冊 + tmp claude_root)。不呼叫任何尚不存在的函式名稱。

本檔寫死、之後不得任意更改的約定(實作須照這些名稱):
- 名冊 version 6 的 manifest 基準是一筆 `contract` 項目:
  `{"path": "skills/<bucket>/manifest.json",
    "contract": {"name": "synced-skills-manifest-v1", "pins": {"normalized_sha256": <64 小寫 hex>}}, "note": ...}`
- 阻擋原因代碼沿用 `類別/欄位`(`_contract_code` 慣例),出現在 `report["synced"]["reason"]`:
  contract_pin/normalized_sha256、contract_format/<時間欄位位置>、contract_keys/<時間欄位位置>、
  contract_type/<時間欄位位置>、contract_duplicate_key/<物件位置>、inventory_schema/manifest_baseline、
  drift_ledger/write_failed。
- 被擋的技能檔以邏輯路徑(`skills/<bucket>/...`)列在同一個 reason 裡。
- 漂移帳:`<repo 根>/.dev/synced-drift.jsonl`,每筆一個 JSON 物件,至少含
  `"comparison": "正規化後結構相等"` 與 `"review": "未審閱"`。
- 漂移帳**只在提交時的閘門路徑**(`gate.check_extension_integrity`)寫入(Jeff 2026-12-21 裁決);
  共用判定器 `extension_report`、status、安裝工具、名冊證據工具一律唯讀。漂移帳相關測試(A1/A2/S5/S6)
  經 tmp repo 內那份 gate.py 的 `check_extension_integrity` 驗證;阻擋代碼出現在 `hard_block` 或 violations。

測試資料全部合成;不讀正式名冊、真實家目錄、真實 `.dev/`。基準指紋由本檔 `_normalized_sha` 自算。
"""

import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load_redlight():
    spec = importlib.util.spec_from_file_location(
        "redlight_t175", ROOT / ".claude" / "hooks" / "redlight.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


redlight = _load_redlight()

# ── manifest 結構:2026-12-22 依 Jeff 對真實檔案的限定結構探測修訂 ─────────────────────
#
# 頂層 lastUpdated 是 13 位整數;技能的 updatedAt 是帶時區的 ISO 8601 字串。探測只證明表示形式,不證明時間單位。

ASSUMED_MANIFEST_SHAPE = {
    "skills_key": "skills",                       # 技能清單所在的頂層鍵名
    "time_t0": "2026-12-01T00:00:00.000Z",        # 帶時區的 ISO 8601(技能的 updatedAt)
    "time_t1": "2026-12-15T12:34:56.789Z",
}
SK = ASSUMED_MANIFEST_SHAPE["skills_key"]
T0 = ASSUMED_MANIFEST_SHAPE["time_t0"]
T1 = ASSUMED_MANIFEST_SHAPE["time_t1"]
T2 = "2026-12-20T00:00:00.000Z"
T3 = "2026-12-31T23:59:59Z"
# 與每個 updatedAt 時間成對的頂層 lastUpdated。四個值彼此不同:時間改變的案例,頂層整數也真的改變。
# 只是任意的 13 位整數,不是由時間換算來的。
TOP_TIMES = {T0: 1700000000001, T1: 1700000000022, T2: 1700000000333, T3: 1700000004444}
assert len(set(TOP_TIMES.values())) == 4 and all(len(str(v)) == 13 for v in TOP_TIMES.values())

# ── 本檔定下的名稱(見 docstring)────────────────────────────────────────────────

INVENTORY_VERSION_A1 = 6
MANIFEST_REL = "skills/<bucket>/manifest.json"
MANIFEST_CONTRACT = "synced-skills-manifest-v1"
PIN_KEY = "normalized_sha256"
TIME_PLACEHOLDER = "<normalized-time>"
DRIFT_LEDGER_PARTS = (".dev", "synced-drift.jsonl")
DRIFT_FIELD_COMPARISON = "comparison"
DRIFT_COMPARISON_VALUE = u"正規化後結構相等"
DRIFT_FIELD_REVIEW = "review"
DRIFT_REVIEW_VALUE = u"未審閱"

CODE_FINGERPRINT = "contract_pin/normalized_sha256"
CODE_BASELINE_MISSING = "inventory_schema/manifest_baseline"
CODE_DRIFT_WRITE = "drift_ledger/write_failed"

BUCKET = "zz175-bucket"
MARKER_REL = "skills/.bucket-<bucket>"
MARKER_BYTES = b"marker175\n"
BASE_FILES = {
    "synth-0/SKILL.md": b"# synth-0\nbody zero\n",
    "synth-1/SKILL.md": b"# synth-1\nbody one\n",
}

_ALLOWLIST = {"schema": "monkeyleash.extension-allowlist", "version": 1,
              "dev_mod_files": [], "user_skill_plugins": [], "user_commands": [],
              "project_settings_hook_commands": [], "mcp_json_servers": []}


def _desc(i):
    return "zz175-desc-sentinel-%d" % i


def _skill(i, t):
    return {"skillId": "skill_synth175_%d" % i, "name": "synth-%d" % i, "description": _desc(i),
            "source": "synthetic-origin-175", "updatedAt": t, "meta": {"tags": ["t175"]}}


def _mdoc(t=T0, n=2):
    return {"lastUpdated": TOP_TIMES[t], SK: [_skill(i, t) for i in range(n)]}


def _mbytes(doc):
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


BASE_MANIFEST = _mbytes(_mdoc(T0))


# ── 獨立輔助:正規化指紋(依交付指令 §3.1 自算,不呼叫正式程式)────────────────────


def _no_dup(pairs):
    seen = {}
    for k, v in pairs:
        if k in seen:
            raise ValueError("duplicate key")
        seen[k] = v
    return seen


def _reject_constant(name):
    raise ValueError("non-finite constant: %s" % name)


class _Lit(object):
    """數值的原始字面文字(規格 A2 第 3 點:不轉成浮點數或整數)。"""

    def __init__(self, text):
        self.text = text


def _canon(o):
    if isinstance(o, _Lit):
        return o.text
    if o is True:
        return "true"
    if o is False:
        return "false"
    if o is None:
        return "null"
    if isinstance(o, str):
        return json.dumps(o, ensure_ascii=False)
    if isinstance(o, list):
        return "[" + ",".join(_canon(x) for x in o) + "]"
    assert isinstance(o, dict)
    return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _canon(o[k]) for k in sorted(o)) + "}"


def _normalized_sha(data):
    """測試側獨立實作(規格 A2):去 BOM、嚴格 UTF-8、重複鍵 / 非標準常數拒絕、數值保留原始字面。"""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_no_dup, parse_constant=_reject_constant,
                     parse_int=_Lit, parse_float=_Lit)
    assert isinstance(doc, dict)
    top = doc["lastUpdated"]
    assert isinstance(top, _Lit) and len(top.text) == 13 and set(top.text) <= set("0123456789")
    doc["lastUpdated"] = TIME_PLACEHOLDER
    for s in doc[SK]:
        assert isinstance(s["updatedAt"], str)
        s["updatedAt"] = TIME_PLACEHOLDER
    return hashlib.sha256(_canon(doc).encode("utf-8")).hexdigest()


BASE_NORMALIZED = _normalized_sha(BASE_MANIFEST)


# ── 隔離 ─────────────────────────────────────────────────────────────────────


def _assert_isolated(tmp_path, *paths):
    base = os.path.normcase(os.path.realpath(str(tmp_path)))
    for p in paths:
        rp = os.path.normcase(os.path.realpath(str(p)))
        try:
            inside = os.path.commonpath([base, rp]) == base
        except ValueError:
            inside = False
        if not inside:
            pytest.fail(u"隔離失敗:解析出的根目錄不在 pytest 暫存資料夾之下")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    drive, rest = os.path.splitdrive(str(home))
    monkeypatch.setenv("HOMEDRIVE", drive)
    monkeypatch.setenv("HOMEPATH", rest)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    _assert_isolated(tmp_path, os.path.expanduser("~"))
    return home


# ── 名冊與現場 ───────────────────────────────────────────────────────────────


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _sha_entry(path, sha):
    return {"path": path, "sha256": sha, "note": "t175"}


def _file_entries():
    out = [_sha_entry(MARKER_REL, _sha(MARKER_BYTES))]
    for rel in sorted(BASE_FILES):
        out.append(_sha_entry("skills/<bucket>/" + rel, _sha(BASE_FILES[rel])))
    return out


def _v6_doc(version=INVENTORY_VERSION_A1, with_baseline=True, baseline_bytes=None):
    entries = _file_entries()
    if with_baseline:
        pin = BASE_NORMALIZED if baseline_bytes is None else _normalized_sha(baseline_bytes)
        entries.append({"path": MANIFEST_REL,
                        "contract": {"name": MANIFEST_CONTRACT, "pins": {PIN_KEY: pin}},
                        "note": "t175"})
    entries.sort(key=lambda e: e["path"])
    return {"schema": "monkeyleash.extension-inventory", "version": version, "entries": entries}


def _v2_doc():
    entries = _file_entries() + [_sha_entry(MANIFEST_REL, _sha(BASE_MANIFEST))]
    entries.sort(key=lambda e: e["path"])
    return {"schema": "monkeyleash.extension-inventory", "version": 2, "entries": entries}


def _git(root, *args):
    subprocess.run(["git"] + list(args), cwd=str(root), capture_output=True, check=True)


def _text_file(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    with io.open(str(path), "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _setup(tmp_path, inventory_doc, manifest=None, files=None, ledger_blocked=False, copy_hooks=False,
           ignore_dev=True):
    """`ignore_dev`:tmp repo 的 `.gitignore` 是否忽略 `/.dev/*`(比照上游)。"""
    root = tmp_path / "repo"
    (root / ".agents").mkdir(parents=True)
    (root / ".gitignore").write_bytes(b"/.dev/*\n" if ignore_dev else b"\n")
    if copy_hooks:
        # 提交時閘門入口:把現行 gate.py / redlight.py 複製進 tmp repo,讓 gate.ROOT 指向 tmp repo。
        hooks = root / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        shutil.copy2(str(ROOT / ".claude" / "hooks" / "gate.py"), str(hooks / "gate.py"))
        shutil.copy2(str(ROOT / ".claude" / "hooks" / "redlight.py"), str(hooks / "redlight.py"))
    _text_file(root / ".agents" / "extension-allowlist.json", _ALLOWLIST)
    _text_file(root / ".agents" / "extension-inventory.json", inventory_doc)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", ".agents/extension-allowlist.json", ".agents/extension-inventory.json")
    _git(root, "commit", "-q", "-m", "baseline")
    if ledger_blocked:
        # 漂移帳的位置被一個目錄佔住 ⇒ 追加寫入必然失敗。
        (root.joinpath(*DRIFT_LEDGER_PARTS)).mkdir(parents=True)
    claude = tmp_path / "claude"
    base = claude / "skills" / "synced"
    _write(base / (".bucket-" + BUCKET), MARKER_BYTES)
    _write(base / BUCKET / "manifest.json", BASE_MANIFEST if manifest is None else manifest)
    merged = dict(BASE_FILES)
    merged.update(files or {})
    for rel, data in merged.items():
        _write(base / BUCKET / rel, data)
    return root, claude


def _report(tmp_path, root, claude):
    _assert_isolated(tmp_path, root, claude)
    rep = redlight.extension_report(str(root), str(claude))
    _assert_isolated(tmp_path, rep["claude_root"])
    return rep


def _gate_check(tmp_path, monkeypatch, root, claude, patches=None):
    """提交時的閘門入口:tmp repo 內那份 gate.py 的 `check_extension_integrity([])`(claude_root 注入 tmp)。

    `patches`:`{名稱: 替身}`,以 raising=False 注入(名稱尚不存在時不在 fixture 階段出錯)。"""
    _assert_isolated(tmp_path, root, claude)
    spec = importlib.util.spec_from_file_location("gate_t175_%s_%d" % (tmp_path.name, len(_GATE_LOADS)),
                                                  str(root / ".claude" / "hooks" / "gate.py"))
    _GATE_LOADS.append(1)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _assert_isolated(tmp_path, mod.ROOT)
    monkeypatch.setattr(mod, "_extension_claude_root", lambda: str(claude))
    for name, value in (patches or {}).items():
        monkeypatch.setattr(mod, name, value, raising=False)
    return mod.check_extension_integrity([])


_GATE_LOADS = []


def _status_lines(tmp_path, monkeypatch, root, claude):
    """status 使用的呼叫路徑:`.claude/portable/status.py` 的 `_extension_lines(root)`(claude_root 注入 tmp)。"""
    _assert_isolated(tmp_path, root, claude)
    spec = importlib.util.spec_from_file_location("status_t175_%s" % tmp_path.name,
                                                  str(ROOT / ".claude" / "portable" / "status.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_extension_claude_root", lambda: str(claude))
    return mod, mod._extension_lines(str(root))


def _assert_gate_blocked_with(res, code):
    assert isinstance(res, dict), res
    text = u"\n".join([res.get("hard_block") or u""] + list(res.get("violations") or []))
    assert text, res
    assert code in text, (code, text)


def _ledger(root):
    return root.joinpath(*DRIFT_LEDGER_PARTS)


def _ledger_lines(root):
    p = _ledger(root)
    if not p.is_file():
        return []
    return [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _assert_blocked_with(rep, code):
    v = rep["synced"]
    assert isinstance(v, dict), rep["reason"]
    assert v["verified"] is False, v
    assert code in (v.get("reason") or u""), (code, v.get("reason"))
    assert rep["state"] != redlight.EXT_DECLARED_OK, rep["state"]


def _time_only():
    return _mbytes(_mdoc(T1))


def _mutated(fn):
    doc = _mdoc(T1)
    fn(doc)
    return _mbytes(doc)


# ── 放行(預期現在紅)─────────────────────────────────────────────────────────


def test_A1_time_only_change_passes_and_records_drift(tmp_path, monkeypatch):
    """A1(提交時閘門入口):version 6、基準已登記;只有 lastUpdated 與各 updatedAt 改值 ⇒ 放行,漂移帳多一筆。"""
    data = _time_only()
    assert data != BASE_MANIFEST
    assert _normalized_sha(data) == BASE_NORMALIZED
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data, copy_hooks=True)
    before = len(_ledger_lines(root))
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is None, res["hard_block"]
    assert res["violations"] == [], res["violations"]
    assert len(_ledger_lines(root)) == before + 1


def _reordered(o):
    if isinstance(o, dict):
        return dict((k, _reordered(o[k])) for k in reversed(list(o)))
    if isinstance(o, list):
        return [_reordered(x) for x in o]
    return o


def test_A2_key_order_and_whitespace_do_not_matter(tmp_path, monkeypatch):
    """A2(提交時閘門入口):同 A1,另外只改物件鍵順序與排版 ⇒ 放行,漂移帳多一筆。"""
    data = (json.dumps(_reordered(_mdoc(T1)), ensure_ascii=False, indent=5) + "\n\n").encode("utf-8")
    assert _normalized_sha(data) == BASE_NORMALIZED
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data, copy_hooks=True)
    before = len(_ledger_lines(root))
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is None, res["hard_block"]
    assert res["violations"] == [], res["violations"]
    assert len(_ledger_lines(root)) == before + 1


# ── 應擋:正規化指紋不同(預期現在紅:原因代碼不符)──────────────────────────────


def _set(path, value):
    def fn(doc):
        node = doc
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
    return fn


_FINGERPRINT_CASES = [
    ("T-a-description", _set((SK, 0, "description"), "zz175-desc-changed")),
    ("T-b-skillId", _set((SK, 0, "skillId"), "skill_synth175_changed")),
    ("T-ah-unknown-top-field", _set(("zzUnknownTop175",), "x")),
    ("T-ai-skills-swapped", lambda doc: doc[SK].reverse()),
    ("T-al-nested-updatedAt", _set((SK, 0, "meta", "updatedAt"), T1)),
    ("S1-source", _set((SK, 0, "source"), "other-origin-175")),
    ("S2-skill-added", lambda doc: doc[SK].append(_skill(2, T1))),
    ("S3-skill-removed", lambda doc: doc[SK].pop()),
]


@pytest.mark.parametrize("case, fn", _FINGERPRINT_CASES, ids=[c[0] for c in _FINGERPRINT_CASES])
def test_fingerprint_mismatch_blocks(tmp_path, case, fn):
    """T-a/T-b/T-ah/T-ai/T-al/S1/S2/S3:時間欄位改值之外另有變動 ⇒ 擋,contract_pin/normalized_sha256。"""
    data = _mutated(fn)
    assert _normalized_sha(data) != BASE_NORMALIZED, case
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data)
    _assert_blocked_with(_report(tmp_path, root, claude), CODE_FINGERPRINT)


# ── 應擋:時間欄位本身不合格(預期現在紅)────────────────────────────────────────


def _del(path):
    def fn(doc):
        node = doc
        for key in path[:-1]:
            node = node[key]
        del node[path[-1]]
    return fn


_TIME_CASES = [
    ("T-c-format", _set((SK, 0, "updatedAt"), "not-a-time"), "contract_format/skills[0].updatedAt"),
    ("T-af-lastUpdated-missing", _del(("lastUpdated",)), "contract_keys/lastUpdated"),
    ("T-af-updatedAt-missing", _del((SK, 1, "updatedAt")), "contract_keys/skills[1].updatedAt"),
    ("T-ag-number", _set(("lastUpdated",), 1765000000), "contract_format/lastUpdated"),   # 10 位;型別的覆蓋見字串案例
    ("T-ag-null", _set((SK, 0, "updatedAt"), None), "contract_type/skills[0].updatedAt"),
]


@pytest.mark.parametrize("case, fn, code", _TIME_CASES, ids=[c[0] for c in _TIME_CASES])
def test_time_field_invalid_blocks(tmp_path, case, fn, code):
    """T-c/T-af/T-ag:時間欄位格式錯、缺少、非字串 ⇒ 擋,各自代碼。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_mutated(fn))
    _assert_blocked_with(_report(tmp_path, root, claude), code)


# ── 應擋:重複鍵(預期現在紅)──────────────────────────────────────────────────


def _dup_text(kind):
    text = _time_only().decode("utf-8")
    if kind == "top":
        old = u'"lastUpdated": %d' % TOP_TIMES[T1]
        new = old + u", " + old
    else:
        old = u'"name": "synth-0"'
        new = old + u", " + old
    assert text.count(old) == 1, kind
    return text.replace(old, new).encode("utf-8")


@pytest.mark.parametrize("kind, code", [("top", "contract_duplicate_key/$"),
                                        ("skill", "contract_duplicate_key/skills[0]")], ids=["top", "skill0"])
def test_T_ae_duplicate_key_blocks(tmp_path, kind, code):
    """T-ae:manifest 某物件內有重複鍵(值相同也算)⇒ 擋。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_dup_text(kind))
    _assert_blocked_with(_report(tmp_path, root, claude), code)


# ── 應擋:名冊缺基準、漂移帳寫不進去(預期現在紅)──────────────────────────────────


def test_T_ak_v6_without_baseline_blocks(tmp_path):
    """T-ak:version 6 但名冊缺 manifest 基準那一筆 ⇒ 擋,inventory_schema/manifest_baseline。"""
    root, claude = _setup(tmp_path, _v6_doc(with_baseline=False), manifest=_time_only())
    _assert_blocked_with(_report(tmp_path, root, claude), CODE_BASELINE_MISSING)


def test_S6_drift_ledger_unwritable_blocks(tmp_path, monkeypatch):
    """S6(提交時閘門入口):正規化指紋相符,但漂移帳無法寫入 ⇒ 擋,drift_ledger/write_failed。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), ledger_blocked=True, copy_hooks=True)
    _assert_isolated(tmp_path, _ledger(root))
    _assert_gate_blocked_with(_gate_check(tmp_path, monkeypatch, root, claude), CODE_DRIFT_WRITE)


# ── 應擋:阻擋優先、列出被擋項目(預期現在紅)──────────────────────────────────────

_CHANGED_SKILL = "synth-0/SKILL.md"
_CHANGED_SKILL_REL = "skills/<bucket>/" + _CHANGED_SKILL


def test_S7_manifest_passable_but_other_file_mismatch_blocks(tmp_path):
    """S7:manifest 只有時間欄位改變,同時另一個技能檔整檔指紋不符 ⇒ 整體擋,列出那個技能檔。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(),
                          files={_CHANGED_SKILL: b"# synth-0\nbody zero CHANGED\n"})
    rep = _report(tmp_path, root, claude)
    _assert_blocked_with(rep, _CHANGED_SKILL_REL)
    assert rep["synced"]["mismatch"] == 1, rep["synced"]


def test_S8_v6_unchanged_manifest_other_file_mismatch_blocks(tmp_path):
    """S8(原列回歸守衛;現行因版本不認得而擋,故改斷言專屬原因並歸入應擋):
    version 6、manifest 未變,某技能檔整檔指紋不符 ⇒ 擋,列出該檔,內容不符 1。"""
    root, claude = _setup(tmp_path, _v6_doc(), files={_CHANGED_SKILL: b"# synth-0\nbody zero CHANGED\n"})
    rep = _report(tmp_path, root, claude)
    _assert_blocked_with(rep, _CHANGED_SKILL_REL)
    assert rep["synced"]["mismatch"] == 1, rep["synced"]


# ── 漂移帳內容(預期現在紅)───────────────────────────────────────────────────


def _path_needles(*paths):
    out = set()
    for p in paths:
        for s in (str(p), pathlib.Path(str(p)).as_posix(), os.path.realpath(str(p))):
            out.add(s)
            out.add(json.dumps(s)[1:-1])
    return [n for n in out if n]


def test_S5_drift_record_content(tmp_path, monkeypatch, _isolated_home):
    """S5(提交時閘門入口):A1 放行後那筆紀錄 —— 無「安全」「已驗證」;有「未審閱」與「正規化後結構相等」;
    不含 manifest 原始內容(description);不含假家目錄或暫存路徑。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    _gate_check(tmp_path, monkeypatch, root, claude)
    lines = _ledger_lines(root)
    assert len(lines) == 1, lines
    line = lines[0]
    rec = json.loads(line)
    assert isinstance(rec, dict), rec
    assert rec.get(DRIFT_FIELD_COMPARISON) == DRIFT_COMPARISON_VALUE, rec
    assert rec.get(DRIFT_FIELD_REVIEW) == DRIFT_REVIEW_VALUE, rec
    for banned in (u"安全", u"已驗證"):
        assert banned not in line, banned
    for i in range(2):
        assert _desc(i) not in line
    for needle in _path_needles(tmp_path, _isolated_home, claude, root):
        assert needle not in line


# ── 甲(實作轉綠站補件):正規化定義 A2 的邊界 ──────────────────────────────────────


def _with_number(literal, t=T0):
    """manifest 第 0 筆技能 meta 內放一個數值;以原始字面文字寫入(不經 Python 數值轉換)。"""
    doc = _mdoc(t)
    doc[SK][0]["meta"]["n"] = "__T175_NUMBER__"
    text = _mbytes(doc).decode("utf-8")
    assert text.count('"__T175_NUMBER__"') == 1
    return text.replace('"__T175_NUMBER__"', literal).encode("utf-8")


@pytest.mark.parametrize("base, changed", [
    ("0.30000000000000001", "0.3"),            # 兩者在雙精度下相等,字面不同
    ("9007199254740993", "9007199254740992"),  # 超出雙精度整數可分辨範圍
    ("1", "1.0"),                              # 同一數值改寫法
], ids=["float-beyond-double", "int-beyond-double", "1-to-1.0"])
def test_numeric_literal_difference_blocks(tmp_path, base, changed):
    """A2 第 3 點:數值以原始字面保留;僅非時間數值字面不同 ⇒ 指紋不同 ⇒ 擋。"""
    base_bytes, new_bytes = _with_number(base), _with_number(changed, T1)
    assert _normalized_sha(base_bytes) != _normalized_sha(new_bytes)
    root, claude = _setup(tmp_path, _v6_doc(baseline_bytes=base_bytes), manifest=new_bytes)
    _assert_blocked_with(_report(tmp_path, root, claude), CODE_FINGERPRINT)


def test_numeric_literal_same_passes_judgement(tmp_path):
    """正控:數值字面相同、只有時間欄位改值 ⇒ 判定器 synced verified(避免上一支只靠「全部都擋」而綠)。"""
    base_bytes, new_bytes = _with_number("0.30000000000000001"), _with_number("0.30000000000000001", T1)
    root, claude = _setup(tmp_path, _v6_doc(baseline_bytes=base_bytes), manifest=new_bytes)
    rep = _report(tmp_path, root, claude)
    assert rep["synced"]["verified"] is True, rep["synced"]


_SHAPE_CASES = [
    ("skills-object", _set((SK,), {"a": 1}), "contract_type/skills"),
    ("skills-string", _set((SK,), "x"), "contract_type/skills"),
    ("skills-null", _set((SK,), None), "contract_type/skills"),
    ("skills-missing", _del((SK,)), "contract_keys/skills"),
    ("element-not-object", lambda doc: doc[SK].__setitem__(0, "x"), "contract_type/skills[0]"),
    ("month-13", _set((SK, 0, "updatedAt"), "2026-13-01T00:00:00Z"), "contract_format/skills[0].updatedAt"),
    ("no-timezone", _set((SK, 0, "updatedAt"), "2026-12-01T00:00:00"), "contract_format/skills[0].updatedAt"),
    ("date-only", _set((SK, 0, "updatedAt"), "2026-12-01"), "contract_format/skills[0].updatedAt"),
    ("fraction-10", _set((SK, 0, "updatedAt"), "2026-12-01T00:00:00.1234567890Z"),
     "contract_format/skills[0].updatedAt"),
    ("name-missing", _del((SK, 0, "name")), "contract_keys/skills[0].name"),
    ("source-missing", _del((SK, 0, "source")), "contract_keys/skills[0].source"),
    ("name-not-string", _set((SK, 0, "name"), 7), "contract_type/skills[0].name"),
    ("source-not-string", _set((SK, 0, "source"), None), "contract_type/skills[0].source"),
]


@pytest.mark.parametrize("case, fn, code", _SHAPE_CASES, ids=[c[0] for c in _SHAPE_CASES])
def test_shape_and_time_format_invalid_blocks(tmp_path, case, fn, code):
    """A2 第 4 點:skills 型別、元素型別、時間格式、name/source 存在與型別 ⇒ 擋,各自代碼。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_mutated(fn))
    _assert_blocked_with(_report(tmp_path, root, claude), code)


@pytest.mark.parametrize("value", ["2026-12-01T00:00:00Z", "2026-12-01T00:00:00.123456789+08:00",
                                   "2026-12-01T00:00:00-05:30"], ids=["Z", "9digits-plus", "minus"])
def test_time_format_accepted_variants_pass(tmp_path, value):
    """正控:A2 時間格式允許的寫法(無小數、9 位小數、±hh:mm)⇒ 只改時間時 synced verified。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_mutated(_set((SK, 0, "updatedAt"), value)))
    rep = _report(tmp_path, root, claude)
    assert rep["synced"]["verified"] is True, rep["synced"]


def test_bom_is_ignored(tmp_path):
    """A2 第 1 點:開頭 UTF-8 BOM 去除後再解析 ⇒ 只改時間 + 加 BOM 仍 verified。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=b"\xef\xbb\xbf" + _time_only())
    rep = _report(tmp_path, root, claude)
    assert rep["synced"]["verified"] is True, rep["synced"]


def test_manifest_over_1mib_blocks(tmp_path):
    """manifest 大小上限 1 MiB,超過即擋(contract_read/size_cap)。"""
    data = _time_only().rstrip(b"\n") + b" " * (1024 * 1024) + b"\n"
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data)
    _assert_blocked_with(_report(tmp_path, root, claude), "contract_read/size_cap")


def test_judgement_and_observation_must_be_the_same_bytes(tmp_path):
    """同一份資料:走訪時算的整檔指紋與判定時讀到的位元組不一致 ⇒ 擋(contract_read/manifest_changed)。

    以 `extension_report` 既有的 read_bytes 注入,讓走訪看到另一份位元組;判定那一次讀的是磁碟原檔。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only())
    other = _mbytes(_mdoc(T2))

    def read_bytes(path):
        if os.path.basename(str(path)) == "manifest.json":
            return other
        with io.open(str(path), "rb") as fh:
            return fh.read()
    _assert_isolated(tmp_path, root, claude)
    rep = redlight.extension_report(str(root), str(claude), read_bytes=read_bytes)
    _assert_blocked_with(rep, "contract_read/manifest_changed")


def test_walk_fingerprint_missing_blocks(tmp_path):
    """設計 (i):走訪時讀不到 manifest(整檔指紋缺失)⇒ 擋(contract_read/manifest_changed)。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only())

    def read_bytes(path):
        if os.path.basename(str(path)) == "manifest.json":
            raise OSError("unreadable during walk")
        with io.open(str(path), "rb") as fh:
            return fh.read()
    _assert_isolated(tmp_path, root, claude)
    rep = redlight.extension_report(str(root), str(claude), read_bytes=read_bytes)
    _assert_blocked_with(rep, "contract_read/manifest_changed")


class _StripManifestSha(object):
    """替身判定器:照常判定,之後把 surfaces 裡 manifest 的整檔指紋拿掉 —— 模擬提交入口拿不到必要指紋。"""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def extension_report(self, *args, **kwargs):
        rep = self._real.extension_report(*args, **kwargs)
        surfaces = rep.get("surfaces") or {}
        surfaces["synced_files"] = [(p, None if p == MANIFEST_REL else s)
                                    for p, s in (surfaces.get("synced_files") or [])]
        return rep


def test_commit_entry_without_manifest_fingerprint_blocks(tmp_path, monkeypatch):
    """設計 (i):提交入口未取得 manifest 的整檔指紋 ⇒ 擋(drift_ledger/manifest_sha_missing),不寫漂移帳。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    fake = _StripManifestSha(redlight)
    res = _gate_check(tmp_path, monkeypatch, root, claude, patches={"_redlight": lambda: fake})
    _assert_gate_blocked_with(res, "drift_ledger/manifest_sha_missing")
    assert _ledger_lines(root) == []


# ── 甲(實作轉綠站補件):漂移帳去重與讀取失敗(提交時閘門入口)──────────────────────


def test_drift_ledger_created_when_absent(tmp_path, monkeypatch):
    """漂移帳不存在 ⇒ 建立並寫入第一筆,含整檔指紋、正規化指紋、基準識別。"""
    data = _time_only()
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data, copy_hooks=True)
    assert not _ledger(root).exists()
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is None and res["violations"] == [], res
    lines = _ledger_lines(root)
    assert len(lines) == 1, lines
    rec = json.loads(lines[0])
    assert rec.get("path") == MANIFEST_REL, rec
    assert rec.get("sha256") == _sha(data), rec
    assert rec.get("normalized_sha256") == BASE_NORMALIZED, rec
    assert isinstance(rec.get("baseline"), dict) and rec["baseline"].get(PIN_KEY) == BASE_NORMALIZED, rec


def test_drift_ledger_dedup_same_whole_hash(tmp_path, monkeypatch):
    """去重:同一基準、同一目標、整檔指紋與上一筆相同 ⇒ 不追加;整檔指紋不同 ⇒ 追加一筆。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    _gate_check(tmp_path, monkeypatch, root, claude)
    _gate_check(tmp_path, monkeypatch, root, claude)
    assert len(_ledger_lines(root)) == 1, _ledger_lines(root)
    _write(claude / "skills" / "synced" / BUCKET / "manifest.json", _mbytes(_mdoc(T3)))
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is None and res["violations"] == [], res
    assert len(_ledger_lines(root)) == 2, _ledger_lines(root)


def test_drift_ledger_unreadable_blocks_and_leaves_bytes(tmp_path, monkeypatch):
    """漂移帳已存在但無法讀取 ⇒ 擋(drift_ledger/read_failed),帳本位元組不變。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    before = b'{"path": "skills/<bucket>/manifest.json", "sha256": "x"}\n'
    _write(_ledger(root), before)

    def boom(_path):
        raise OSError("unreadable")
    res = _gate_check(tmp_path, monkeypatch, root, claude, patches={"_drift_ledger_read_bytes": boom})
    _assert_gate_blocked_with(res, "drift_ledger/read_failed")
    assert _ledger(root).read_bytes() == before


def test_drift_ledger_corrupt_last_line_blocks_and_leaves_bytes(tmp_path, monkeypatch):
    """漂移帳最後一行格式損壞 ⇒ 擋(drift_ledger/corrupt),帳本位元組不變(不修復、不覆寫、不略過)。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    before = b'{"ok": 1}\n{not json\n'
    _write(_ledger(root), before)
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    _assert_gate_blocked_with(res, "drift_ledger/corrupt")
    assert _ledger(root).read_bytes() == before


# ── 漂移帳未受保護 ⇒ 硬擋(先確認未受追蹤且受到忽略,再讀帳本 / 去重 / 寫入)──────────────

CODE_LEDGER_NOT_IGNORED = "drift_ledger/ledger_not_ignored"
CODE_LEDGER_TRACKED = "drift_ledger/ledger_tracked"
CODE_LEDGER_UNVERIFIABLE = "drift_ledger/ledger_unverifiable"
LEDGER_IGNORE_PATTERN = "/.dev/synced-drift.jsonl"


def _git_status(root):
    return subprocess.run(["git", "status", "--porcelain=v1", "--untracked-files=all", "--ignored"],
                          cwd=str(root), capture_output=True, check=True).stdout


def _no_bytecode(monkeypatch):
    """載入 tmp repo 內的模組時不產生 __pycache__,讓 git status 的前後比對只反映閘門自己的動作。"""
    import sys
    monkeypatch.setattr(sys, "dont_write_bytecode", True)


def test_drift_ledger_not_ignored_blocks_and_creates_nothing(tmp_path, monkeypatch):
    """version 6、靠正規化放行、.dev/ 未被忽略 ⇒ 擋;帳本檔與 .dev/ 不被建立;git status 不變;訊息附忽略樣式。"""
    _no_bytecode(monkeypatch)
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True, ignore_dev=False)
    before = _git_status(root)
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    _assert_gate_blocked_with(res, CODE_LEDGER_NOT_IGNORED)
    assert LEDGER_IGNORE_PATTERN in res["hard_block"], res["hard_block"]
    assert not (root / ".dev").exists()
    assert _git_status(root) == before


def test_drift_ledger_tracked_blocks_and_leaves_bytes(tmp_path, monkeypatch):
    """帳本檔已受追蹤(即使樣式會忽略它)⇒ 擋,內容不變。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    before = b'{"path": "t175-tracked"}\n'
    _write(_ledger(root), before)
    _git(root, "add", "-f", "/".join(DRIFT_LEDGER_PARTS))
    _git(root, "commit", "-q", "-m", "track drift ledger")
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    _assert_gate_blocked_with(res, CODE_LEDGER_TRACKED)
    assert _ledger(root).read_bytes() == before


@pytest.mark.parametrize("query", ["_git_check_ignore", "_git_ls_files"])
@pytest.mark.parametrize("failure", ["timeout", "error-exit"])
def test_drift_ledger_protection_query_failure_blocks(tmp_path, monkeypatch, query, failure):
    """忽略 / 追蹤的查詢逾時或回報錯誤 ⇒ 擋,不建立帳本。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)

    def broken(_root, _rel):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd="git", timeout=1)
        return subprocess.CompletedProcess(args=["git"], returncode=128, stdout=b"", stderr=b"fatal")
    res = _gate_check(tmp_path, monkeypatch, root, claude, patches={query: broken})
    _assert_gate_blocked_with(res, CODE_LEDGER_UNVERIFIABLE)
    assert not (root / ".dev").exists()


def test_drift_ledger_dedup_does_not_skip_protection_check(tmp_path, monkeypatch):
    """去重後不需寫入、但 .dev/ 已不再被忽略 ⇒ 仍然擋;確認之前不讀帳本;帳本位元組不變。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    first = _gate_check(tmp_path, monkeypatch, root, claude)
    assert first["hard_block"] is None and len(_ledger_lines(root)) == 1, first["hard_block"]
    before = _ledger(root).read_bytes()
    (root / ".gitignore").write_bytes(b"\n")
    reads = []

    def recording(path):
        reads.append(1)
        with io.open(str(path), "rb") as fh:
            return fh.read()
    res = _gate_check(tmp_path, monkeypatch, root, claude, patches={"_drift_ledger_read_bytes": recording})
    _assert_gate_blocked_with(res, CODE_LEDGER_NOT_IGNORED)
    assert reads == []
    assert _ledger(root).read_bytes() == before


_LEDGER_MESSAGE_HEAD = u"[R10/fail-closed] %s：漂移帳（.dev/synced-drift.jsonl）"
_LEDGER_MESSAGES = {
    "not-ignored": (CODE_LEDGER_NOT_IGNORED,
                    u"未被忽略。請在 .gitignore 加入 /.dev/synced-drift.jsonl，並檢查是否有否定樣式（以 ! 開頭）蓋過它",
                    [u"加入 " + LEDGER_IGNORE_PATTERN, u"否定樣式"], []),
    "tracked": (CODE_LEDGER_TRACKED,
                u"已受 Git 追蹤。請保留本機的帳本檔案；由使用者確認後自行處理它的 Git 追蹤狀態，"
                u"之後再確認這個路徑受到忽略。只加入忽略樣式不能解決",
                [u"保留本機的帳本檔案", u"由使用者確認後自行處理", u"再確認這個路徑受到忽略"], [u"刪除", u"移除", u"請在 .gitignore 加入"]),
    "unverifiable": (CODE_LEDGER_UNVERIFIABLE,
                     u"無法確認是否未受 Git 追蹤且受到忽略。請先排除 git 查詢失敗或逾時的原因，再重試",
                     [u"先排除 git 查詢失敗", u"再重試"], [u".gitignore", u"加入"]),
}


@pytest.mark.parametrize("case", ["not-ignored", "tracked", "unverifiable"])
def test_drift_ledger_block_message_gives_the_right_remedy(tmp_path, monkeypatch, case):
    """三種情境各自顯示正確的處理方式;閘門只提示,不自動修復(忽略設定、追蹤狀態、帳本都不變)。"""
    code, body, needed, banned = _LEDGER_MESSAGES[case]
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True,
                          ignore_dev=(case != "not-ignored"))
    patches = {}
    if case == "tracked":
        _write(_ledger(root), b'{"path": "t175-tracked"}\n')
        _git(root, "add", "-f", "/".join(DRIFT_LEDGER_PARTS))
        _git(root, "commit", "-q", "-m", "track drift ledger")
    elif case == "unverifiable":
        patches["_git_check_ignore"] = lambda _root, _rel: subprocess.CompletedProcess(
            args=["git"], returncode=128, stdout=b"", stderr=b"fatal")

    def snapshot():
        listed = subprocess.run(["git", "ls-files", "-s"], cwd=str(root), capture_output=True, check=True).stdout
        ledger = _ledger(root).read_bytes() if _ledger(root).exists() else None
        return (root / ".gitignore").read_bytes(), listed, ledger
    before = snapshot()
    message = _gate_check(tmp_path, monkeypatch, root, claude, patches=patches)["hard_block"]
    for text in needed:
        assert text in message, (text, message)
    for text in banned:
        assert text not in message, (text, message)
    assert message == (_LEDGER_MESSAGE_HEAD % code) + body + u"（帳本路徑：/.dev/synced-drift.jsonl）；commit 已擋下", message
    for private in (str(tmp_path), "synth-0", "synth-1", _desc(0)):
        assert private not in message, message
    assert snapshot() == before


@pytest.mark.parametrize("case", ["v2-pass", "v6-blocked-anyway"])
def test_guard_no_protection_check_when_not_relying_on_normalization(tmp_path, monkeypatch, case):
    """回歸守衛:version 2 放行、或 version 6 本來就該擋 ⇒ 不做帳本保護確認,行為與之前相同,不建立 .dev/。"""
    calls = []

    def recording(_root, _rel):
        calls.append(1)
        return subprocess.CompletedProcess(args=["git"], returncode=1, stdout=b"", stderr=b"")
    if case == "v2-pass":
        doc, manifest = _v2_doc(), None
    else:
        doc, manifest = _v6_doc(), _mutated(_set((SK, 0, "description"), "zz175-desc-changed"))
    root, claude = _setup(tmp_path, doc, manifest=manifest, copy_hooks=True, ignore_dev=False)
    res = _gate_check(tmp_path, monkeypatch, root, claude,
                      patches={"_git_check_ignore": recording, "_git_ls_files": recording})
    if case == "v2-pass":
        assert res["hard_block"] is None and res["violations"] == [], res["hard_block"]
    else:
        _assert_gate_blocked_with(res, CODE_FINGERPRINT)
        assert "drift_ledger/" not in res["hard_block"], res["hard_block"]
    assert calls == []
    assert not (root / ".dev").exists()


# ── 規格修訂 2026-12-22:頂層 lastUpdated 為 13 位無號整數字面 ─────────────────────────


def _changed_fields(data):
    """與基準相比,兩種時間欄位哪些真的變了 ⇒ (頂層 lastUpdated, 任一技能的 updatedAt)。"""
    base, now = json.loads(BASE_MANIFEST.decode("utf-8")), json.loads(data.decode("utf-8"))
    return (now["lastUpdated"] != base["lastUpdated"],
            [s["updatedAt"] for s in now[SK]] != [s["updatedAt"] for s in base[SK]])


def test_only_top_integer_changes_passes(tmp_path):
    """正例:只有頂層 lastUpdated(13 位整數)改變 ⇒ 整檔指紋不同、正規化指紋相同、放行。"""
    data = _mbytes(dict(_mdoc(T0), lastUpdated=TOP_TIMES[T1]))
    assert _changed_fields(data) == (True, False)
    assert _sha(data) != _sha(BASE_MANIFEST) and _normalized_sha(data) == BASE_NORMALIZED
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data)
    rep = _report(tmp_path, root, claude)
    assert rep["synced"]["verified"] is True, rep["synced"]


def test_only_skill_updated_at_changes_passes(tmp_path):
    """正例:只有技能的 updatedAt 改變 ⇒ 整檔指紋不同、正規化指紋相同、放行。"""
    doc = _mdoc(T0)
    doc[SK][1]["updatedAt"] = T1
    data = _mbytes(doc)
    assert _changed_fields(data) == (False, True)
    assert _sha(data) != _sha(BASE_MANIFEST) and _normalized_sha(data) == BASE_NORMALIZED
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data)
    rep = _report(tmp_path, root, claude)
    assert rep["synced"]["verified"] is True, rep["synced"]


def test_both_time_fields_change_passes_the_commit_gate(tmp_path, monkeypatch):
    """正例:兩者同時改變,經正式提交閘門 ⇒ 放行,漂移帳多一筆,紀錄的整檔指紋就是這一份。"""
    data = _time_only()
    assert _changed_fields(data) == (True, True)
    assert _sha(data) != _sha(BASE_MANIFEST) and _normalized_sha(data) == BASE_NORMALIZED
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data, copy_hooks=True)
    assert _ledger_lines(root) == []
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is None, res["hard_block"]
    lines = _ledger_lines(root)
    assert res["violations"] == [] and len(lines) == 1, lines
    assert json.loads(lines[0])["sha256"] == _sha(data)


_BAD_TOP_LITERALS = [
    ("string-time", '"2026-12-15T12:34:56.789Z"', "contract_type/lastUpdated"),
    ("string-13-digits", '"1700000000022"', "contract_type/lastUpdated"),
    ("true", "true", "contract_type/lastUpdated"),
    ("null", "null", "contract_type/lastUpdated"),
    ("array", "[1700000000022]", "contract_type/lastUpdated"),
    ("object", '{"value": 1700000000022}', "contract_type/lastUpdated"),
    ("12-digits", "170000000002", "contract_format/lastUpdated"),
    ("14-digits", "17000000000222", "contract_format/lastUpdated"),
    ("negative", "-1700000000022", "contract_format/lastUpdated"),
    ("fraction", "1700000000022.0", "contract_format/lastUpdated"),
    ("exponent", "1700000000022e0", "contract_format/lastUpdated"),
    ("exponent-13-chars", "17000000000e2", "contract_format/lastUpdated"),
    ("missing", None, "contract_keys/lastUpdated"),
]


@pytest.mark.parametrize("case, literal, code", _BAD_TOP_LITERALS, ids=[c[0] for c in _BAD_TOP_LITERALS])
def test_top_last_updated_literal_must_be_13_digits(tmp_path, case, literal, code):
    """應擋:頂層 lastUpdated 不是 JSON 數值 ⇒ contract_type;是數值但不是 13 位無號整數字面 ⇒ contract_format;
    缺少 ⇒ contract_keys。以原始字面寫入,不經 Python 數值轉換。"""
    text = _time_only().decode("utf-8")
    old = '"lastUpdated": %d' % TOP_TIMES[T1]
    assert text.count(old) == 1
    if literal is None:
        assert text.count(old + ",") == 1
        data = text.replace(old + ",", "").encode("utf-8")
        assert "lastUpdated" not in json.loads(data.decode("utf-8"))
    else:
        data = text.replace(old, '"lastUpdated": ' + literal).encode("utf-8")
    root, claude = _setup(tmp_path, _v6_doc(), manifest=data)
    _assert_blocked_with(_report(tmp_path, root, claude), code)


def test_last_updated_in_another_position_is_ordinary_content(tmp_path):
    """應擋:非固定位置的 lastUpdated(同樣是 13 位整數)改值 ⇒ 指紋不同,contract_pin。"""
    base, now = _mdoc(T0), _mdoc(T1)
    base[SK][0]["meta"]["lastUpdated"] = TOP_TIMES[T0]
    now[SK][0]["meta"]["lastUpdated"] = TOP_TIMES[T1]
    base_bytes, data = _mbytes(base), _mbytes(now)
    assert _normalized_sha(base_bytes) != _normalized_sha(data)
    root, claude = _setup(tmp_path, _v6_doc(baseline_bytes=base_bytes), manifest=data)
    _assert_blocked_with(_report(tmp_path, root, claude), CODE_FINGERPRINT)


# ── F-03:去重與追加之前驗證整份漂移帳 ─────────────────────────────────────────────

CODE_LEDGER_CORRUPT = "drift_ledger/corrupt"
LEDGER_FIELDS = ("ts", "kind", "rule", "tier", "path", "comparison", "review", "sha256", "normalized_sha256",
                 "normalization_version", "baseline", "read_note")
LEDGER_BASELINE_FIELDS = ("contract", "normalized_sha256", "inventory_blob")


def _line(rec):
    return json.dumps(rec, ensure_ascii=False).encode("utf-8")


def _history(rec):
    """一筆有效的歷史紀錄:指紋與基準都和現行不同。"""
    old = json.loads(json.dumps(rec))
    old.update({"ts": "2026-01-02T03:04:05+00:00", "sha256": "a" * 64, "normalized_sha256": "b" * 64})
    old["baseline"].update({"normalized_sha256": "b" * 64, "inventory_blob": "c" * 40})
    return old


def _seeded_ledger(tmp_path, monkeypatch, ignore_dev=True):
    """先讓閘門寫下一筆真實紀錄 ⇒ (root, claude, 該筆紀錄)。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    first = _gate_check(tmp_path, monkeypatch, root, claude)
    assert first["hard_block"] is None, first["hard_block"]
    rec = json.loads(_ledger_lines(root)[0])
    assert set(rec) == set(LEDGER_FIELDS) and set(rec["baseline"]) == set(LEDGER_BASELINE_FIELDS), rec
    if not ignore_dev:
        (root / ".gitignore").write_bytes(b"\n")
    return root, claude, rec


def _assert_corrupt(tmp_path, monkeypatch, root, claude, content):
    _write(_ledger(root), content)
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is not None, "NOT_BLOCKED"
    _assert_gate_blocked_with(res, CODE_LEDGER_CORRUPT)
    assert _ledger(root).read_bytes() == content


_CORRUPT_LEDGERS = {
    "first-line-broken": lambda good, old: b"{broken\n" + good + b"\n",
    "middle-line-broken-last-matches": lambda good, old: old + b"\n{broken\n" + good + b"\n",
    "last-line-empty-object": lambda good, old: good + b"\n{}\n",
    "last-line-not-object": lambda good, old: good + b"\n[]\n",
    "no-final-newline": lambda good, old: old + b"\n" + good,
    "blank-line-in-the-middle": lambda good, old: old + b"\n\n" + good + b"\n",
    "blank-crlf-line-in-the-middle": lambda good, old: old + b"\r\n\r\n" + good + b"\r\n",
    "only-a-newline": lambda good, old: b"\n",
    "duplicate-key": lambda good, old: good.replace(b'"rule": "R10"', b'"rule": "R10", "rule": "R10"') + b"\n",
    "duplicate-key-in-baseline": lambda good, old: good.replace(b'"baseline": {', b'"baseline": {"contract": "x", ')
    + b"\n",
    "not-utf8": lambda good, old: old + b"\n" + good.replace(b'"tier": "A-1"', b'"tier": "A-1", "extra": "\xff"') + b"\n",
    "non-standard-number": lambda good, old: good.replace(b'"tier": "A-1"', b'"tier": "A-1", "extra": NaN') + b"\n",
}


@pytest.mark.parametrize("case", sorted(_CORRUPT_LEDGERS))
def test_corrupt_ledger_anywhere_blocks_and_leaves_bytes(tmp_path, monkeypatch, case):
    """F-03:帳本任何一行損壞(含最後一筆恰好符合去重條件)⇒ 硬擋,帳本位元組不變。"""
    root, claude, rec = _seeded_ledger(tmp_path, monkeypatch)
    content = _CORRUPT_LEDGERS[case](_line(rec), _line(_history(rec)))
    assert content != _line(rec) + b"\n"
    _assert_corrupt(tmp_path, monkeypatch, root, claude, content)


_ALL_LEDGER_FIELDS = [(f,) for f in LEDGER_FIELDS] + [("baseline", f) for f in LEDGER_BASELINE_FIELDS]


@pytest.mark.parametrize("field", _ALL_LEDGER_FIELDS, ids=[".".join(f) for f in _ALL_LEDGER_FIELDS])
@pytest.mark.parametrize("how", ["missing", "null", "wrong-type"])
def test_ledger_field_missing_null_or_wrong_type_blocks(tmp_path, monkeypatch, field, how):
    """F-03:每個必要欄位缺少、為 null、型別錯誤 ⇒ 硬擋。壞的是前一筆歷史紀錄,最後一筆有效且符合去重條件。"""
    root, claude, rec = _seeded_ledger(tmp_path, monkeypatch)
    bad = _history(rec)
    node = bad if len(field) == 1 else bad[field[0]]
    if how == "missing":
        del node[field[-1]]
    elif how == "null":
        node[field[-1]] = None
    else:
        node[field[-1]] = True          # 布林不是字串、不是物件,也不得冒充整數
    _assert_corrupt(tmp_path, monkeypatch, root, claude, _line(bad) + b"\n" + _line(rec) + b"\n")


@pytest.mark.parametrize("field, value", [("kind", "other"), ("rule", "R7"), ("tier", "B1"),
                                          ("path", "skills/<bucket>/other.json"), ("sha256", "A" * 64),
                                          ("sha256", "a" * 63), ("normalized_sha256", "xyz")])
def test_ledger_fixed_identity_or_fingerprint_shape_wrong_blocks(tmp_path, monkeypatch, field, value):
    """F-03:固定識別值不符、指紋不是 64 碼小寫十六進位 ⇒ 硬擋。"""
    root, claude, rec = _seeded_ledger(tmp_path, monkeypatch)
    _assert_corrupt(tmp_path, monkeypatch, root, claude,
                    _line(dict(_history(rec), **{field: value})) + b"\n" + _line(rec) + b"\n")


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("last", ["matches", "history"])
def test_valid_multi_line_ledger_dedups_or_appends(tmp_path, monkeypatch, newline, last):
    """F-03 正控:多筆有效帳本(LF / CRLF;歷史基準與現行不同;有未知的額外欄位)⇒ 照常去重或追加一筆。"""
    root, claude, rec = _seeded_ledger(tmp_path, monkeypatch)
    old = dict(_history(rec), future_field={"any": 1})
    rows = [old, rec, old] + ([rec] if last == "matches" else [])
    content = b"".join(_line(r) + newline for r in rows)
    _write(_ledger(root), content)
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is None and res["violations"] == [], res["hard_block"]
    now = _ledger(root).read_bytes()
    assert now.startswith(content)
    assert len(_ledger_lines(root)) == len(rows) + (0 if last == "matches" else 1)


def test_empty_ledger_file_accepts_the_first_record(tmp_path, monkeypatch):
    """F-03 正控:空檔 ⇒ 正常追加第一筆。"""
    root, claude, _rec = _seeded_ledger(tmp_path, monkeypatch)
    _write(_ledger(root), b"")
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    assert res["hard_block"] is None, res["hard_block"]
    assert len(_ledger_lines(root)) == 1


def test_corrupt_and_unprotected_ledger_reports_protection_first(tmp_path, monkeypatch):
    """F-03:格式損壞且未受忽略 ⇒ 仍優先回報保護失敗,帳本位元組不變。"""
    root, claude, _rec = _seeded_ledger(tmp_path, monkeypatch, ignore_dev=False)
    _write(_ledger(root), b"{broken\n")
    res = _gate_check(tmp_path, monkeypatch, root, claude)
    _assert_gate_blocked_with(res, CODE_LEDGER_NOT_IGNORED)
    assert CODE_LEDGER_CORRUPT not in res["hard_block"], res["hard_block"]
    assert _ledger(root).read_bytes() == b"{broken\n"


# ── 相容性(裁決 2026-12-21 第二項)──────────────────────────────────────────────


def _v1_doc():
    doc = _v2_doc()
    doc["version"] = 1
    return doc


def test_compat_status_v1_writes_no_ledgers(tmp_path, monkeypatch):
    """status 在 version 1 名冊下執行判定(manifest 只改時間 ⇒ 判定擋):不寫漂移帳、不寫攔截帳本。"""
    root, claude = _setup(tmp_path, _v1_doc(), manifest=_time_only(), copy_hooks=True)
    mod, lines = _status_lines(tmp_path, monkeypatch, root, claude)
    text = json.dumps(lines, ensure_ascii=False, default=str)
    assert u"判定器不在" not in text and getattr(mod, "UNRECORDED", u"\0") not in text, text
    assert not _ledger(root).exists()
    intercepts = list((root / ".dev").glob("intercepts-*.jsonl")) if (root / ".dev").is_dir() else []
    assert intercepts == [], intercepts


# inventory_evidence 的 version 6 相容性 2 筆在 tests/test_inventory_evidence.py(受測工具不出貨,測試跟著它走)。


# ── 回歸守衛(預期現在綠、之後也綠)──────────────────────────────────────────────


def test_T_aj_v2_time_only_change_still_blocks(tmp_path):
    """T-aj:version 2 名冊下,manifest 只有時間欄位改變 ⇒ 擋(整檔指紋,內容不符 1)。"""
    root, claude = _setup(tmp_path, _v2_doc(), manifest=_time_only())
    v = _report(tmp_path, root, claude)["synced"]
    assert (v["verified"], v["missing"], v["extra"], v["mismatch"]) == (False, 0, 0, 1), v


def test_guard_status_path_keeps_drift_ledger_untouched(tmp_path, monkeypatch):
    """回歸守衛:經 status 使用的呼叫路徑判定(可放行的純時間戳變動)後,漂移帳不存在、未增加任何一行。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only(), copy_hooks=True)
    mod, lines = _status_lines(tmp_path, monkeypatch, root, claude)
    text = json.dumps(lines, ensure_ascii=False, default=str)
    assert u"判定器不在" not in text, text           # 真的跑到判定器,不是空轉
    assert getattr(mod, "UNRECORDED", u"\0") not in text, text
    assert not _ledger(root).exists()
    assert _ledger_lines(root) == []


def test_guard_extension_report_keeps_drift_ledger_untouched(tmp_path):
    """回歸守衛:共用判定器 `extension_report` 判定(可放行的純時間戳變動)後,漂移帳不存在、未增加任何一行。"""
    root, claude = _setup(tmp_path, _v6_doc(), manifest=_time_only())
    _report(tmp_path, root, claude)
    assert not _ledger(root).exists()
    assert _ledger_lines(root) == []


@pytest.mark.parametrize("version", [3, 4, 5, 7])
def test_S4_other_versions_block(tmp_path, version):
    """S4:名冊 version 3、4、5、7 ⇒ 擋(名冊判 malformed,synced 未納管)。"""
    root, claude = _setup(tmp_path, _v6_doc(version=version), manifest=_time_only())
    rep = _report(tmp_path, root, claude)
    assert rep["inventory"]["state"] == "malformed", rep["inventory"]["state"]
    assert rep["synced"]["verified"] is False, rep["synced"]
    assert rep["state"] != redlight.EXT_DECLARED_OK
