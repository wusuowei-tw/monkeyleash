# -*- coding: utf-8 -*-
"""票 175 第一刀(丁):R10 阻擋紀錄(規格 B1～B5,測試 K-1～K-13)。

進入點:tmp repo 內那份 gate.py 的 `mode_pre_commit`(提交時閘門路徑),比照票 149 的端到端 helper:
複製現行 gate.py / redlight.py 進 tmp repo、claude_root 注入 tmp、其他 pre-commit 規則以 monkeypatch 停掉。
攔截帳本位於 tmp repo 的 `.dev/intercepts-<YYYY-MM>.jsonl`(gate 的 INTERCEPT_LOG 由 ROOT 推出)。

本檔寫死、之後不得任意更改的約定(實作須照這些名稱):
- R10 被擋時,攔截帳本恰好多一筆 `rule == "R10"`、`at_commit is True` 的紀錄,另含:
  `inventory_version`(1/2/6 或 "unknown")、`categories`(類別 ⇒ 筆數)、`files_total`、
  `skill_names`(≤20)、`skill_names_total`、`unlisted`、`extensions`(固定分類 ⇒ 筆數)。
- 類別鍵:manifest_normalized_mismatch、manifest_normalization_failed、text_mismatch、program_mismatch、
  other_file_mismatch、added_file、missing_file、unknown_skill、contract_mismatch、inventory_invalid、other。
- 紀錄寫入或整理失敗 ⇒ 判定與結束碼不變,stderr 有「阻擋紀錄未寫入」。

測試資料全部合成;不讀正式名冊、真實家目錄、真實 `.dev/`。
"""

import glob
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

BUCKET = "zz175k-bucket"
MARKER_REL = "skills/.bucket-<bucket>"
MARKER_BYTES = b"marker175k\n"
FILES = {"synth-0/SKILL.md": b"# synth-0 body zero K175SENTINEL\n",
         "synth-1/SKILL.md": b"# synth-1 body one\n",
         "synth-1/run.py": b"print('k175')\n"}
CONTENT_SENTINEL = "K175SENTINEL"
NOTE_SENTINEL = "k175-note-sentinel"

_ALLOWLIST = {"schema": "monkeyleash.extension-allowlist", "version": 1,
              "dev_mod_files": [], "user_skill_plugins": [], "user_commands": [],
              "project_settings_hook_commands": [], "mcp_json_servers": []}

CATEGORY_KEYS = {"manifest_normalized_mismatch", "manifest_normalization_failed", "text_mismatch",
                 "program_mismatch", "other_file_mismatch", "added_file", "missing_file", "unknown_skill",
                 "contract_mismatch", "inventory_invalid", "other"}
EXT_KEYS = {"md", "txt", "py", "js", "mjs", "html", "xsd", "json", "other"}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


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


def _entries(files, names=None):
    out = [{"path": MARKER_REL, "sha256": _sha(MARKER_BYTES), "note": NOTE_SENTINEL}]
    for rel in sorted(files):
        out.append({"path": "skills/<bucket>/" + rel, "sha256": _sha(files[rel]), "note": NOTE_SENTINEL})
    return out


def _inv(version=2, files=None, entries=None):
    return {"schema": "monkeyleash.extension-inventory", "version": version,
            "entries": entries if entries is not None else _entries(FILES if files is None else files)}


def _git(root, *args):
    subprocess.run(["git"] + list(args), cwd=str(root), capture_output=True, check=True)


def _text_file(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    with io.open(str(path), "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _hooks_from_worktree(dest):
    for name in ("gate.py", "redlight.py"):
        shutil.copy2(str(ROOT / ".claude" / "hooks" / name), str(dest / name))


def _setup(tmp_path, inventory_doc, live=None, extra=None, allowlist=None, dev_mods=None, name="repo",
           hooks=_hooks_from_worktree, ignore_dev=True, make_dev=True, plugins=None):
    """`ignore_dev`:tmp repo 的 `.gitignore` 是否忽略 `/.dev/*`(比照上游);`make_dev`:是否預先建立 `.dev/`。"""
    root = tmp_path / name
    (root / ".agents").mkdir(parents=True)
    h = root / ".claude" / "hooks"
    h.mkdir(parents=True)
    hooks(h)
    if make_dev:
        (root / ".dev").mkdir()
    _text_file(root / ".agents" / "extension-allowlist.json", allowlist or _ALLOWLIST)
    _text_file(root / ".agents" / "extension-inventory.json", inventory_doc)
    (root / ".gitignore").write_text("/.dev/*\n" if ignore_dev else "\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", ".gitignore", ".agents/extension-allowlist.json", ".agents/extension-inventory.json")
    _git(root, "commit", "-q", "-m", "baseline")
    claude = tmp_path / ("claude-" + name)
    base = claude / "skills" / "synced"
    _write(base / (".bucket-" + BUCKET), MARKER_BYTES)
    files = dict(FILES)
    files.update(live or {})
    files.update(extra or {})
    for rel, data in files.items():
        _write(base / BUCKET / rel, data)
    for rel, data in (dev_mods or {}).items():
        _write(claude / "dev-mods" / rel, data)
    if plugins is not None:
        pbase = claude / "plugins" / "synced"
        _write(pbase / (".bucket-" + BUCKET), MARKER_BYTES)
        (pbase / BUCKET).mkdir()
        for rel, data in plugins.items():
            _write(pbase / BUCKET / rel, data)
    _assert_isolated(tmp_path, root, claude)
    return root, claude


def _load_gate(tmp_path, monkeypatch, root, claude, shadow=False, patches=None):
    spec = importlib.util.spec_from_file_location("gate_k175_%s_%s" % (tmp_path.name, root.name),
                                                  str(root / ".claude" / "hooks" / "gate.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _assert_isolated(tmp_path, mod.ROOT, mod.INTERCEPT_LOG)
    monkeypatch.setattr(mod, "_extension_claude_root", lambda: str(claude))
    monkeypatch.setattr(mod, "upstream_shadow_violation", lambda *a, **k: (None, None))
    monkeypatch.setattr(mod, "staged_paths", lambda *a, **k: [])
    for n in ("check_third_axis_mount", "check_to_spec_override", "check_legacy_list",
              "check_friction_numbers", "check_skill_copies"):
        monkeypatch.setattr(mod, n, lambda *a, **k: [])
    monkeypatch.setattr(mod, "shadow_active", lambda *a, **k: shadow)
    for n, v in (patches or {}).items():
        monkeypatch.setattr(mod, n, v, raising=False)
    return mod


def _pre_commit(tmp_path, monkeypatch, capsys, root, claude, **kw):
    mod = _load_gate(tmp_path, monkeypatch, root, claude, **kw)
    capsys.readouterr()
    rc = mod.mode_pre_commit()
    return rc, capsys.readouterr().err


def _r10_lines(root):
    out = []
    for p in sorted(glob.glob(str(root / ".dev" / "intercepts-*.jsonl"))):
        if p.endswith("intercepts-summary.jsonl") or not os.path.isfile(p):
            continue
        with io.open(p, encoding="utf-8") as f:
            for line in f:
                if line.strip() and json.loads(line).get("rule") == "R10":
                    out.append(line.rstrip("\n"))
    return out


def _one_record(root):
    lines = _r10_lines(root)
    assert len(lines) == 1, lines
    return lines[0], json.loads(lines[0])


def _assert_shape(rec):
    for k in ("inventory_version", "categories", "files_total", "skill_names", "skill_names_total",
              "unlisted", "extensions"):
        assert k in rec, (k, rec)
    assert rec["rule"] == "R10" and rec["at_commit"] is True, rec
    assert set(rec["categories"]) <= CATEGORY_KEYS, rec["categories"]
    assert set(rec["extensions"]) <= EXT_KEYS, rec["extensions"]


_CHANGED = {"synth-0/SKILL.md": b"# synth-0 CHANGED K175SENTINEL\n"}


def test_K1_blocked_commit_writes_exactly_one_record(tmp_path, monkeypatch, capsys):
    """K-1:提交時 R10 擋下 ⇒ 帳本多恰好一筆,欄位齊全、類別與筆數正確。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    _line, rec = _one_record(root)
    _assert_shape(rec)
    assert rec["inventory_version"] == 2, rec
    assert rec["categories"] == {"text_mismatch": 1}, rec["categories"]
    assert rec["files_total"] == 1, rec
    assert rec["skill_names"] == ["synth-0"] and rec["skill_names_total"] == 1, rec
    assert rec["unlisted"] == 0, rec
    assert rec["extensions"] == {"md": 1}, rec


def test_K2_record_has_no_content_paths_or_full_hashes(tmp_path, monkeypatch, capsys, _isolated_home):
    """K-2:紀錄不含原始內容、假家目錄路徑、指紋全文、名冊 note。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)
    _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    line, _rec = _one_record(root)
    assert CONTENT_SENTINEL not in line and NOTE_SENTINEL not in line
    for data in list(FILES.values()) + list(_CHANGED.values()) + [MARKER_BYTES]:
        assert _sha(data) not in line
    for p in (tmp_path, _isolated_home, claude, root):
        for s in (str(p), pathlib.Path(str(p)).as_posix(), json.dumps(str(p))[1:-1]):
            assert s not in line, s


def test_K3_unwritable_ledger_still_blocks_with_note(tmp_path, monkeypatch, capsys):
    """K-3:帳本無法寫入 ⇒ 仍然擋(結束碼 1),畫面註明「阻擋紀錄未寫入」。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)
    mod = _load_gate(tmp_path, monkeypatch, root, claude)
    month = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m")
    os.makedirs(mod.intercept_path(month))          # 月檔位置被目錄佔住 ⇒ 追加必然失敗
    capsys.readouterr()
    rc = mod.mode_pre_commit()
    err = capsys.readouterr().err
    assert rc == 1, err
    assert u"阻擋紀錄未寫入" in err, err


def test_K4_passing_commit_writes_nothing(tmp_path, monkeypatch, capsys):
    """K-4:放行的提交 ⇒ 帳本不多一筆。"""
    root, claude = _setup(tmp_path, _inv())
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 0, err
    assert _r10_lines(root) == []


def test_K5_status_and_install_paths_write_nothing(tmp_path, monkeypatch):
    """K-5:經 status 與安裝工具的路徑判定(會擋的情境)⇒ 攔截帳本不變。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)
    spec = importlib.util.spec_from_file_location("status_k175_%s" % tmp_path.name,
                                                  str(ROOT / ".claude" / "portable" / "status.py"))
    st = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(st)
    monkeypatch.setattr(st, "_extension_claude_root", lambda: str(claude))
    reached = []

    def recording(rl, who):
        real = rl.extension_report

        def extension_report(*a, **k):
            rep = real(*a, **k)
            reached.append((who, rep["synced"]["mismatch"], rep["claude_root"]))
            return rep
        monkeypatch.setattr(rl, "extension_report", extension_report)
        return rl
    recording(st.load_redlight(str(root)), "status")
    # status 正常返回:判定內容是「內容不符 1」,不是「未記錄」。
    lines = st._extension_lines(str(root))
    shown = json.dumps(lines, ensure_ascii=False, default=str)
    assert u"判定器不在" not in shown and st.UNRECORDED not in shown, shown
    assert len(lines) == 2 and u"未受管入口：synced（額外 0 / 缺少 0 / 內容不符 1）" in shown, shown
    assert reached == [("status", 1, str(claude))], reached
    spec = importlib.util.spec_from_file_location("install_k175_%s" % tmp_path.name,
                                                  str(ROOT / ".claude" / "portable" / "install.py"))
    ins = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ins)
    real_source = ins._source_redlight
    monkeypatch.setattr(ins, "_source_redlight", lambda: recording(real_source(), "install"))
    # 安裝器正常返回:它登記的是現況,候選裡就是被改過的那一份指紋。SystemExit 不吞掉。
    data, digest = ins.inventory_candidate(str(root), claude_root=str(claude), upstream_head="1" * 40,
                                           upstream_inventory=_inv(version=1))
    assert digest == _sha(data)
    inventory = json.loads(data.decode("utf-8"))["inventory"]
    got = dict((e["path"], e["sha256"]) for e in inventory["entries"])
    assert inventory["version"] == 1 and got["skills/<bucket>/synth-0/SKILL.md"] == _sha(_CHANGED["synth-0/SKILL.md"])
    assert reached == [("status", 1, str(claude)), ("install", 1, str(claude))], reached
    assert glob.glob(str(root / ".dev" / "intercepts-*.jsonl")) == []


def test_K6_two_reasons_counted_separately(tmp_path, monkeypatch, capsys):
    """K-6:一次檢查含兩種原因(文字檔指紋不符 + 新增檔案)⇒ 兩類各自計數。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED, extra={"synth-1/extra.txt": b"x\n"})
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    _line, rec = _one_record(root)
    assert rec["categories"] == {"text_mismatch": 1, "added_file": 1}, rec["categories"]
    assert rec["files_total"] == 2 and rec["extensions"] == {"md": 1, "txt": 1}, rec


def test_K7_unknown_skill_name_not_recorded(tmp_path, monkeypatch, capsys):
    """K-7:陌生技能名稱含電子郵件樣式 ⇒ 紀錄不含該字串,只計入未列名(陌生技能)。"""
    weird = "k175user@example.invalid"
    root, claude = _setup(tmp_path, _inv(), extra={weird + "/SKILL.md": b"# x\n"})
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    line, rec = _one_record(root)
    assert weird not in line and "example.invalid" not in line, line
    assert rec["categories"] == {"unknown_skill": 1}, rec["categories"]
    assert rec["skill_names"] == [] and rec["unlisted"] == 1, rec


@pytest.mark.parametrize("skill", ["SynthUpper", "a" * 65], ids=["uppercase", "65-chars"])
def test_K8_registered_but_bad_format_name_not_recorded(tmp_path, monkeypatch, capsys, skill):
    """K-8:技能在名冊中,但名稱含大寫或超過 64 字元 ⇒ 不記名稱,只計未列名。"""
    files = dict(FILES)
    files[skill + "/SKILL.md"] = b"# registered\n"
    root, claude = _setup(tmp_path, _inv(files=files), live={skill + "/SKILL.md": b"# CHANGED\n"},
                          extra={k: v for k, v in files.items() if k not in FILES and k != skill + "/SKILL.md"})
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    line, rec = _one_record(root)
    assert skill not in line, line
    assert rec["skill_names"] == [] and rec["unlisted"] == 1, rec


def test_K9_unlisted_extension_goes_to_other(tmp_path, monkeypatch, capsys):
    """K-9:清單外的副檔名(很長的字串)⇒ 歸 other,紀錄不含該字串。"""
    ext = "k175verylongextensionstringxyz"
    root, claude = _setup(tmp_path, _inv(), extra={"synth-1/notes." + ext: b"x\n"})
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    line, rec = _one_record(root)
    assert ext not in line, line
    assert rec["extensions"] == {"other": 1}, rec


def test_K10_unrecognized_inventory_version_is_unknown(tmp_path, monkeypatch, capsys):
    """K-10:名冊版本不認得 ⇒ 版本欄為 unknown,仍然擋,類別為名冊無效。"""
    root, claude = _setup(tmp_path, _inv(version=7))
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    _line, rec = _one_record(root)
    assert rec["inventory_version"] == "unknown", rec
    assert rec["categories"] == {"inventory_invalid": 1}, rec["categories"]


def test_K11_hard_block_and_violation_together_one_record(tmp_path, monkeypatch, capsys):
    """K-11:同時觸發硬擋(synced 指紋不符)與一般違規(未登記的 dev-mods 檔)⇒ 帳本恰好多一筆。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED, dev_mods={"m/plugin.json": b"{}\n"})
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    _line, rec = _one_record(root)
    assert rec["categories"].get("text_mismatch") == 1 and rec["categories"].get("other") == 1, rec


def test_K12_summary_exception_keeps_block_and_exit(tmp_path, monkeypatch, capsys):
    """K-12:分類或計數過程拋出例外 ⇒ 仍然擋,結束碼不變,畫面有註明。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)

    def boom(*_a, **_k):
        raise RuntimeError("k175 summary failure")
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude, patches={"_r10_block_summary": boom})
    assert rc == 1, err
    assert u"阻擋紀錄未寫入" in err, err
    assert _r10_lines(root) == []


NOT_IGNORED_NOTE = u"阻擋紀錄未寫入（帳本未被忽略或無法確認）"


def _status(root):
    return subprocess.run(["git", "status", "--porcelain=v1", "--untracked-files=all", "--ignored"],
                          cwd=str(root), capture_output=True, check=True).stdout


def test_K14_dev_not_ignored_writes_nothing(tmp_path, monkeypatch, capsys):
    """K-14(修正 A):目標 repo 的 .dev/ 未被忽略 ⇒ 仍然擋;帳本檔與 .dev/ 都不被建立;git status 不變;畫面註明。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED, ignore_dev=False, make_dev=False)
    mod = _load_gate(tmp_path, monkeypatch, root, claude)
    mod._redlight()                  # 先載入兩個模組:載入時產生的 __pycache__ 不屬於本測試要比對的變動
    before = _status(root)
    capsys.readouterr()
    rc = mod.mode_pre_commit()
    err = capsys.readouterr().err
    assert rc == 1, err
    assert not (root / ".dev").exists(), u".dev/ 被建立了"
    assert _status(root) == before
    assert NOT_IGNORED_NOTE in err, err


def test_K15_tracked_ledger_not_written(tmp_path, monkeypatch, capsys):
    """K-15(修正 A):當月帳本檔已受追蹤 ⇒ 不寫入,內容不變;仍然擋,畫面註明。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)
    mod = _load_gate(tmp_path, monkeypatch, root, claude)
    month = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m")
    ledger = pathlib.Path(mod.intercept_path(month))
    ledger.write_bytes(b'{"rule": "R7", "k175": "tracked"}\n')
    rel = ledger.relative_to(root).as_posix()
    _git(root, "add", "-f", rel)
    _git(root, "commit", "-q", "-m", "track ledger")
    before = ledger.read_bytes()
    capsys.readouterr()
    rc = mod.mode_pre_commit()
    err = capsys.readouterr().err
    assert rc == 1, err
    assert ledger.read_bytes() == before
    assert NOT_IGNORED_NOTE in err, err


@pytest.mark.parametrize("failure", ["timeout", "oserror", "error-exit"])
def test_K16_check_ignore_failure_writes_nothing(tmp_path, monkeypatch, capsys, failure):
    """K-16(修正 A):check-ignore 無法執行、回報錯誤或逾時 ⇒ 不寫入,仍然擋,畫面註明。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)

    def runner(_root, _rel):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd="git check-ignore", timeout=1)
        if failure == "oserror":
            raise OSError("k175 cannot run git")
        return subprocess.CompletedProcess(args=["git"], returncode=128, stdout=b"", stderr=b"fatal")
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude, patches={"_git_check_ignore": runner})
    assert rc == 1, err
    assert _r10_lines(root) == []
    assert NOT_IGNORED_NOTE in err, err


def _block_text(err):
    return [ln.strip() for ln in err.splitlines() if "[R10" in ln]


# 寫死的預期判定:取自本票實作前的正式版本 41adc0350bff0eea1343128d2bc42e561fce5ef3 的原始碼字面,
# 不是執行修改後程式得到的。不在執行時讀 HEAD —— 提交之後、或裝進新 repo 之後,HEAD 就不是「修改前」了。
#   gate.py:5237     u"%s：未受管入口：synced（%s）" % (rl.EXT_CAT_UNMANAGED, why)
#   gate.py:5243     u"[R10/fail-closed] " + u"；".join(parts)
#   gate.py:5293-5295 硬擋 ⇒ 印出 hard_block、return 1
#   redlight.py:1089 EXT_CAT_UNMANAGED = "unmanaged_entry"
#   redlight.py:2224 u"額外 %d / 缺少 %d / 內容不符 %d"(本情境:一個 sha256 項目內容不符 ⇒ 0 / 0 / 1)
K13_BASE_RC = 1
K13_BASE_BLOCK_TEXT = [u"[R10/fail-closed] unmanaged_entry：未受管入口：synced（額外 0 / 缺少 0 / 內容不符 1）"]


def test_K13_v2_judgement_unchanged_and_one_record(tmp_path, monkeypatch, capsys):
    """K-13:version 2 名冊被擋 ⇒ 判定與原因和本功能加入前(寫死的 41adc03 預期值)相同;帳本多一筆。"""
    root, claude = _setup(tmp_path, _inv(), live=_CHANGED)
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert (rc, _block_text(err)) == (K13_BASE_RC, K13_BASE_BLOCK_TEXT), err
    assert len(_r10_lines(root)) == 1


# ── F-04:取不到 staged 清單的 R10 出口也留一筆 ────────────────────────────────────

NOT_WRITTEN = u"阻擋紀錄未寫入"


def _staged_unavailable():
    raise RuntimeError("zz175k-staged-raw-error")


def test_F04_staged_list_failure_writes_one_fixed_record(tmp_path, monkeypatch, capsys):
    """F-04:_staged_names_all 失敗 ⇒ 擋(1),帳本恰好一筆,固定彙總內容,不含例外原文。"""
    root, claude = _setup(tmp_path, _inv())
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude,
                          patches={"_staged_names_all": _staged_unavailable})
    assert rc == 1 and "[R10/fail-closed]" in err, err
    line, rec = _one_record(root)
    assert "zz175k-staged-raw-error" not in line, line
    assert isinstance(rec.pop("ts"), str)
    assert rec == {"rule": "R10", "at_commit": True, "message": u"[R10] 阻擋彙總（提交時）",
                   "inventory_version": "unknown", "categories": {"other": 1}, "files_total": 0,
                   "skill_names": [], "skill_names_total": 0, "unlisted": 0, "extensions": {}}, rec


def test_F04_staged_list_failure_unignored_ledger_writes_nothing(tmp_path, monkeypatch, capsys):
    """F-04:帳本未受忽略 ⇒ 仍擋(1),不寫、不建檔、不建資料夾,畫面註明。"""
    root, claude = _setup(tmp_path, _inv(), ignore_dev=False, make_dev=False)
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude,
                          patches={"_staged_names_all": _staged_unavailable})
    assert rc == 1, err
    assert not (root / ".dev").exists()
    assert NOT_IGNORED_NOTE in err, err


def test_F04_staged_list_failure_write_error_keeps_block(tmp_path, monkeypatch, capsys):
    """F-04:確實進入寫入函式而寫入失敗 ⇒ 仍擋(1),畫面註明阻擋紀錄未寫入。"""
    root, claude = _setup(tmp_path, _inv())
    attempts = []

    def broken_append(path, rec):
        attempts.append((os.path.basename(path), rec.get("rule")))
        raise OSError("zz175k-disk")
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude,
                          patches={"_staged_names_all": _staged_unavailable, "_append_jsonl": broken_append})
    assert rc == 1, err
    assert len(attempts) == 1 and attempts[0][0].startswith("intercepts-") and attempts[0][1] == "R10", attempts
    assert NOT_WRITTEN in err, err


def test_F04_staged_list_failure_summary_error_keeps_block(tmp_path, monkeypatch, capsys):
    """F-04:彙總整理拋出例外 ⇒ 仍擋(1),畫面註明阻擋紀錄未寫入,帳本沒有紀錄。"""
    root, claude = _setup(tmp_path, _inv())

    def boom(*_a, **_k):
        raise RuntimeError("zz175k-summary")
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude,
                          patches={"_staged_names_all": _staged_unavailable, "_r10_block_summary": boom})
    assert rc == 1, err
    assert NOT_WRITTEN in err, err
    assert _r10_lines(root) == []


# ── F-05:契約失敗依實際的邏輯路徑與代碼分類 ─────────────────────────────────────────

SKM_REL = "skills/<bucket>/manifest.json"
MJ_REL = "plugins/<bucket>/.marketplaces.json"
MJ_ID = "marketplace_SynthTestId0000000000175K"


def _manifest_doc(desc="k175-desc"):
    return {"lastUpdated": 1700000000001,          # 13 位整數(規格修訂 2026-12-22)
            "skills": [{"name": "synth-0", "source": "s175", "updatedAt": "2026-12-01T00:00:00Z", "description": desc}]}


def _manifest_pin():
    """獨立計算(合成 manifest 不含數值:排序後的 json.dumps 與規格 A2 的序列化相同)。"""
    doc = _manifest_doc()
    doc["lastUpdated"] = doc["skills"][0]["updatedAt"] = "<normalized-time>"
    return _sha(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _mj_bytes(name="anthropic-plugin-directory"):
    row = {"name": name, "display_name": "Anthropic Directory", "scope": "default", "source": {"source": "claudeai"},
           "id": MJ_ID, "updated_at": "2026-01-02T03:04:05Z"}
    return json.dumps({"etag": "e175", "rows": [row], "parserVersion": 1002}).encode("utf-8")


def _contract_setup(tmp_path, manifest, marketplaces=None, with_marketplaces=False, **kw):
    """version 6 名冊:manifest 基準,另可登記市集契約。`marketplaces=None` 且有登記 ⇒ 契約檔缺少。"""
    entries = _entries(FILES)
    entries.append({"path": SKM_REL, "note": NOTE_SENTINEL,
                    "contract": {"name": "synced-skills-manifest-v1", "pins": {"normalized_sha256": _manifest_pin()}}})
    plugins = None
    if with_marketplaces:
        entries.append({"path": "plugins/.bucket-<bucket>", "sha256": _sha(MARKER_BYTES), "note": NOTE_SENTINEL})
        entries.append({"path": MJ_REL, "note": NOTE_SENTINEL,
                        "contract": {"name": "synced-marketplaces-v1",
                                     "pins": {"id_sha256": _sha(MJ_ID.encode("utf-8"))}}})
        plugins = {} if marketplaces is None else {".marketplaces.json": marketplaces}
    return _setup(tmp_path, _inv(version=6, entries=entries), extra={"manifest.json": manifest}, plugins=plugins, **kw)


_GOOD_MANIFEST = json.dumps(_manifest_doc()).encode("utf-8")
_BAD_MANIFESTS = {
    "not-utf8": (b'{"lastUpdated": "\xff"}', "contract_encoding/utf8"),
    "syntax-error": (b'{"lastUpdated": ', "contract_json/parse"),
    "duplicate-top-key": (_GOOD_MANIFEST[:-1] + b', "skills": []}', "contract_duplicate_key/$"),
    "top-not-object": (b"[]", "contract_type/$"),
}


@pytest.mark.parametrize("case", sorted(_BAD_MANIFESTS))
def test_F05_manifest_normalization_failure_is_its_own_category(tmp_path, monkeypatch, capsys, case):
    """F-05:manifest 非 UTF-8 / 語法錯誤 / 頂層重複鍵 / 頂層不是物件 ⇒ 歸「manifest 正規化失敗」,副檔名 json。"""
    root, claude = _contract_setup(tmp_path, _BAD_MANIFESTS[case][0])
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1 and _BAD_MANIFESTS[case][1] in err, err
    _line, rec = _one_record(root)
    assert rec["categories"] == {"manifest_normalization_failed": 1}, rec
    assert (rec["files_total"], rec["unlisted"], rec["extensions"]) == (1, 1, {"json": 1}), rec


def test_F05_manifest_fingerprint_mismatch_keeps_its_category(tmp_path, monkeypatch, capsys):
    """F-05:正規化成功但基準不符 ⇒ 維持「正規化指紋不符」。"""
    root, claude = _contract_setup(tmp_path, json.dumps(_manifest_doc("changed")).encode("utf-8"))
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1, err
    _line, rec = _one_record(root)
    assert rec["categories"] == {"manifest_normalized_mismatch": 1} and rec["extensions"] == {"json": 1}, rec


@pytest.mark.parametrize("case", ["different-codes", "same-code"])
def test_F05_manifest_and_marketplaces_fail_together(tmp_path, monkeypatch, capsys, case):
    """F-05:manifest 與市集契約同時失敗 ⇒ 分別計數;即使錯誤代碼相同,也各依自己的邏輯路徑分類。"""
    if case == "different-codes":
        manifest, mj = json.dumps(_manifest_doc("changed")).encode("utf-8"), _mj_bytes(name="other-directory")
        want = {"manifest_normalized_mismatch": 1, "contract_mismatch": 1}
    else:
        manifest, mj = b'{"lastUpdated": "\xff"}', b'{"etag": "\xff"}'
        want = {"manifest_normalization_failed": 1, "contract_mismatch": 1}
    root, claude = _contract_setup(tmp_path, manifest, marketplaces=mj, with_marketplaces=True)
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1 and u"內容不符 2" in err, err
    line, rec = _one_record(root)
    assert rec["categories"] == want, rec
    assert (rec["files_total"], rec["extensions"]) == (2, {"json": 2}), rec
    assert "marketplaces" not in line and "manifest.json" not in line, line


def test_F05_missing_contract_file_is_counted_once_as_missing(tmp_path, monkeypatch, capsys):
    """F-05:契約檔缺少 ⇒ 維持「缺少檔案」,不重複計入契約不符。"""
    root, claude = _contract_setup(tmp_path, _GOOD_MANIFEST, with_marketplaces=True)
    rc, err = _pre_commit(tmp_path, monkeypatch, capsys, root, claude)
    assert rc == 1 and u"缺少 1" in err, err
    _line, rec = _one_record(root)
    assert rec["categories"] == {"missing_file": 1} and rec["files_total"] == 1, rec


def test_F05_double_read_mismatch_keeps_its_category(tmp_path, monkeypatch, capsys):
    """F-05:雙讀不一致(manifest_changed)⇒ 維持現行分類「manifest 正規化失敗」。"""
    root, claude = _contract_setup(tmp_path, _GOOD_MANIFEST)
    mod = _load_gate(tmp_path, monkeypatch, root, claude)
    rl = mod._redlight()
    real = rl.extension_report

    def read_bytes(path):
        if os.path.basename(str(path)) == "manifest.json":
            return b"another copy\n"
        with io.open(str(path), "rb") as fh:
            return fh.read()
    monkeypatch.setattr(rl, "extension_report", lambda r, c=None, **k: real(r, c, read_bytes=read_bytes, **k))
    capsys.readouterr()
    rc = mod.mode_pre_commit()
    err = capsys.readouterr().err
    assert rc == 1 and "contract_read/manifest_changed" in err, err
    _line, rec = _one_record(root)
    assert rec["categories"] == {"manifest_normalization_failed": 1}, rec


@pytest.mark.parametrize("shadow", [False, True], ids=["enforce", "shadow"])
def test_F05_collection_error_changes_nothing_but_the_record(tmp_path, monkeypatch, capsys, shadow):
    """F-05(修正後守衛):紀錄資料收集拋出例外 ⇒ 阻擋結果、原因、返回碼不變;不編造分類,只註明未寫入。"""
    root, claude = _contract_setup(tmp_path, _BAD_MANIFESTS["not-utf8"][0])
    mod = _load_gate(tmp_path, monkeypatch, root, claude, shadow=shadow)
    called = []

    def boom(*_a):
        called.append(1)
        raise RuntimeError("zz175k-collector")
    monkeypatch.setattr(mod._redlight(), "_note_contract_failure", boom)
    capsys.readouterr()
    rc = mod.mode_pre_commit()
    err = capsys.readouterr().err
    assert called == [1]
    assert rc == 1, err
    assert _block_text(err) == [u"[R10/fail-closed] unmanaged_entry：未受管入口：synced（額外 0 / 缺少 0 / 內容不符 1；"
                                u"contract_encoding/utf8；被擋項目：skills/<bucket>/manifest.json）"], err
    assert NOT_WRITTEN in err and "zz175k-collector" not in err, err
    assert _r10_lines(root) == []


@pytest.mark.parametrize("case", ["good", "not-utf8"])
def test_F05_read_count_report_keys_and_reason_unchanged(tmp_path, monkeypatch, case):
    """F-05:manifest 仍恰好被開啟兩次(走訪一次、判定一次);synced 仍是六鍵;原因文字維持原樣(寫死)。"""
    import builtins
    manifest = _GOOD_MANIFEST if case == "good" else _BAD_MANIFESTS["not-utf8"][0]
    root, claude = _contract_setup(tmp_path, manifest)
    mod = _load_gate(tmp_path, monkeypatch, root, claude)
    mod._redlight()
    opened, real_open = [], builtins.open

    def counting(path, *a, **k):
        if os.path.basename(str(path)) == "manifest.json":
            opened.append(1)
        return real_open(path, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(builtins, "open", counting)
        m.setattr(io, "open", counting)
        res = mod.check_extension_integrity([])
    assert len(opened) == 2, opened
    synced = res["report"]["synced"]
    assert set(synced) == {"verified", "reason", "missing", "extra", "mismatch", "structure_errors"}, synced
    if case == "good":
        assert res["hard_block"] is None and synced["verified"] is True and synced["reason"] is None, res["hard_block"]
    else:
        assert synced["reason"] == (u"額外 0 / 缺少 0 / 內容不符 1；contract_encoding/utf8；"
                                    u"被擋項目：skills/<bucket>/manifest.json"), synced
        assert res["hard_block"] == (u"[R10/fail-closed] unmanaged_entry：未受管入口：synced（%s）" % synced["reason"])
