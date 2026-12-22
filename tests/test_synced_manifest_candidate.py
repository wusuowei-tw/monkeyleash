# -*- coding: utf-8 -*-
"""票 175 第一刀(丙):manifest 候選指紋工具(規格 A1～A7)。

被測:`.claude/portable/synced_manifest_candidate.py` 的 `run(repo_root, claude_root, now=None)`
⇒ `(退出碼, 輸出文字)`。**只用假資料**:假 repo 根、假設定根目錄、假同步根目錄都在 pytest 暫存資料夾內;
每個測試先斷言解析出的根目錄在暫存資料夾之下。工具不得對真實同步資料夾執行。

本檔寫死、之後不得任意更改的約定:
- 成功:退出碼 0;輸出為一份 JSON 物件文字,與候選檔
  `<repo>/.dev/inventory-evidence/manifest-candidate-<UTC 時間戳>.json` 的內容逐位元組相同。
  鍵:tool、definition_version、path、sha256、normalized_sha256、registered_relation、skill_count、
  skills([{name, source}])、source_distribution([{source, count}])、structure。
- 停止:退出碼 2;輸出只有 `STOP <代碼>`(可接 ` count=<n>`),不產生候選檔。
- 結構摘要的未知鍵只輸出數量與固定代碼 `UNKNOWN_KEYS`,不輸出鍵名。
- 單次讀取:候選工具不適用設計 (i) 的雙讀取例外。
"""

import hashlib
import importlib.util
import io
import json
import os
import pathlib
import stat
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / ".claude" / "portable" / "synced_manifest_candidate.py"
BUCKET = "zz175c-bucket"
T0 = "2026-12-01T00:00:00Z"
# 頂層 lastUpdated 是 13 位整數(規格修訂 2026-12-22);任意值,不是由時間換算來的。
TOP0, TOP1 = 1700000000001, 1700000000022
DESC = "k175c-description-sentinel"
MANIFEST_REL = "skills/<bucket>/manifest.json"


def _tool():
    assert TOOL.is_file(), u"工具不存在:.claude/portable/synced_manifest_candidate.py"
    spec = importlib.util.spec_from_file_location("smc_t175_%d" % len(_LOADS), str(TOOL))
    _LOADS.append(1)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_LOADS = []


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


def _skill(i, **over):
    s = {"name": "synth-%d" % i, "skillId": "skill_%d" % i, "description": DESC, "source": "origin-%d" % (i % 2),
         "updatedAt": T0}
    s.update(over)
    return s


def _doc(n=3, **top):
    d = {"lastUpdated": TOP0, "skills": [_skill(i) for i in range(n)]}
    d.update(top)
    return d


def _doc_updated_at(value):
    """第 0 筆技能的 updatedAt 換成 `value`,其餘合格(頂層是合格的 13 位整數)。"""
    d = _doc()
    d["skills"][0]["updatedAt"] = value
    return d


def _bytes(doc):
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")


def _git(root, *args):
    subprocess.run(["git"] + list(args), cwd=str(root), capture_output=True, check=True)


def _setup(tmp_path, manifest=None, registered=None):
    repo = tmp_path / "repo"
    (repo / ".agents").mkdir(parents=True)
    (repo / ".gitignore").write_text("/.dev/*\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "baseline")
    data = _bytes(_doc()) if manifest is None else manifest
    entries = [{"path": "skills/.bucket-<bucket>", "sha256": "0" * 64, "note": "t"}]
    if registered is not None:
        entries.append({"path": MANIFEST_REL, "sha256": registered, "note": "t"})
    inv = {"schema": "monkeyleash.extension-inventory", "version": 1, "entries": entries}
    (repo / ".agents" / "extension-inventory.json").write_text(json.dumps(inv), encoding="utf-8")
    claude = tmp_path / "claude"
    synced = claude / "skills" / "synced"
    (synced / BUCKET).mkdir(parents=True)
    (synced / (".bucket-" + BUCKET)).write_bytes(b"m\n")
    (synced / BUCKET / "manifest.json").write_bytes(data)
    _assert_isolated(tmp_path, repo, claude)
    return repo, claude


def _manifest_path(claude):
    return claude / "skills" / "synced" / BUCKET / "manifest.json"


def _candidates(repo):
    d = repo / ".dev" / "inventory-evidence"
    return sorted(d.glob("manifest-candidate-*.json")) if d.is_dir() else []


def _run(mod, repo, claude):
    return mod.run(str(repo), str(claude))


def _assert_stop(res, code, repo):
    rc, out = res
    assert rc == 2, (rc, out)
    assert out.startswith("STOP %s" % code), out
    assert _candidates(repo) == [], u"停止時不得產生候選檔"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# ── 正常 ─────────────────────────────────────────────────────────────────────


def test_normal_output_and_candidate_match(tmp_path, _isolated_home):
    """正常檔案 ⇒ 輸出齊全;候選檔內容與畫面一致;執行後名冊檔位元組不變;不含 description 與假家目錄路徑。"""
    data = _bytes(_doc())
    repo, claude = _setup(tmp_path, data)
    inv_before = (repo / ".agents" / "extension-inventory.json").read_bytes()
    mod = _tool()
    rc, out = _run(mod, repo, claude)
    assert rc == 0, out
    doc = json.loads(out)
    for k in ("tool", "definition_version", "path", "sha256", "normalized_sha256", "registered_relation",
              "skill_count", "skills", "source_distribution", "structure"):
        assert k in doc, (k, doc)
    assert doc["definition_version"] == 1 and doc["path"] == MANIFEST_REL, doc
    assert doc["sha256"] == _sha(data), doc
    assert doc["skill_count"] == 3, doc
    assert doc["skills"] == [{"name": "synth-%d" % i, "source": "origin-%d" % (i % 2)} for i in range(3)], doc
    assert doc["source_distribution"] == [{"source": "origin-0", "count": 2}, {"source": "origin-1", "count": 1}]
    assert doc["registered_relation"] == "NOT_REGISTERED", doc
    cands = _candidates(repo)
    assert len(cands) == 1, cands
    assert cands[0].read_bytes() == out.encode("utf-8")
    assert (repo / ".agents" / "extension-inventory.json").read_bytes() == inv_before
    assert DESC not in out and T0 not in out
    for p in (tmp_path, _isolated_home, claude, repo):
        for s in (str(p), pathlib.Path(str(p)).as_posix(), json.dumps(str(p))[1:-1]):
            assert s not in out, s


@pytest.mark.parametrize("which, want", [("match", "MATCH_REGISTERED"), ("different", "DIFFERENT")])
def test_registered_relation(tmp_path, which, want):
    """整檔指紋與名冊現行登記值的關係:MATCH_REGISTERED / DIFFERENT。"""
    data = _bytes(_doc())
    repo, claude = _setup(tmp_path, data, registered=_sha(data) if which == "match" else "1" * 64)
    rc, out = _run(_tool(), repo, claude)
    assert rc == 0, out
    assert json.loads(out)["registered_relation"] == want


def test_normalized_fingerprint_ignores_time_values(tmp_path):
    """正規化指紋:只改時間欄位 ⇒ 正規化指紋相同、整檔指紋不同(與 A2 同一函式)。"""
    a = _bytes(_doc())
    b = a.replace(T0.encode("ascii"), b"2026-12-31T23:59:59.5+08:00")
    assert b != a and b.count(b"%d" % TOP0) == 1
    b = b.replace(b"%d" % TOP0, b"%d" % TOP1)
    mod = _tool()
    r1 = _run(mod, *_setup(tmp_path / "a", a))
    r2 = _run(mod, *_setup(tmp_path / "b", b))
    assert r1[0] == 0 and r2[0] == 0, (r1, r2)
    d1, d2 = json.loads(r1[1]), json.loads(r2[1])
    assert d1["normalized_sha256"] == d2["normalized_sha256"] and d1["sha256"] != d2["sha256"]


# ── 路徑層級 ─────────────────────────────────────────────────────────────────


class _St(object):
    def __init__(self, base, **over):
        for k in ("st_mode", "st_size", "st_mtime_ns", "st_dev", "st_ino"):
            setattr(self, k, getattr(base, k))
        self.st_file_attributes = getattr(base, "st_file_attributes", 0)
        for k, v in over.items():
            setattr(self, k, v)


def _fake_lstat(mod, monkeypatch, target, kind, after=0):
    real = os.lstat
    seen = [0]
    want = os.path.normcase(os.path.abspath(str(target)))

    def fake(path):
        st = real(path)
        if os.path.normcase(os.path.abspath(str(path))) == want:
            seen[0] += 1
            if seen[0] > after:
                if kind == "link":
                    return _St(st, st_mode=stat.S_IFLNK | 0o777)
                return _St(st, st_file_attributes=0x400)
        return st
    monkeypatch.setattr(mod, "_lstat", fake)


@pytest.mark.parametrize("layer", ["synced-root", "bucket", "file"])
@pytest.mark.parametrize("kind", ["link", "reparse"])
def test_link_or_junction_on_any_layer_stops(tmp_path, monkeypatch, layer, kind):
    """同步根目錄到該檔的任一層為連結或連接點(重新導向點)⇒ 停止,不讀、無候選檔。"""
    repo, claude = _setup(tmp_path)
    synced = claude / "skills" / "synced"
    target = {"synced-root": synced, "bucket": synced / BUCKET, "file": _manifest_path(claude)}[layer]
    mod = _tool()
    _fake_lstat(mod, monkeypatch, target, kind)
    _assert_stop(_run(mod, repo, claude), "path_redirect", repo)


def test_inventory_path_layer_link_stops(tmp_path, monkeypatch):
    """名冊路徑某一層為連結 ⇒ 停止,類別代碼「名冊路徑異常」。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()
    _fake_lstat(mod, monkeypatch, repo / ".agents", "link")
    _assert_stop(_run(mod, repo, claude), "inventory_path_abnormal", repo)


# ── 讀取 ─────────────────────────────────────────────────────────────────────


def test_over_size_cap_stops(tmp_path):
    """超過 1 MiB ⇒ 停止(size_cap),無候選檔。"""
    data = _bytes(_doc()) + b" " * (1024 * 1024)
    repo, claude = _setup(tmp_path, data)
    _assert_stop(_run(_tool(), repo, claude), "size_cap", repo)


def test_content_changed_during_read_stops(tmp_path, monkeypatch):
    """讀取期間內容與大小改變 ⇒ 停止(read_changed)。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()

    def grow():
        with io.open(str(_manifest_path(claude)), "ab") as fh:
            fh.write(b"\n\n\n")
    monkeypatch.setattr(mod, "_after_read_hook", grow)
    _assert_stop(_run(mod, repo, claude), "read_changed", repo)


def test_target_replaced_by_link_after_read_stops(tmp_path, monkeypatch):
    """讀取後目標被換成連結 ⇒ 停止(read_changed)。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()
    calls = []
    monkeypatch.setattr(mod, "_after_read_hook", lambda: calls.append(1))
    real = os.lstat
    want = os.path.normcase(os.path.abspath(str(_manifest_path(claude))))

    def fake(path):
        st = real(path)
        if calls and os.path.normcase(os.path.abspath(str(path))) == want:
            return _St(st, st_mode=stat.S_IFLNK | 0o777)
        return st
    monkeypatch.setattr(mod, "_lstat", fake)
    _assert_stop(_run(mod, repo, claude), "read_changed", repo)


def test_manifest_read_exactly_once(tmp_path, monkeypatch):
    """單次讀取:manifest 只被開啟一次(不適用設計 (i) 的雙讀取例外)。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()
    want = os.path.normcase(os.path.abspath(str(_manifest_path(claude))))
    opened = []
    real_open = io.open

    def counting(path, *a, **k):
        if os.path.normcase(os.path.abspath(str(path))) == want:
            opened.append(1)
        return real_open(path, *a, **k)
    monkeypatch.setattr(mod, "_open", counting)
    rc, out = _run(mod, repo, claude)
    assert rc == 0, out
    assert len(opened) == 1, opened


# ── 正規化失敗 ───────────────────────────────────────────────────────────────


def _raw(text):
    return text.encode("utf-8")


# 第三欄是**完整的允許輸出**(寫死)。欄位名稱只有完全等於 lastUpdated / skills / updatedAt / name / source
# 時才附上;陣列索引、動態路徑、其他位置一律省略(審查 F-01)。
_NORM_FAIL = [
    ("not-utf8", b'{"lastUpdated": "\xff"}', "STOP normalization_failed:contract_encoding\n"),
    ("duplicate-key", _raw('{"lastUpdated": %d, "lastUpdated": %d, "skills": []}' % (TOP0, TOP0)),
     "STOP normalization_failed:contract_duplicate_key\n"),
    ("time-missing", _bytes({"skills": []}), "STOP normalization_failed:contract_keys/lastUpdated\n"),
    ("skills-object", _bytes({"lastUpdated": TOP0, "skills": {}}), "STOP normalization_failed:contract_type/skills\n"),
    ("element-not-object", _bytes({"lastUpdated": TOP0, "skills": [1]}), "STOP normalization_failed:contract_type\n"),
    # 時間字串格式現在只屬於 skills[N].updatedAt;那個位置帶陣列索引,依 F-01 省略欄位。
    ("month-13", _bytes(_doc_updated_at("2026-13-01T00:00:00Z")), "STOP normalization_failed:contract_format\n"),
    ("no-tz", _bytes(_doc_updated_at("2026-12-01T00:00:00")), "STOP normalization_failed:contract_format\n"),
    ("date-only", _bytes(_doc_updated_at("2026-12-01")), "STOP normalization_failed:contract_format\n"),
    ("fraction-10", _bytes(_doc_updated_at("2026-12-01T00:00:00.1234567890Z")),
     "STOP normalization_failed:contract_format\n"),
    ("name-missing", _bytes({"lastUpdated": TOP0, "skills": [{"source": "s", "updatedAt": T0}]}),
     "STOP normalization_failed:contract_keys\n"),
    ("source-not-string", _bytes({"lastUpdated": TOP0, "skills": [{"name": "a", "source": 1, "updatedAt": T0}]}),
     "STOP normalization_failed:contract_type\n"),
]


@pytest.mark.parametrize("case, data, stdout", _NORM_FAIL, ids=[c[0] for c in _NORM_FAIL])
def test_normalization_failure_stops_with_code(tmp_path, case, data, stdout):
    """非 UTF-8、重複鍵、缺時間欄位、skills 型別、時間格式、name/source ⇒ 對應類別,完整輸出符合,無候選檔。"""
    repo, claude = _setup(tmp_path, data)
    rc, out = _run(_tool(), repo, claude)
    _assert_stop((rc, out), "normalization_failed:contract_", repo)
    assert out == stdout


def _main(mod, monkeypatch, capsys, repo, claude):
    """跑工具的命令列入口(只換掉 repo 根與設定根目錄)⇒ (退出碼, stdout, stderr)。"""
    monkeypatch.setattr(mod, "SRC_ROOT", str(repo))
    monkeypatch.setattr(mod, "default_claude_root", lambda: str(claude))
    capsys.readouterr()
    rc = mod.main([])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


@pytest.mark.parametrize("case", ["plain", "newline", "home-path"])
def test_duplicate_key_under_unknown_key_does_not_leak_the_name(tmp_path, monkeypatch, capsys, _isolated_home, case):
    """F-01:重複鍵位於未知鍵之下 ⇒ 輸出只有固定類別代碼,不含鍵名(含換行、含假家目錄路徑的鍵名)。"""
    name = {"plain": "zzUnknown175", "newline": "zzFirst175\nzzSecond175",
            "home-path": str(_isolated_home) + "zzHome175"}[case]
    data = _raw('{"lastUpdated": %d, "skills": [], %s: {"dup": 1, "dup": 2}}' % (TOP0, json.dumps(name)))
    repo, claude = _setup(tmp_path, data)
    rc, out, err = _main(_tool(), monkeypatch, capsys, repo, claude)
    assert rc == 2, (rc, out)
    assert out == "STOP normalization_failed:contract_duplicate_key\n"
    assert err == ""
    assert _candidates(repo) == []


# ── F-02:列舉之前先確認同步根目錄 ───────────────────────────────────────────────
#
# 以下「模擬」測試用替身狀態(連結 / 重新導向屬性),不是實際的 Windows 連接點;
# 實際連接點另有一筆 `test_real_windows_junction_...`。


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _trace(mod, monkeypatch, root, bad=None, after_read=False):
    """記錄順序:`("check", 是否同步根目錄)` 與 `("list", 路徑)`。`bad` 是要模擬成重新導向點的路徑;
    `after_read=True` ⇒ 讀取完成之後才變成重新導向點。回 `(events, 讀取完成時的事件數)`。"""
    events, mark = [], []
    real_lstat, real_listdir, real_scandir, real_walk = os.lstat, os.listdir, os.scandir, os.walk

    def lstat(path):
        st = real_lstat(path)
        if _norm(path) == _norm(root):
            events.append(("check", _norm(path)))
        if bad is not None and _norm(path) == _norm(bad) and (mark or not after_read):
            return _St(st, st_file_attributes=0x400)
        return st

    def recording(real):
        def fn(path=".", *a, **k):
            events.append(("list", _norm(path)))
            return real(path, *a, **k)
        return fn
    monkeypatch.setattr(mod, "_lstat", lstat)
    monkeypatch.setattr(mod, "_after_read_hook", lambda: mark.append(len(events)))
    monkeypatch.setattr(os, "listdir", recording(real_listdir))
    monkeypatch.setattr(os, "scandir", recording(real_scandir))
    monkeypatch.setattr(os, "walk", recording(real_walk))
    return events, mark


def _assert_each_listing_checked_first(events):
    checked = False
    for kind, _path in events:
        if kind == "check":
            checked = True
        else:
            assert checked, events          # 這一次列舉之前沒有做過同步根目錄的確認
            checked = False                 # 下一次列舉要重新確認


def test_simulated_root_redirect_before_read_never_lists(tmp_path, monkeypatch):
    """模擬:同步根目錄在讀取前就是重新導向點 ⇒ 停止,從頭到尾沒有列舉過它,無候選檔。"""
    repo, claude = _setup(tmp_path)
    root = claude / "skills" / "synced"
    mod = _tool()
    with monkeypatch.context() as m:
        events, _mark = _trace(mod, m, root, bad=root)
        res = _run(mod, repo, claude)
    _assert_stop(res, "path_redirect", repo)
    assert [e for e in events if e[0] == "list"] == [], events


def test_simulated_root_redirect_after_read_never_lists_again(tmp_path, monkeypatch):
    """模擬:讀取後同步根目錄被換成重新導向點 ⇒ 停止,替換之後沒有再列舉,無候選檔。"""
    repo, claude = _setup(tmp_path)
    root = claude / "skills" / "synced"
    mod = _tool()
    with monkeypatch.context() as m:
        events, mark = _trace(mod, m, root, bad=root, after_read=True)
        res = _run(mod, repo, claude)
    assert len(mark) == 1
    _assert_stop(res, "read_changed", repo)
    assert [e for e in events[mark[0]:] if e[0] == "list"] == [], events
    _assert_each_listing_checked_first(events)


def test_simulated_bucket_redirect_after_read_stops(tmp_path, monkeypatch):
    """模擬:讀取後 bucket 層被換成重新導向點 ⇒ 停止,無候選檔。"""
    repo, claude = _setup(tmp_path)
    root = claude / "skills" / "synced"
    mod = _tool()
    with monkeypatch.context() as m:
        _events, mark = _trace(mod, m, root, bad=root / BUCKET, after_read=True)
        res = _run(mod, repo, claude)
    assert len(mark) == 1
    _assert_stop(res, "read_changed", repo)


def test_normal_run_lists_only_the_synced_root_and_checks_first(tmp_path, monkeypatch):
    """正常:列舉只發生在同步根目錄第一層,每次列舉前都先確認;輸出不含列舉到的名稱;manifest 只開一次。"""
    repo, claude = _setup(tmp_path)
    root = claude / "skills" / "synced"
    (root / BUCKET / "zz175c-inner").mkdir()
    mod = _tool()
    opened, real_open = [], io.open

    def counting(path, *a, **k):
        opened.append(_norm(path))
        return real_open(path, *a, **k)
    with monkeypatch.context() as m:
        events, _mark = _trace(mod, m, root)
        m.setattr(mod, "_open", counting)
        rc, out = _run(mod, repo, claude)
    assert rc == 0, out
    listed = [p for kind, p in events if kind == "list"]
    assert listed and set(listed) == {_norm(root)}, events
    _assert_each_listing_checked_first(events)
    for name in (BUCKET, ".bucket-", "zz175c-inner"):
        assert name not in out, out
    assert opened.count(_norm(_manifest_path(claude))) == 1


@pytest.mark.skipif(os.name != "nt", reason="實際連接點只存在於 Windows;其他平台由上面的模擬測試涵蓋")
def test_real_windows_junction_as_synced_root_stops_without_listing(tmp_path, monkeypatch):
    """實際 Windows 連接點(隔離假資料):同步根目錄是連接點 ⇒ 停止,沒有列舉過它,無候選檔。"""
    import _winapi
    repo, claude = _setup(tmp_path)
    root = claude / "skills" / "synced"
    moved = tmp_path / "junction-target"
    os.rename(str(root), str(moved))
    _winapi.CreateJunction(str(moved), str(root))
    assert os.lstat(str(root)).st_file_attributes & 0x400
    mod = _tool()
    with monkeypatch.context() as m:
        events, _mark = _trace(mod, m, root)
        res = _run(mod, repo, claude)
    _assert_stop(res, "path_redirect", repo)
    assert [e for e in events if e[0] == "list"] == [], events


@pytest.mark.parametrize("a, b", [("0.30000000000000001", "0.3"), ("9007199254740993", "9007199254740992"),
                                  ("1", "1.0")], ids=["float-beyond-double", "int-beyond-double", "1-to-1.0"])
def test_numeric_literal_changes_fingerprint(tmp_path, a, b):
    """數值:僅某非時間數值字面不同(含超出雙精度可分辨範圍、1 → 1.0)⇒ 正規化指紋不同。"""
    def make(lit):
        text = _bytes(_doc(extra="__N__")).decode("utf-8").replace('"__N__"', lit)
        return text.encode("utf-8")
    mod = _tool()
    r1 = _run(mod, *_setup(tmp_path / "a", make(a)))
    r2 = _run(mod, *_setup(tmp_path / "b", make(b)))
    assert r1[0] == 0 and r2[0] == 0, (r1, r2)
    assert json.loads(r1[1])["normalized_sha256"] != json.loads(r2[1])["normalized_sha256"]


# ── name / source 呈現條件 ───────────────────────────────────────────────────

_BAD_VALUES = [
    ("81-chars", {"name": "n" * 81}),
    ("control-char", {"source": "ab\x07cd"}),
    ("newline", {"name": "ab\ncd"}),
    ("leading-space", {"source": " abc"}),
    ("trailing-space", {"name": "abc "}),
    ("non-nfc", {"name": "Cafe\u0301"}),
]


@pytest.mark.parametrize("case, over", _BAD_VALUES, ids=[c[0] for c in _BAD_VALUES])
def test_unpresentable_value_stops_without_echo(tmp_path, case, over):
    """name/source 不符呈現條件 ⇒ 停止、無候選檔、輸出不含該值,只有代碼與不符筆數。"""
    doc = _doc()
    doc["skills"][1].update(over)
    repo, claude = _setup(tmp_path, _bytes(doc))
    rc, out = _run(_tool(), repo, claude)
    _assert_stop((rc, out), "value_unpresentable", repo)
    assert "count=1" in out, out
    for v in over.values():
        assert v not in out and v.strip() not in out, out


def test_two_sources_differ_only_after_81st_char_stops(tmp_path):
    """兩筆 source 只在第 81 字元之後不同 ⇒ 停止(不截斷、不以局部顯示完成核准)。"""
    doc = _doc()
    doc["skills"][0]["source"] = "s" * 80 + "A"
    doc["skills"][1]["source"] = "s" * 80 + "B"
    repo, claude = _setup(tmp_path, _bytes(doc))
    rc, out = _run(_tool(), repo, claude)
    _assert_stop((rc, out), "value_unpresentable", repo)
    assert "s" * 20 not in out, out


# ── 結構摘要 ─────────────────────────────────────────────────────────────────


def test_unknown_keys_only_counted(tmp_path):
    """未知的頂層鍵與技能層鍵 ⇒ 輸出只有數量與固定代碼,不含鍵名字串。"""
    doc = _doc(zzTopSecretKey175=1)
    doc["skills"][0]["zzSkillSecretKey175"] = "x"
    doc["skills"][1]["zzSkillSecretKey175"] = "y"
    repo, claude = _setup(tmp_path, _bytes(doc))
    rc, out = _run(_tool(), repo, claude)
    assert rc == 0, out
    assert "zzTopSecretKey175" not in out and "zzSkillSecretKey175" not in out, out
    s = json.loads(out)["structure"]
    assert s["unknown_top_keys"] == 1 and s["unknown_skill_keys"] == 2 and s["anomaly"] == "UNKNOWN_KEYS", s
    assert s["top"] == {"lastUpdated": True, "skills": True}, s
    assert s["skill_fields"]["skillId"] == {"present": 3, "absent": 0}, s


def test_real_shaped_manifest_produces_a_candidate(tmp_path, monkeypatch, capsys):
    """依真實結構形狀的假資料(15 個技能、頂層 13 位整數、未知技能鍵合計 3 次)⇒ 候選成功。
    筆數只是當次觀測的形狀,不是限制。未知鍵的值參與正規化指紋(與沒有未知鍵的同一份不同)。"""
    doc = _doc(n=15)
    for i in (2, 7, 11):
        doc["skills"][i]["zzUnknownShape175"] = "zzUnknownValue175"
    data = _bytes(doc)
    repo, claude = _setup(tmp_path, data)
    inventory = (repo / ".agents" / "extension-inventory.json").read_bytes()
    rc, out, err = _main(_tool(), monkeypatch, capsys, repo, claude)
    assert rc == 0 and err == "", (out, err)
    got = json.loads(out)
    assert got["skill_count"] == 15 and len(got["skills"]) == 15, got
    assert got["structure"]["unknown_skill_keys"] == 3 and got["structure"]["unknown_top_keys"] == 0, got
    assert got["definition_version"] == 1 and got["sha256"] == _sha(data), got
    masked = json.loads(json.dumps(doc))
    masked["lastUpdated"] = "<normalized-time>"
    for skill in masked["skills"]:
        skill["updatedAt"] = "<normalized-time>"

    def independent(value):          # 不含數值(頂層已換成固定字串):排序後的 json.dumps 與規格 A2 相同
        return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    assert got["normalized_sha256"] == independent(masked), got
    for skill in masked["skills"]:
        skill.pop("zzUnknownShape175", None)
    assert got["normalized_sha256"] != independent(masked)
    cands = _candidates(repo)
    assert len(cands) == 1 and cands[0].read_bytes() == out.encode("utf-8")
    assert (repo / ".agents" / "extension-inventory.json").read_bytes() == inventory
    for hidden in ("zzUnknownShape175", "zzUnknownValue175", str(TOP0), T0):
        assert hidden not in out, hidden


# ── 候選檔 ───────────────────────────────────────────────────────────────────


def test_candidate_same_name_exists_stops(tmp_path, monkeypatch):
    """候選檔同名已存在 ⇒ 停止,既有檔位元組不變。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()
    monkeypatch.setattr(mod, "_timestamp", lambda now=None: "20261221T000000Z")
    d = repo / ".dev" / "inventory-evidence"
    d.mkdir(parents=True)
    existing = d / "manifest-candidate-20261221T000000Z.json"
    existing.write_bytes(b"keep\n")
    rc, out = _run(mod, repo, claude)
    assert rc == 2 and out.startswith("STOP candidate_exists"), out
    assert existing.read_bytes() == b"keep\n"


def test_candidate_path_not_ignored_stops(tmp_path):
    """候選檔路徑未被忽略 ⇒ 停止(不得寫進可能進版控的位置)。"""
    repo, claude = _setup(tmp_path)
    (repo / ".gitignore").write_text("", encoding="utf-8")
    _assert_stop(_run(_tool(), repo, claude), "candidate_not_ignored", repo)


# ── F-07:Git 查詢的非預期結果 ─────────────────────────────────────────────────

GIT_STDERR = b"fatal: zz175c-git-raw-error"


def _fake_git(mod, monkeypatch, command, outcome):
    """只攔工具對 `command` 的那一次 git 呼叫,其餘照跑真的 git。回傳記錄:`[(子命令, 參數, timeout)]`。"""
    calls, real = [], subprocess.run

    def run(args, *a, **k):
        args = list(args)
        name = next((c for c in ("ls-files", "check-ignore") if c in args), None)
        if name is not None:
            calls.append((name, args, k.get("timeout")))
        if name != command:
            return real(args, *a, **k)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd="git", timeout=1, stderr=GIT_STDERR)
        if outcome == "cannot-run":
            raise OSError("zz175c-git-raw-error")
        if outcome == "tracked":
            return subprocess.CompletedProcess(args, 0, stdout=b"tracked-entry\n", stderr=b"")
        return subprocess.CompletedProcess(args, outcome, stdout=b"", stderr=GIT_STDERR)
    monkeypatch.setattr(mod.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("command, outcome", [
    ("ls-files", 1), ("ls-files", 128), ("ls-files", "cannot-run"), ("ls-files", "timeout"),
    ("check-ignore", 2), ("check-ignore", 128), ("check-ignore", "cannot-run"), ("check-ignore", "timeout"),
])
def test_unexpected_git_result_stops_without_candidate(tmp_path, monkeypatch, capsys, command, outcome):
    """F-07(模擬):ls-files / check-ignore 非預期返回碼、無法執行、逾時 ⇒ 停止,不寫候選檔,不輸出 Git 原始錯誤。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()
    with monkeypatch.context() as m:
        calls = _fake_git(mod, m, command, outcome)
        rc, out, err = _main(mod, m, capsys, repo, claude)
    assert command in [c[0] for c in calls], calls
    assert rc == 2 and out.startswith("STOP ") and out.count("\n") == 1, out
    assert "zz175c-git-raw-error" not in out + err and err == "", (out, err)
    assert _candidates(repo) == []


def test_tracked_candidate_path_stops(tmp_path, monkeypatch):
    """F-07(模擬):ls-files 返回碼 0 且有輸出 ⇒ 視為已受追蹤,立即停止,不再查 check-ignore。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()
    with monkeypatch.context() as m:
        calls = _fake_git(mod, m, "ls-files", "tracked")
        res = _run(mod, repo, claude)
    _assert_stop(res, "candidate_tracked", repo)
    assert [c[0] for c in calls] == ["ls-files"], calls


def test_git_queries_are_bounded_and_exact(tmp_path, monkeypatch):
    """F-07:兩項查詢都帶有限 timeout,不帶 --no-index;順序為先 ls-files、再 check-ignore。"""
    repo, claude = _setup(tmp_path)
    mod = _tool()
    with monkeypatch.context() as m:
        calls = _fake_git(mod, m, None, None)
        rc, out = _run(mod, repo, claude)
    assert rc == 0, out
    assert [c[0] for c in calls] == ["ls-files", "check-ignore"], calls
    for _name, args, timeout in calls:
        assert "--no-index" not in args and "--no-optional-locks" in args, args
        assert timeout == 10, (args, timeout)


# ── Python 快取 ──────────────────────────────────────────────────────────────


def _tree(root):
    """`root` 底下每個資料夾與檔案的相對路徑。"""
    out = set()
    for dp, dns, fns in os.walk(str(root)):
        for name in dns + fns:
            out.add(os.path.relpath(os.path.join(dp, name), str(root)).replace("\\", "/"))
    return out


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("outcome", ["loaded", "failed"])
def test_loading_restores_the_bytecode_setting(tmp_path, monkeypatch, before, outcome):
    """修正後守衛:同一行程內載入 redlight,成功或失敗之後 sys.dont_write_bytecode 都與載入前相同。"""
    import sys
    mod = _tool()
    fake = tmp_path / "redlight_fake.py"
    fake.write_text("import sys\nDURING = sys.dont_write_bytecode\n"
                    + ("raise RuntimeError('zz175c')\n" if outcome == "failed" else ""), encoding="utf-8")
    monkeypatch.setattr(mod, "_REDLIGHT_PATH", str(fake))
    monkeypatch.setattr(sys, "dont_write_bytecode", before)
    if outcome == "failed":
        with pytest.raises(RuntimeError):
            mod._load_redlight()
    else:
        assert mod._load_redlight().DURING is True
    assert sys.dont_write_bytecode is before
    assert not (tmp_path / "__pycache__").exists()


def test_separate_process_leaves_no_bytecode(tmp_path, _isolated_home):
    """獨立行程、隔離 repo、隔離假家目錄:執行後除了候選檔與它的上層資料夾,沒有新增檔案或快取目錄。"""
    import shutil
    import sys
    data = _bytes(_doc())
    repo, claude = _setup(tmp_path, data)
    shutil.move(str(claude), str(_isolated_home / ".claude"))
    for rel in (".claude/portable/synced_manifest_candidate.py", ".claude/hooks/redlight.py"):
        dest = repo.joinpath(*rel.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(ROOT.joinpath(*rel.split("/"))), str(dest))
    env = dict(os.environ)                      # HOME / USERPROFILE 已由 fixture 指到 tmp
    for key in ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX"):
        env.pop(key, None)
    probe = tmp_path / "probe175.py"
    probe.write_text("import sys\nprint(sys.dont_write_bytecode, sys.pycache_prefix)\n", encoding="utf-8")
    seen = subprocess.run([sys.executable, str(probe)], env=env, cwd=str(tmp_path), capture_output=True, check=True)
    assert seen.stdout.split() == [b"False", b"None"], seen.stdout
    before = {"repo": _tree(repo), "home": _tree(_isolated_home)}
    assert not [p for p in before["repo"] | before["home"] if "__pycache__" in p or p.endswith(".pyc")]
    inventory = (repo / ".agents" / "extension-inventory.json").read_bytes()
    done = subprocess.run([sys.executable, str(repo / ".claude" / "portable" / "synced_manifest_candidate.py")],
                          env=env, cwd=str(repo), capture_output=True)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert json.loads(done.stdout.decode("utf-8"))["sha256"] == _sha(data)
    assert (repo / ".agents" / "extension-inventory.json").read_bytes() == inventory
    cands = _candidates(repo)
    assert len(cands) == 1 and cands[0].read_bytes() == done.stdout
    allowed = {".dev", ".dev/inventory-evidence", ".dev/inventory-evidence/" + cands[0].name}
    assert _tree(repo) - before["repo"] == allowed, _tree(repo) - before["repo"]
    assert _tree(_isolated_home) == before["home"]
